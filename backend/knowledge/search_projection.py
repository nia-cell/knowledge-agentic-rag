"""Versioned PostgreSQL read model shared by HNSW and the BM25 cache."""
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .database import vector_literal
from .mysql_database import require, transaction
from .vector_search import VectorSearch, _FIELDS

VISIBLE = "c.knowledge_base_id=%s AND c.valid_from<=%s AND (c.valid_to IS NULL OR c.valid_to>%s)"
FIELDS = _FIELDS.replace("d.title", "c.title").replace("d.knowledge_base_id", "c.knowledge_base_id")
COLUMNS = ("id document_id parent_id chunk_type content context_text retrieval_text retrieval_mode "
           "context_status fallback_reason context_metadata chunk_index page_number legacy_chunk_id "
           "title knowledge_base_id heading_path page_numbers protected_terms").split()
JSON_FIELDS = {"context_metadata", "heading_path", "page_numbers", "protected_terms"}


def text_for(row):
    return row.get("retrieval_text") or "\n".join([*(row.get("heading_path") or []), row["content"]])


def fingerprint(text, model, dimension):
    spec = [model, dimension, os.getenv("EMBEDDING_REVISION", "1"), text]
    return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


class Projection:
    def __init__(self, dsn):
        self.dsn = dsn
        self.vectors = VectorSearch(dual=True)

    def connect(self):
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def verify_pair(self):
        with transaction() as tx:
            binding = tx.one("SELECT setting_value FROM catalog_settings WHERE setting_key='projection'")
        with self.connect() as pg:
            catalog = pg.execute("SELECT id FROM kb_index.catalog").fetchone()
        if not binding or not catalog or binding["setting_value"] != str(catalog["id"]):
            raise RuntimeError("MySQL 业务库与检索库不匹配，停止启动")

    def init_projection(self):
        with transaction() as tx:
            tx.execute("INSERT IGNORE INTO catalog_settings VALUES('projection',%s)", (str(uuid4()),))
            identity = tx.one("SELECT setting_value FROM catalog_settings WHERE setting_key='projection'")
            initialized = tx.one("SELECT setting_value FROM catalog_settings WHERE setting_key='initialized'")
        with self.connect() as pg:
            pg.execute(Path(__file__).with_name("search_schema.sql").read_text("utf8"))
            if not initialized:
                pg.execute("INSERT INTO kb_index.catalog(id) VALUES (%s) ON CONFLICT DO NOTHING",
                           (UUID(identity["setting_value"]),))
        self.verify_pair()
        with self.connect() as pg:
            self.vectors.initialize(pg)

    @contextmanager
    def snapshot(self, kb):
        # Pin PostgreSQL MVCC while the MySQL publication pointer is read-locked.
        # After this point even a concurrent garbage collection cannot change our rows.
        from .tenancy import current, reader, visible_ids
        scope = current.get()
        allowed = None
        with (reader(self.dsn) if scope else self.connect()) as pg:
            pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            with transaction() as tx:
                base = require(tx, kb, "FOR SHARE")
                seq = base["published_seq"]
                if scope:
                    pg.execute("SELECT set_config('kb.tenant',%s,true)", (scope.tenant,))
                    allowed = visible_ids(tx,kb)
                state = pg.execute(f"""SELECT EXISTS(SELECT 1 FROM kb_index.search_chunks c WHERE {VISIBLE}) populated,
                    EXISTS(SELECT 1 FROM kb_index.index_batches WHERE knowledge_base_id=%s AND seq=%s) prepared""",
                                   (kb, seq, seq, kb, seq)).fetchone()
                if seq and not state["prepared"]:
                    raise RuntimeError("已发布的检索批次缺失")
            yield pg, dict(state, version=seq, tail_document=base["tail_document"], allowed=allowed)

    def rows(self, pg, kb, seq, ids=None):
        sql = f"""SELECT {FIELDS}, c.signature AS _signature,c.counts AS _counts
                  FROM kb_index.search_chunks c WHERE {VISIBLE}"""
        params = [kb, seq, seq]
        if ids is not None:
            sql += " AND c.document_id=ANY(%s::uuid[])"
            params.append(list(ids))
        return pg.execute(sql + " ORDER BY c.id", params).fetchall()

    def reusable(self, did, model, dim):
        with self.connect() as pg:
            hits = pg.execute("""SELECT input_key,embedding::text AS vec FROM kb_index.search_chunks
                WHERE document_id=%s AND input_key IS NOT NULL AND embedding_model=%s
                AND vector_dims(embedding)=%s AND valid_to IS NULL""", (did, model, dim)).fetchall()
        return {r["input_key"]: json.loads(r["vec"]) for r in hits}

    def project(self, pg, job, changes, build, append):
        kb, seq = job["knowledge_base_id"], job["seq"]
        ids = list(changes)
        previous = pg.execute(f"""SELECT {",".join(COLUMNS)},signature,counts,input_key,embedding_model,
                   vector_dims(embedding) AS dim FROM kb_index.search_chunks
                   WHERE knowledge_base_id=%s AND document_id=ANY(%s::uuid[]) AND valid_to IS NULL""",
                              (kb, ids)).fetchall()
        old = {r["id"]: r for r in previous}
        values, expected, retained = [], set(), set()
        for did, (doc, records) in changes.items():
            for r in records:
                if r["chunk_type"] != "child":
                    continue
                row = dict(r, id=r["chunk_id"], document_id=did, title=doc["title"], knowledge_base_id=kb)
                expected.add(row["id"])
                vec = r.get("embedding")
                if vec is None and job["operation"] != "import":
                    raise ValueError("缺少子块向量")
                prior = old.get(row["id"])
                if (prior and job["operation"] != "repair" and vec is not None
                        and prior["input_key"] == r.get("input_key") and prior["dim"] == len(vec)
                        and prior["embedding_model"] == r.get("embedding_model")
                        and all(prior[col] == row.get(col) for col in COLUMNS)):
                    retained.add(row["id"])
                    continue
                args = [Jsonb(row[col]) if col in JSON_FIELDS else row.get(col) for col in COLUMNS]
                values.append(args + [seq, vector_literal(vec) if vec is not None else None,
                                      r.get("embedding_model"), r.get("input_key")])
        expired = list(old.keys() - retained)
        if expired:
            pg.execute("""UPDATE kb_index.search_chunks SET valid_to=%s WHERE knowledge_base_id=%s
                       AND id=ANY(%s::uuid[]) AND valid_to IS NULL""", (seq, kb, expired))
        if values:
            with pg.cursor() as cur:
                cur.executemany("INSERT INTO kb_index.search_chunks (" + ",".join(COLUMNS) +
                    ",valid_from,embedding,embedding_model,input_key) VALUES (" +
                    "%s," * len(COLUMNS) + "%s,%s::vector,%s,%s)", values)
        rows = self.rows(pg, kb, seq, ids)
        if {r["chunk_id"] for r in rows} != expected:
            raise RuntimeError("检索批次与子块集合不一致")
        if append:
            rows.sort(key=lambda r: r["chunk_index"])
        # Reuse snapshots for unchanged IDs only after the tokenizer/text check in build().
        for row in rows:
            prior = old.get(row["chunk_id"])
            if prior:
                row.update(_signature=prior["signature"], _counts=prior["counts"])
        snapshots = []
        delta = build(rows, snapshots=snapshots)
        saved = {cid: (sig, counts) for cid, sig, counts in snapshots}
        with pg.cursor() as cur:
            updates = []
            for cid in expected - retained:
                sig, counts = saved[cid] if cid in saved else (old[cid]["signature"], old[cid]["counts"])
                updates.append((sig, Jsonb(counts), kb, cid, seq))
            if updates:
                cur.executemany("""UPDATE kb_index.search_chunks SET signature=%s,counts=%s
                    WHERE knowledge_base_id=%s AND id=%s AND valid_from=%s""", updates)
        pg.execute("INSERT INTO kb_index.index_batches VALUES (%s,%s,%s)", (kb, seq, job["event_id"]))
        return delta

    def discard_projection(self, job):
        args = (job["knowledge_base_id"], job["seq"])
        with self.connect() as pg:
            pg.execute("DELETE FROM kb_index.search_chunks WHERE knowledge_base_id=%s AND valid_from=%s", args)
            pg.execute("UPDATE kb_index.search_chunks SET valid_to=NULL WHERE knowledge_base_id=%s AND valid_to=%s", args)
            pg.execute("DELETE FROM kb_index.index_batches WHERE knowledge_base_id=%s AND seq=%s", args)

    def collect(self, job):
        with self.connect() as pg:
            pg.execute("DELETE FROM kb_index.search_chunks WHERE knowledge_base_id=%s AND valid_to<=%s",
                       (job["knowledge_base_id"], job["seq"]))

