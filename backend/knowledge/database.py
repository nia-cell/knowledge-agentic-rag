"""PostgreSQL 数据访问。每次写入使用独立事务，片段与向量一起提交。"""
import hashlib
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .vector_search import VectorSearch


DEFAULT_KB_ID = UUID("00000000-0000-4000-8000-000000000001")


def vector_literal(vector) -> str:
    """把 Embedding 数组转成 PGVector 支持的输入格式。"""
    return "[" + ",".join(str(float(value)) for value in vector) + "]"


class DocumentConflict(ValueError):
    """当前文档版本已变化，客户端需要重新读取。"""


class Database:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.vectors = VectorSearch()

    def connect(self):
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def business(self):
        return self.connect()

    @contextmanager
    def snapshot(self, kb_id):
        with self.connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield conn, self.search_state(conn, kb_id)

    def initialize(self):
        with self.connect() as conn:
            schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            conn.execute(schema)
        # 表结构先提交，避免建图期间持有初始化 DDL 的排他锁。
        with self.connect() as conn:
            self.vectors.initialize(conn)

    def backfill_document_hashes(self):
        """只填充历史元数据，不改变文档 ID、版本或索引。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, file_path, content FROM documents WHERE content_hash IS NULL AND status = 'completed'"
            ).fetchall()
            for row in rows:
                if row["file_path"]:
                    source = Path(row["file_path"])
                    if not source.is_file():
                        continue
                    digest = hashlib.sha256(source.read_bytes()).hexdigest()
                elif row["content"] is not None:
                    digest = hashlib.sha256(row["content"].encode("utf-8")).hexdigest()
                else:
                    continue
                conn.execute("UPDATE documents SET content_hash = %s WHERE id = %s AND content_hash IS NULL",
                             (digest, row["id"]))

    def find_duplicate(self, kb_id, filename, digest):
        with self.connect() as conn:
            return conn.execute("""SELECT id FROM documents
                WHERE knowledge_base_id = %s AND filename = %s AND content_hash = %s
                AND status = 'completed' ORDER BY created_at LIMIT 1""", (kb_id, filename, digest)).fetchone()

    def replace_document(self, conn, previous, parsed, records, filename, file_type, file_path, digest, chunking_version):
        current = conn.execute("SELECT version, status FROM documents WHERE id = %s FOR UPDATE",
                               (previous["id"],)).fetchone()
        if not current or current["version"] != previous["version"] or current["status"] != "completed":
            raise DocumentConflict("文档版本已变化，请重新读取文档后再提交")
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (previous["id"],))
        self.insert_chunks(conn, previous["id"], records)
        conn.execute("""UPDATE documents SET title = %s, filename = %s, file_type = %s, file_path = %s,
            content = %s, parsed_content = %s, content_hash = %s, version = version + 1,
            chunking_version = %s, status = 'completed', error_message = NULL, updated_at = now()
            WHERE id = %s""",
            (parsed.title, filename, file_type, str(file_path) if file_path else None, parsed.content,
             Jsonb(parsed.model_dump()), digest, chunking_version, previous["id"]))
        conn.execute("UPDATE knowledge_bases SET updated_at = now() WHERE id = %s", (previous["knowledge_base_id"],))

    def delete_document(self, conn, previous):
        current = conn.execute("SELECT version, status FROM documents WHERE id = %s FOR UPDATE",
                               (previous["id"],)).fetchone()
        if current is None:
            raise KeyError("文档不存在或已删除")
        if current["version"] != previous["version"] or current["status"] != previous["status"]:
            raise DocumentConflict("文档已变化，请刷新后再删除")
        counts = conn.execute("""SELECT
            count(*) FILTER (WHERE chunk_type = 'parent') AS deleted_parent_chunks,
            count(*) FILTER (WHERE chunk_type = 'child') AS deleted_child_chunks
            FROM chunks WHERE document_id = %s""", (previous["id"],)).fetchone()
        counts["deleted_cache_entries"] = conn.execute(
            "SELECT count(*) AS n FROM context_cache WHERE document_id = %s", (previous["id"],)).fetchone()["n"]
        # documents 的外键 ON DELETE CASCADE 同时删除分块、向量和背景缓存。
        conn.execute("DELETE FROM documents WHERE id = %s", (previous["id"],))
        conn.execute("UPDATE knowledge_bases SET updated_at = now() WHERE id = %s", (previous["knowledge_base_id"],))
        return counts

    def file_is_referenced(self, path):
        with self.connect() as conn:
            return conn.execute("SELECT EXISTS(SELECT 1 FROM documents WHERE file_path = %s) AS used",
                                (str(path),)).fetchone()["used"]

    def delete_knowledge_base(self, conn, kb_id, expected_updated_at=None):
        base = conn.execute("SELECT * FROM knowledge_bases WHERE id = %s FOR UPDATE", (kb_id,)).fetchone()
        if base is None:
            raise KeyError("知识库不存在或已删除")
        if expected_updated_at is not None and base["updated_at"] != expected_updated_at:
            raise DocumentConflict("知识库内容已变化，请刷新后重新确认删除")
        documents = conn.execute("SELECT * FROM documents WHERE knowledge_base_id = %s FOR UPDATE",
                                 (kb_id,)).fetchall()
        if any(d["status"] in ("pending", "parsing", "indexing") for d in documents):
            raise DocumentConflict("知识库中有文档正在处理，请完成后再删除")
        counts = conn.execute("""SELECT
            count(*) FILTER (WHERE c.chunk_type = 'parent') AS deleted_parent_chunks,
            count(*) FILTER (WHERE c.chunk_type = 'child') AS deleted_child_chunks
            FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.knowledge_base_id = %s""",
            (kb_id,)).fetchone()
        counts["deleted_documents"] = len(documents)
        counts["deleted_cache_entries"] = conn.execute("""SELECT count(*) AS n FROM context_cache c
            JOIN documents d ON d.id = c.document_id WHERE d.knowledge_base_id = %s""",
            (kb_id,)).fetchone()["n"]
        conn.execute("DELETE FROM knowledge_bases WHERE id = %s", (kb_id,))
        return documents, counts

    def require_knowledge_base(self, conn, kb_id: UUID):
        row = conn.execute("SELECT * FROM knowledge_bases WHERE id = %s", (kb_id,)).fetchone()
        if row is None:
            raise KeyError("知识库不存在")
        return row

    def total_child_count(self):
        with self.connect() as conn:
            return conn.execute("SELECT count(*) AS total FROM chunks WHERE chunk_type = 'child'").fetchone()["total"]

    def insert_document(self, conn, kb_id, document_id, document, chunks):
        """在同一事务写入原始文档记录和所有已向量化片段。"""
        inserted = conn.execute(
            """INSERT INTO documents
               (id, knowledge_base_id, title, filename, file_type, content, parsed_content, content_hash, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'completed')
               ON CONFLICT (id) DO NOTHING RETURNING id""",
            (document_id, kb_id, document["title"], document["filename"],
             document["file_type"], document.get("content"),
             Jsonb(document["parsed_content"]) if document.get("parsed_content") else None,
             hashlib.sha256(document["content"].encode("utf8")).hexdigest()),
        ).fetchone()
        if inserted is None:
            return 0

        self.insert_chunks(conn, document_id, chunks)
        conn.execute("UPDATE knowledge_bases SET updated_at = now() WHERE id = %s", (kb_id,))
        return sum(chunk.get("chunk_type", "child") == "child" for chunk in chunks)

    def read_contexts(self, document_id, keys):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT cache_key, context_text FROM context_cache WHERE document_id = %s AND cache_key = ANY(%s)",
                (document_id, keys)).fetchall()
            return {r["cache_key"]: r["context_text"] for r in rows}

    def insert_chunks(self, conn, document_id, chunks):
        for chunk in chunks:
            conn.execute(
                """INSERT INTO chunks
                   (id, document_id, parent_id, chunk_type, content, chunk_index, page_number,
                    embedding, embedding_model, legacy_chunk_id, heading_path, page_numbers,
                    protected_terms, start_offset, end_offset, table_header_repeated,
                    context_text, retrieval_text, retrieval_mode, context_status, fallback_reason, context_metadata)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s,
                           %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (chunk["chunk_id"], document_id, chunk.get("parent_id"), chunk.get("chunk_type", "child"),
                 chunk["content"], chunk["chunk_index"], chunk.get("page_number"),
                 vector_literal(chunk["embedding"]) if chunk.get("embedding") is not None else None,
                 chunk.get("embedding_model"), chunk.get("legacy_chunk_id"),
                 Jsonb(chunk.get("heading_path", [])), Jsonb(chunk.get("page_numbers", [])),
                 Jsonb(chunk.get("protected_terms", [])), chunk.get("start_offset"), chunk.get("end_offset"),
                 chunk.get("table_header_repeated", False), chunk.get("context_text"), chunk.get("retrieval_text"),
                  chunk.get("retrieval_mode", "standard"), chunk.get("context_status", "legacy"),
                  chunk.get("fallback_reason"), Jsonb(chunk.get("context_metadata", {}))),
            )
            if chunk.get("cache_key"):
                conn.execute("""INSERT INTO context_cache (document_id, cache_key, context_text)
                                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                             (document_id, chunk["cache_key"], chunk["context_text"]))

    def get_document(self, document_id):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = %s", (document_id,)).fetchone()
            if row is None:
                raise KeyError("文档不存在")
            return row

    def uploaded_document_ids(self, kb_id, file_path):
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT id FROM documents WHERE knowledge_base_id = %s AND file_path = %s
                   AND status = 'completed' ORDER BY created_at, id""",
                (kb_id, str(file_path)),
            ).fetchall()
            return [row["id"] for row in rows]

    def start_upload(self, kb_id, document_id, filename, file_type, file_path, title, digest=None):
        """创建上传记录；失败或中断的同一文件可重新上传。"""
        with self.connect() as conn:
            self.require_knowledge_base(conn, kb_id)
            row = conn.execute("SELECT status FROM documents WHERE id = %s", (document_id,)).fetchone()
            if row and row["status"] == "completed":
                return False
            conn.execute(
                """INSERT INTO documents
                   (id, knowledge_base_id, title, filename, file_type, file_path, content_hash, status)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending')
                   ON CONFLICT (id) DO UPDATE SET status = 'pending', file_path = EXCLUDED.file_path,
                   error_message = NULL, content = NULL, parsed_content = NULL, content_hash = EXCLUDED.content_hash, updated_at = now()""",
                (document_id, kb_id, title, filename, file_type, str(file_path), digest),
            )
            return True

    def update_document_status(self, document_id, status, error=None, parsed=None):
        with self.connect() as conn:
            if parsed is None:
                conn.execute(
                    """UPDATE documents SET status = %s, error_message = %s, updated_at = now()
                       WHERE id = %s""", (status, error, document_id)
                )
            else:
                conn.execute(
                    """UPDATE documents SET title = %s, content = %s, parsed_content = %s,
                       status = %s, error_message = %s, updated_at = now() WHERE id = %s""",
                    (parsed.title, parsed.content, Jsonb(parsed.model_dump()), status, error, document_id)
                )

    def finish_upload(self, conn, kb_id, document_id, chunks, *, chunking_version, parsed):
        self.insert_chunks(conn, document_id, chunks)
        conn.execute(
            """UPDATE documents SET status = 'completed', chunking_version = %s,
               parsed_content = %s, error_message = NULL, updated_at = now() WHERE id = %s""",
            (chunking_version, Jsonb(parsed.model_dump()), document_id)
        )
        conn.execute("UPDATE knowledge_bases SET updated_at = now() WHERE id = %s", (kb_id,))

    def list_knowledge_bases(self):
        with self.connect() as conn:
            return conn.execute(
                """SELECT k.*, (SELECT count(*) FROM documents d WHERE d.knowledge_base_id = k.id) AS document_count,
                   (SELECT count(*) FROM chunks c JOIN documents d ON c.document_id = d.id
                    WHERE d.knowledge_base_id = k.id AND c.chunk_type = 'child') AS total_chunks,
                   (SELECT count(*) FROM chunks c JOIN documents d ON c.document_id = d.id
                    WHERE d.knowledge_base_id = k.id AND c.chunk_type = 'parent') AS parent_chunks
                   FROM knowledge_bases k ORDER BY k.created_at, k.id"""
            ).fetchall()

    def update_knowledge_base(self, kb_id, name, description, expected_updated_at):
        with self.connect() as conn:
            base = conn.execute("SELECT * FROM knowledge_bases WHERE id=%s FOR UPDATE", (kb_id,)).fetchone()
            if not base:
                raise KeyError("知识库不存在或已删除")
            if base["updated_at"] != expected_updated_at:
                raise DocumentConflict("知识库已变化，请重新打开编辑窗口")
            return conn.execute("""UPDATE knowledge_bases SET name=%s, description=%s,
                updated_at=clock_timestamp() WHERE id=%s RETURNING *""", (name, description, kb_id)).fetchone()

    def create_knowledge_base(self, kb_id, name, description):
        with self.connect() as conn:
            return conn.execute(
                """INSERT INTO knowledge_bases (id, name, description) VALUES (%s, %s, %s)
                   RETURNING *""", (kb_id, name, description)
            ).fetchone()

    def list_documents(self, kb_id):
        with self.connect() as conn:
            self.require_knowledge_base(conn, kb_id)
            return conn.execute(
                """SELECT d.id, d.knowledge_base_id, d.title, d.filename, d.file_type, d.file_path,
                   d.status, d.error_message, d.chunking_version, d.content_hash, d.version, d.created_at, d.updated_at,
                   (SELECT count(*) FROM chunks c WHERE c.document_id = d.id AND c.chunk_type = 'child') AS total_chunks,
                   (SELECT count(*) FROM chunks c WHERE c.document_id = d.id AND c.chunk_type = 'parent') AS parent_chunks
                   FROM documents d WHERE d.knowledge_base_id = %s ORDER BY d.created_at, d.id""",
                (kb_id,),
            ).fetchall()

    def list_chunks(self, document_id, chunk_type=None, parent_id=None):
        with self.connect() as conn:
            if conn.execute("SELECT id FROM documents WHERE id = %s", (document_id,)).fetchone() is None:
                raise KeyError("文档不存在")
            return conn.execute(
                """SELECT id AS chunk_id, document_id, parent_id, chunk_type, content, chunk_index,
                          page_number, legacy_chunk_id, heading_path, page_numbers, protected_terms,
                          start_offset, end_offset, table_header_repeated, context_text, retrieval_text,
                          retrieval_mode, context_status, fallback_reason, context_metadata FROM chunks WHERE document_id = %s
                          AND (%s::text IS NULL OR chunk_type = %s)
                          AND (%s::uuid IS NULL OR parent_id = %s)
                   ORDER BY CASE WHEN chunk_type = 'parent' THEN 0 ELSE 1 END, chunk_index, id""",
                (document_id, chunk_type, chunk_type, parent_id, parent_id)
            ).fetchall()

    def get_chunk(self, chunk_id):
        with self.connect() as conn:
            row = conn.execute(
                """SELECT c.id AS chunk_id, c.document_id, c.parent_id, c.chunk_type, c.content,
                          c.context_text, c.retrieval_text, c.retrieval_mode, c.context_status,
                          c.fallback_reason, c.context_metadata,
                          c.chunk_index, c.page_number, c.legacy_chunk_id, d.title, d.knowledge_base_id,
                          c.heading_path, c.page_numbers, c.protected_terms, c.start_offset, c.end_offset,
                          c.table_header_repeated
                   FROM chunks c JOIN documents d ON c.document_id = d.id WHERE c.id = %s""",
                (chunk_id,)
            ).fetchone()
            if row is None:
                raise KeyError("分块不存在")
            return row

    def count(self, kb_id):
        with self.connect() as conn:
            self.require_knowledge_base(conn, kb_id)
            return conn.execute(
                """SELECT count(*) AS total FROM chunks c JOIN documents d ON c.document_id = d.id
                   WHERE d.knowledge_base_id = %s AND c.chunk_type = 'child'""", (kb_id,)
            ).fetchone()["total"]

    def advance_bm25(self, conn, kb_id, tail_document=None):
        return conn.execute("""
            INSERT INTO bm25_versions (knowledge_base_id, version, tail_document) VALUES (%s, 1, %s)
            ON CONFLICT (knowledge_base_id) DO UPDATE SET version = bm25_versions.version + 1,
                tail_document = EXCLUDED.tail_document
            RETURNING version
        """, (kb_id, tail_document)).fetchone()["version"]

    def save_snapshots(self, conn, snapshots):
        if snapshots:
            with conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO bm25_snapshots (chunk_id, signature, counts) VALUES (%s,%s,%s)
                    ON CONFLICT (chunk_id) DO UPDATE SET signature=EXCLUDED.signature, counts=EXCLUDED.counts
                """, [(cid, signature, Jsonb(counts)) for cid, signature, counts in snapshots])

    def retrieval_rows(self, kb_id, document_ids=None, conn=None):
        if conn is None:
            with self.connect() as connection:
                self.require_knowledge_base(connection, kb_id)
                return self.retrieval_rows(kb_id, document_ids, connection)
        params = [kb_id]
        predicate = ""
        if document_ids is not None:
            predicate = " AND c.document_id = ANY(%s::uuid[])"
            params.append(list(document_ids))
        return conn.execute(
            """SELECT c.id AS chunk_id, c.document_id, c.parent_id, c.chunk_type, c.content,
                      c.context_text, c.retrieval_text, c.retrieval_mode, c.context_status,
                      c.fallback_reason, c.context_metadata,
                       c.chunk_index, c.page_number, c.legacy_chunk_id, d.title, d.knowledge_base_id,
                       c.heading_path, c.page_numbers, c.protected_terms,
                      snap.signature AS _signature, snap.counts AS _counts
               FROM chunks c JOIN documents d ON c.document_id = d.id
               LEFT JOIN bm25_snapshots snap ON snap.chunk_id = c.id
               WHERE d.knowledge_base_id = %s AND c.chunk_type = 'child'
                 AND d.status = 'completed'""" + predicate + " ORDER BY c.id", params
        ).fetchall()

    def chunks_needing_embedding(self, model, dimension):
        """返回尚未使用当前模型和维度向量化的可检索子块。"""
        with self.connect() as conn:
            return conn.execute(
                """SELECT c.id AS chunk_id, c.content, c.heading_path, c.retrieval_text,
                          c.embedding_model
                   FROM chunks c JOIN documents d ON c.document_id = d.id
                   WHERE c.chunk_type = 'child' AND d.status = 'completed'
                     AND (c.embedding IS NULL
                          OR c.embedding_model IS DISTINCT FROM %s
                          OR vector_dims(c.embedding) IS DISTINCT FROM %s)
                   ORDER BY c.id""",
                (model, dimension),
            ).fetchall()

    def update_chunk_embeddings(self, model, rows):
        """在一个事务内批量更新子块向量和模型标记。"""
        with self.connect() as conn:
            for chunk_id, vector in rows:
                conn.execute(
                    "UPDATE chunks SET embedding = %s::vector, embedding_model = %s WHERE id = %s",
                    (vector, model, chunk_id),
                )

    def search_state(self, conn, kb_id):
        self.require_knowledge_base(conn, kb_id)
        return conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM chunks c JOIN documents d ON c.document_id = d.id
                WHERE d.knowledge_base_id = %s AND c.chunk_type = 'child' AND d.status = 'completed'
            ) AS populated, COALESCE(v.version, 0) AS version, v.tail_document
            FROM (SELECT 1) AS seed LEFT JOIN bm25_versions v ON v.knowledge_base_id = %s
        """, (kb_id, kb_id)).fetchone()

    def vector_search(self, kb_id, embedding, model, top_k):
        with self.connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            self.require_knowledge_base(conn, kb_id)
            return self.vectors.run(conn, kb_id, vector_literal(embedding), model, len(embedding), top_k)

    def chunk_counts(self, kb_id):
        with self.connect() as conn:
            self.require_knowledge_base(conn, kb_id)
            return conn.execute(
                """SELECT count(*) FILTER (WHERE c.chunk_type = 'parent') AS parent_chunks,
                          count(*) FILTER (WHERE c.chunk_type = 'child') AS child_chunks
                   FROM chunks c JOIN documents d ON d.id = c.document_id
                   WHERE d.knowledge_base_id = %s""", (kb_id,)
            ).fetchone()
