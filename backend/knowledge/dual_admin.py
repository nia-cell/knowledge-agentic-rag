"""Explicit offline migration, read-only verification and per-library repair."""
import argparse
import json
import math
import os
import time
from pathlib import Path

from .database import DEFAULT_KB_ID, DocumentConflict
from .index_sync import Batch
from .mysql_database import CHUNK, LIVE, chunk_row, mutex, transaction
from .search_projection import VISIBLE, fingerprint, text_for


def embed_changed(service, did, children):
    if not children:
        return 0
    model, dim = service.EMBEDDING_MODEL, service.EMBEDDING_DIMENSION
    reusable = service.db.reusable(did, model, dim)
    missing = {}
    for row in children:
        text = text_for(row)
        key = fingerprint(text, model, dim)
        row.update(input_key=key, embedding_model=model)
        if key not in reusable:
            missing[key] = text
    if missing:
        vectors = service._embedding_function(list(missing.values()))
        if len(vectors) != len(missing) or any(len(v) != dim or not all(map(math.isfinite, v)) for v in vectors):
            raise ValueError("Embedding 结果与输入数量或维度不匹配")
        reusable.update(zip(missing, vectors))
    for row in children:
        row["embedding"] = reusable[row["input_key"]]
    return len(missing)


def bootstrap(service, legacy_path):
    db = service.db
    with mutex("bootstrap"):
        with transaction() as tx:
            state = tx.one("SELECT setting_value FROM catalog_settings WHERE setting_key='initialized'")
        if state:
            if state["setting_value"] != "ready":
                raise RuntimeError("业务数据迁移未完成，请先完成迁移")
        else:
            with db.connect() as pg:
                exists = pg.execute("SELECT to_regclass('public.knowledge_bases') AS source").fetchone()["source"]
            if exists or (Path(legacy_path) / "chroma.sqlite3").exists():
                raise RuntimeError("检测到旧库，请先停写并显式执行迁移，禁止自动覆盖")
            if not db.list_knowledge_bases():
                db.create_knowledge_base(DEFAULT_KB_ID, "默认知识库", "内置示例和已有知识文档")
            if not db.list_documents(DEFAULT_KB_ID):
                batch = Batch(DEFAULT_KB_ID)
                service._insert_documents(batch, DEFAULT_KB_ID, service._default_documents())
                db.sync(batch, service._build_bm25_index)
            mark("ready")
        for base in db.list_knowledge_bases():
            with db.upload_guard(base["id"]), transaction() as tx:
                tx.execute("""UPDATE documents SET status='failed',error_message='服务中断，请重新上传文件'
                    WHERE knowledge_base_id=%s AND status IN ('pending','parsing','indexing')""", (base["id"],))


def mark(value):
    with transaction() as tx:
        tx.execute("""INSERT INTO catalog_settings VALUES ('initialized', %s)
            ON DUPLICATE KEY UPDATE setting_value=%s""", (value, value))


def migrate(service):
    """Read the legacy schema in a single snapshot. Do not write to the source tables."""
    db = service.db
    with mutex("bootstrap"), db.connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        bases = pg.execute("SELECT * FROM public.knowledge_bases ORDER BY id").fetchall()
        if pg.execute("""SELECT 1 FROM public.documents WHERE status NOT IN ('completed','failed')
                         LIMIT 1""").fetchone():
            raise RuntimeError("检测到正在处理的文档，请停写并等处理完成")
        with transaction() as tx:
            state = tx.one("SELECT setting_value FROM catalog_settings WHERE setting_key='initialized'")
        if state and state["setting_value"] == "ready":
            raise RuntimeError("目标库已经启用，禁止覆盖")
        mark("importing")
        known = {b["id"]:b for b in db.list_knowledge_bases()}
        if set(known) - {b["id"] for b in bases}:
            raise RuntimeError("目标库含来源之外的知识库")
        for base in bases:
            kb = base["id"]
            if kb not in known:
                db.create_knowledge_base(kb, base["name"], base["description"], base["created_at"], base["updated_at"])
            elif any(known[kb][k] != base[k] for k in base):
                raise RuntimeError("迁移期间知识库信息发生变化")
            docs = pg.execute("SELECT * FROM public.documents WHERE knowledge_base_id=%s", (kb,)).fetchall()
            batch = Batch(kb, "import", stamp=base["updated_at"])
            existing = {d["id"] for d in db.list_documents(kb)}
            if existing - {d["id"] for d in docs}:
                raise RuntimeError("目标库存在多余文档")
            for doc in docs:
                did = doc["id"]
                records = pg.execute("""SELECT c.*, c.id AS chunk_id,c.embedding::text AS raw_vector,cc.cache_key
                    FROM public.chunks c LEFT JOIN LATERAL (SELECT cache_key FROM public.context_cache
                        WHERE document_id=c.document_id AND context_text=c.context_text ORDER BY cache_key LIMIT 1
                    ) cc ON true WHERE c.document_id=%s ORDER BY c.chunk_index""", (did,)).fetchall()
                for row in records:
                    row.pop("id")
                    row.pop("created_at")
                    raw = row.pop("raw_vector")
                    row["embedding"] = json.loads(raw) if raw else None
                    if raw:
                        row["input_key"] = fingerprint(text_for(row), row["embedding_model"], len(row["embedding"]))
                if did not in existing:
                    batch.add(doc, records)
            if batch.changes:
                db.sync(batch, service._build_bm25_index)
            for doc in docs:
                did = doc["id"]
                if db.get_document(did) != doc:
                    raise RuntimeError(f"文档校验失败 {did}")
                origin = pg.execute("SELECT *,id AS chunk_id FROM public.chunks WHERE document_id=%s", (did,)).fetchall()
                chunks = {r["chunk_id"]:r for r in db.list_chunks(did)}
                if len(chunks) != len(origin) or any(
                        chunks.get(r["chunk_id"]) != {k:r[k] for k in CHUNK} for r in origin):
                    raise RuntimeError(f"分块校验失败 {did}")
        mark("ready")
    return len(bases)


def inspect_library(service, kb, *, repair=False, stale_only=False):
    db = service.db
    model, dim = service.EMBEDDING_MODEL, service.EMBEDDING_DIMENSION
    with db.snapshot(kb) as (pg, state):
        seq = state["version"]
        projected = pg.execute(f"""SELECT c.id,c.document_id,c.input_key,c.embedding_model,
            vector_dims(c.embedding) AS dim FROM kb_index.search_chunks c WHERE {VISIBLE}""",
                               (kb, seq, seq)).fetchall()
        actual = {r["id"]:r for r in projected}
        bad = set()
        metadata = {}
        if not stale_only:
            rows = db.rows(pg, kb, seq)
            invalid = []
            service._build_bm25_index(rows, snapshots=invalid)
            bad = {cid for cid, _, _ in invalid}
            metadata = {row["chunk_id"]:row for row in rows}
    changes, seen = Batch(kb, "repair"), set()
    affected = 0
    by_doc = {}
    for row in projected:
        by_doc.setdefault(row["document_id"],set()).add(row["id"])
    for header in db.list_documents(kb):
        if header["status"] != "completed":
            continue
        did = header["id"]
        doc = db.get_document(did)
        with transaction() as tx:
            saved = tx.all(f"SELECT c.* FROM {LIVE} WHERE d.id=%s ORDER BY chunk_type DESC,chunk_index", (did,))
        records = [dict(chunk_row(r), cache_key=r["cache_key"]) for r in saved]
        children = [r for r in records if r["chunk_type"] == "child"]
        broken = 0
        for c in children:
            cid = c["chunk_id"]
            seen.add(cid)
            cur = actual.get(cid)
            row = metadata.get(cid)
            different = row and (row["title"] != doc["title"] or any(
                row[k] != c.get(k) for k in row.keys() & c.keys()))
            if (not cur or different or cid in bad or cur["document_id"] != did or cur["dim"] != dim
                    or cur["embedding_model"] != model or cur["input_key"] != fingerprint(text_for(c), model, dim)):
                broken += 1
        extra = len(by_doc.pop(did, set()) - seen)
        if broken or extra:
            affected += broken + extra
            if repair:
                embed_changed(service, did, children)
                changes.add(doc, records, doc)
    orphans = set(by_doc)
    affected += sum(map(len, by_doc.values()))
    if orphans and repair:
        for did in orphans:
            changes.previous[did] = None
            changes.changes[did] = (None, [])

    with transaction() as tx:
        current = tx.one("SELECT published_seq FROM knowledge_bases WHERE id=%s", (kb,))
        if not current or current["published_seq"] != seq:
            raise DocumentConflict("校验期间知识库发生变化，请重新校验")
    if changes.changes:
        changes.expected_seq = seq
        db.sync(changes, service._build_bm25_index)
        with service._lock:
            service._bm25_indexes.pop(kb, None)
    return affected


def refresh_embeddings(service):
    return sum(inspect_library(service, row["id"], repair=True, stale_only=True)
               for row in service.db.list_knowledge_bases())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["migrate", "check", "repair"])
    parser.add_argument("--interval", type=int, default=0, help="repeat checks or repairs every N seconds")
    args = parser.parse_args()
    if os.environ.get("KNOWLEDGE_DB_MODE") != "dual":
        parser.error("Requires KNOWLEDGE_DB_MODE=dual")
    if args.interval and (args.action == "migrate" or args.interval < 60):
        parser.error("Periodic checks/repairs require an interval of at least 60 seconds")
    from .knowledge_base import KnowledgeBase
    service = KnowledgeBase(os.environ["DATABASE_URL"], "", maintenance=args.action)
    if args.action == "migrate":
        print("Migrated libraries:", migrate(service))
        return
    service.db.verify_pair()
    with transaction() as tx:
        if not tx.one("SELECT 1 FROM catalog_settings WHERE setting_key='initialized' AND setting_value='ready'"):
            raise RuntimeError("业务库尚未初始化或迁移未完成")
    while True:
        total = 0
        for row in service.db.list_knowledge_bases():
            n = inspect_library(service, row["id"], repair=args.action == "repair")
            print(row["id"], n, flush=True)
            total += n
        if not args.interval:
            if total and args.action == "check":
                raise SystemExit(1)
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()

