"""Synchronous publication with a durable MySQL outbox and idempotent compensation."""
import hashlib
import logging
import os
import time
from dataclasses import dataclass, field
from uuid import uuid4

import psycopg
import pymysql

from .database import DocumentConflict
from .mysql_database import Catalog, LIVE, dump, encode, mutex, now, require, store_header, transaction
from .search_projection import Projection

log = logging.getLogger(__name__)


@dataclass
class Batch:
    kb: object
    operation: str = "write"
    changes: dict = field(default_factory=dict)
    previous: dict = field(default_factory=dict)
    stamp: object = None
    expected_seq: int | None = None

    def add(self, document, chunks, previous=None):
        did = document["id"]
        if document["knowledge_base_id"] != self.kb or did in self.changes:
            raise DocumentConflict("批次文档重复或知识库不匹配")
        parents = {c["chunk_id"] for c in chunks if c["chunk_type"] == "parent"}
        if any(c.get("parent_id") and c["parent_id"] not in parents for c in chunks):
            raise ValueError("子块缺少同一修订的父块")
        self.changes[did] = (document, chunks)
        self.previous[did] = previous


def checked(tx, job, state):
    r = tx.one("SELECT state FROM index_outbox WHERE event_id=%s FOR UPDATE", (job["event_id"],))
    if not r or r["state"] != state:
        raise DocumentConflict("同步任务已结束或已失效")


class DualDatabase(Catalog, Projection):
    def initialize(self):
        self.init_mysql()
        with mutex("init"):
            self.init_projection()
            with transaction() as tx:
                jobs = tx.all("SELECT DISTINCT knowledge_base_id FROM index_outbox WHERE state IN ('pending','cleaning')")
            for row in jobs:
                kb = row["knowledge_base_id"]
                with mutex(kb):
                    self.recover(kb)

    def insert_document(self, batch, kb_id, document_id, document, chunks):
        doc = dict(document, id=document_id, knowledge_base_id=kb_id, version=1,
                   content_hash=hashlib.sha256(document["content"].encode()).hexdigest(),
                   status="completed", created_at=now(), updated_at=now())
        batch.add(doc, chunks)
        return sum(c["chunk_type"] == "child" for c in chunks)

    def finish_upload(self, batch, kb_id, document_id, chunks, *, chunking_version, parsed, previous=None):
        before = previous or self.get_document(document_id)
        if previous is None and before["status"] != "indexing":
            raise DocumentConflict("文件上传状态已变化")
        batch.add(dict(before, status="completed", title=parsed.title, content=parsed.content,
                       chunking_version=chunking_version, parsed_content=parsed.model_dump(),
                       error_message=None, updated_at=now()), chunks, before)

    def replace_document(self, batch, previous, parsed, records, filename, file_type, file_path, digest, chunking_version):
        doc = dict(previous, title=parsed.title, filename=filename, file_type=file_type,
                   file_path=str(file_path) if file_path else None, content=parsed.content,
                   parsed_content=parsed.model_dump(), content_hash=digest, version=previous["version"]+1,
                   chunking_version=chunking_version, updated_at=now())
        batch.add(doc, records, previous)

    def delete_document(self, batch, previous):
        with transaction() as tx:
            counts = tx.one(f"""SELECT COUNT(IF(c.chunk_type='parent',1,NULL)) deleted_parent_chunks,
                COUNT(IF(c.chunk_type='child',1,NULL)) deleted_child_chunks,
                COUNT(DISTINCT c.cache_key) deleted_cache_entries FROM {LIVE} WHERE d.id=%s""", (previous["id"],))
        batch.changes[previous["id"]] = (None, [])
        batch.previous[previous["id"]] = previous
        return counts

    def _stage(self, batch, event):
        with transaction() as tx:
            base = require(tx, batch.kb, "FOR UPDATE")
            if batch.expected_seq is not None and batch.expected_seq != base["published_seq"]:
                raise DocumentConflict("检索批次已变化，请重新校验")
            if batch.operation == "drop":
                if batch.stamp and batch.stamp != base["updated_at"]:
                    raise DocumentConflict("知识库内容已变化，请刷新后再确认删除")
                ids = {r["id"] for r in tx.all("SELECT id FROM documents WHERE knowledge_base_id=%s", (batch.kb,))}
                if ids != set(batch.changes):
                    raise DocumentConflict("知识库文档已经变化")
            seq = base["next_seq"]
            tx.execute("UPDATE knowledge_bases SET next_seq=next_seq+1 WHERE id=%s", (batch.kb,))
            tx.execute("""INSERT INTO index_outbox(event_id,knowledge_base_id,seq,operation,state)
                       VALUES (%s,%s,%s,%s,'pending')""", (event, batch.kb, seq, batch.operation))
            for did, (doc, chunks) in batch.changes.items():
                current = tx.one("SELECT * FROM documents WHERE id=%s FOR UPDATE", (did,))
                if current:
                    from .tenancy import document_access
                    document_access(tx,did,write=True)
                before = batch.previous[did]
                if bool(current) != bool(before) or (current and any(
                        current[k] != before[k] for k in ("version", "updated_at", "status", "knowledge_base_id"))):
                    raise DocumentConflict("文档版本已变化，请重新读取")
                tx.execute("INSERT INTO index_items VALUES (%s,%s,%s)", (event, did, "upsert" if doc else "delete"))
                if doc is None:
                    continue
                meta = {k: v for k,v in doc.items() if k not in ("content", "parsed_content")}
                tx.execute("""INSERT INTO document_revisions
                    (knowledge_base_id,document_id,seq,version,content,parsed_content,metadata)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (batch.kb, did, seq, doc["version"], doc.get("content"),
                     dump(doc["parsed_content"]) if doc.get("parsed_content") else None, dump(meta)))
                args = []
                for c in chunks:
                    payload = {k:v for k,v in c.items() if k not in ("embedding","chunk_id","document_id","parent_id")}
                    args.append((did.bytes, seq, c["chunk_id"].bytes, encode(c.get("parent_id")), c["chunk_type"],
                                 c["chunk_index"], dump(payload), c.get("cache_key")))
                if args:
                    with tx.conn.cursor() as cur:
                        cur.executemany("INSERT INTO chunks VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", args)
            return dict(event_id=event, knowledge_base_id=batch.kb, seq=seq, operation=batch.operation,
                        previous_seq=base["published_seq"])

    def _publish(self, batch, job, append):
        seq = job["seq"]
        with transaction() as tx:
            base = require(tx, batch.kb, "FOR UPDATE")
            checked(tx, job, "pending")
            if base["published_seq"] != job["previous_seq"]:
                raise DocumentConflict("检索版本已变化")
            for did, (doc, _) in batch.changes.items():
                if doc:
                    store_header(tx, doc, seq)
                else:
                    tx.execute("DELETE FROM documents WHERE id=%s AND knowledge_base_id=%s", (did, batch.kb))
                tx.execute("DELETE FROM document_revisions WHERE document_id=%s AND seq<%s", (did, seq))
            if any(doc is None for doc, _ in batch.changes.values()):
                from .tenancy import current as request_scope
                scope = request_scope.get()
                if scope:
                    tx.execute("UPDATE tenants SET acl_version=acl_version+1 WHERE id=%s",(scope.tenant,))
            if batch.operation == "drop":
                tx.execute("DELETE FROM knowledge_bases WHERE id=%s", (batch.kb,))
                from .tenancy import current
                scope = current.get()
                if scope:
                    tx.execute("""UPDATE tenants SET default_kb=(SELECT id FROM knowledge_bases
                        WHERE tenant_id=%s ORDER BY created_at,id LIMIT 1) WHERE id=%s AND default_kb=%s""",
                        (scope.tenant,scope.tenant,batch.kb))
            else:
                tx.execute("""UPDATE knowledge_bases SET published_seq=%s,tail_document=%s,updated_at=%s
                    WHERE id=%s""", (seq, next(iter(batch.changes)) if append else None,
                                    batch.stamp or now(), batch.kb))
            tx.execute("UPDATE index_outbox SET state='cleaning' WHERE event_id=%s", (job["event_id"],))

    def _settle(self, event, error):
        # Read the commit decision under a row lock, including after an ambiguous COMMIT.
        with transaction() as tx:
            job = tx.one("SELECT * FROM index_outbox WHERE event_id=%s FOR UPDATE", (event,))
            if not job or job["state"] == "failed":
                return False
            if job["state"] == "pending":
                self.discard_projection(job)
                tx.execute("DELETE FROM document_revisions WHERE knowledge_base_id=%s AND seq=%s",
                           (job["knowledge_base_id"],job["seq"]))
                tx.execute("UPDATE index_outbox SET state='failed',error_message=%s WHERE event_id=%s",
                           (error, event))
                return False
            if job["state"] == "cleaning":
                self.collect(job)
                tx.execute("UPDATE index_outbox SET state='done' WHERE event_id=%s", (event,))
            return True

    def recover(self, kb):
        with transaction() as tx:
            jobs = tx.all("""SELECT event_id FROM index_outbox WHERE knowledge_base_id=%s
                AND state IN ('pending','cleaning') ORDER BY seq""", (kb,))
        for job in jobs:
            self._settle(job["event_id"], "interrupted before publication")

    def _prepare(self, job, changes, build, append):
        for attempt in range(4):
            try:
                with transaction() as tx:
                    checked(tx, job, "pending")
                    tx.execute("UPDATE index_outbox SET attempts=attempts+1 WHERE event_id=%s", (job["event_id"],))
                with self.connect() as pg:
                    # A COMMIT reply can be lost. Reuse the committed batch, never append it twice.
                    if pg.execute("SELECT 1 FROM kb_index.index_batches WHERE event_id=%s", (job["event_id"],)).fetchone():
                        rows = self.rows(pg, job["knowledge_base_id"], job["seq"], changes)
                        if append:
                            rows.sort(key=lambda r:r["chunk_index"])
                        return build(rows)
                    return self.project(pg, job, changes, build, append)
            except (psycopg.OperationalError, pymysql.OperationalError):
                if attempt == 3:
                    raise
                time.sleep(float(os.getenv("INDEX_RETRY_SECONDS", "5")) * (1, 3, 12)[attempt])

    def sync(self, batch, build, append=False):
        event = uuid4()
        with mutex(batch.kb):
            self.recover(batch.kb)
            job = self._stage(batch, event)
            delta = None
            try:
                delta = self._prepare(job, batch.changes, build, append)
                self._publish(batch, job, append)
            except Exception as exc:
                if not self._settle(event, type(exc).__name__):
                    raise
            try:
                self._settle(event, "")
            except Exception:
                log.exception("Committed batch %s will be collected on recovery", event)
            return job, delta

    def drop(self, kb, expected, build):
        docs = self.list_documents(kb)
        if any(d["status"] in ("pending","parsing","indexing") for d in docs):
            raise DocumentConflict("知识库中有文档正在处理")
        batch = Batch(kb, "drop", stamp=expected)
        counts = dict(deleted_documents=len(docs), deleted_parent_chunks=0,
                      deleted_child_chunks=0, deleted_cache_entries=0)
        for doc in docs:
            for key,n in self.delete_document(batch, doc).items():
                counts[key] += n
        self.sync(batch, build)
        return docs, counts

