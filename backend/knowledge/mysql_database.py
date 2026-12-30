"""Published business records. PostgreSQL connections never enter this module."""
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pymysql

from .database import DocumentConflict

BASE = "id,name,description,created_at,updated_at"
DOC = ("id,knowledge_base_id,title,filename,file_type,file_path,status,error_message,"
       "chunking_version,content_hash,version,created_at,updated_at")
CHUNK = ("chunk_id document_id parent_id chunk_type content chunk_index page_number legacy_chunk_id "
         "heading_path page_numbers protected_terms start_offset end_offset table_header_repeated "
         "context_text retrieval_text retrieval_mode context_status fallback_reason context_metadata").split()
LIVE = "chunks c JOIN documents d ON d.id=c.document_id AND d.current_seq=c.seq"


def now():
    return datetime.now(timezone.utc)


def dump(value):
    return json.dumps(value, default=str, ensure_ascii=False, allow_nan=False)


def encode(value):
    if isinstance(value, UUID):
        return value.bytes
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def unpack(row):
    if row is None:
        return None
    for key, value in row.items():
        if isinstance(value, bytes) and len(value) == 16:
            row[key] = UUID(bytes=value)
        elif isinstance(value, datetime):
            row[key] = value.replace(tzinfo=timezone.utc)
        elif key in ("parsed_content", "payload", "metadata") and isinstance(value, str):
            row[key] = json.loads(value)
    return row


class Session:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, args=()):
        cur = self.conn.cursor()
        cur.execute(sql, tuple(map(encode, args)))
        return cur

    def one(self, sql, args=()):
        return unpack(self.execute(sql, args).fetchone())

    def all(self, sql, args=()):
        return [unpack(r) for r in self.execute(sql, args).fetchall()]


def mysql():
    return pymysql.connect(host=os.getenv("MYSQL_HOST", "127.0.0.1"),
                           port=int(os.getenv("MYSQL_PORT", "3306")),
                           user=os.getenv("MYSQL_USER", "knowledge"),
                           password=os.environ["MYSQL_PASSWORD"],
                           database=os.getenv("MYSQL_DATABASE", "knowledge"),
                           charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
                           init_command="SET time_zone = '+00:00'", connect_timeout=5,
                           read_timeout=90, write_timeout=90)


@contextmanager
def transaction():
    with mysql() as conn:
        yield Session(conn)
        conn.commit()


@contextmanager
def mutex(key):
    # Connection-scoped locks are released on disconnect, including process exit.
    with mysql() as conn:
        session = Session(conn)
        if session.one("SELECT GET_LOCK(%s, 30) AS acquired", ("kb:" + str(key),))["acquired"] != 1:
            raise DocumentConflict("知识库正在同步，请稍后重试")
        yield session


def require(tx, kb_id, lock=""):
    row = tx.one("SELECT * FROM knowledge_bases WHERE id=%s " + lock, (kb_id,))
    from .tenancy import current
    scope = current.get()
    if row is None or (scope and row["tenant_id"] != scope.tenant):
        raise KeyError("知识库不存在")
    return row


def chunk_row(record):
    result = {key: record["payload"].get(key) for key in CHUNK}
    for key in ("chunk_id", "parent_id", "document_id"):
        result[key] = record[key]
    return result


def store_header(tx, doc, seq):
    fields = DOC.split(",") + ["current_seq"]
    update = ",".join(f"{k} = incoming.{k}" for k in fields if k not in ("id", "knowledge_base_id"))
    tx.execute(f"INSERT INTO documents ({DOC},current_seq) VALUES (" +
               ",".join(["%s"] * len(fields)) + ") AS incoming ON DUPLICATE KEY UPDATE " + update,
               [doc.get(k) for k in fields[:-1]] + [seq])
    from .tenancy import new_policy
    new_policy(tx, doc["id"])


class Catalog:
    business = staticmethod(transaction)
    require_knowledge_base = staticmethod(require)

    @staticmethod
    def upload_guard(kb_id):
        return mutex("upload:" + str(kb_id))

    @staticmethod
    def init_mysql():
        with transaction() as tx:
            for stmt in Path(__file__).with_name("mysql_schema.sql").read_text("utf8").split(";"):
                if stmt.strip():
                    tx.execute(stmt)

    def list_knowledge_bases(self):
        from .tenancy import current, visibility
        scope = current.get()
        clause, params = visibility()
        where = "WHERE k.tenant_id=%s" if scope else ""
        with transaction() as tx:
            return tx.all(f"""SELECT {BASE},
                (SELECT COUNT(*) FROM documents d WHERE d.knowledge_base_id=k.id AND {clause}) document_count,
                (SELECT COUNT(*) FROM {LIVE} WHERE d.knowledge_base_id=k.id AND {clause} AND c.chunk_type='child') total_chunks,
                (SELECT COUNT(*) FROM {LIVE} WHERE d.knowledge_base_id=k.id AND {clause} AND c.chunk_type='parent') parent_chunks
                FROM knowledge_bases k {where} ORDER BY k.created_at,k.id""",
                          params * 3 + ((scope.tenant,) if scope else ()))

    def update_knowledge_base(self, kb_id, name, description, expected_updated_at):
        try:
            with transaction() as tx:
                base = require(tx, kb_id, "FOR UPDATE")
                if base["updated_at"] != expected_updated_at:
                    raise DocumentConflict("知识库已变化，请重新打开编辑窗口")
                tx.execute("UPDATE knowledge_bases SET name=%s,description=%s,updated_at=%s WHERE id=%s",
                           (name, description, now(), kb_id))
                return tx.one(f"SELECT {BASE} FROM knowledge_bases WHERE id=%s", (kb_id,))
        except pymysql.err.IntegrityError as exc:
            if exc.args[0] == 1062:
                raise DocumentConflict("知识库名称已存在") from exc
            raise

    def create_knowledge_base(self, kb_id, name, description, created=None, updated=None):
        stamp = now()
        try:
            with transaction() as tx:
                from .tenancy import current, register
                scope = current.get()
                values = (kb_id, name, description, created or stamp, updated or stamp)
                if scope:
                    tx.execute(f"INSERT INTO knowledge_bases ({BASE},tenant_id) VALUES (%s,%s,%s,%s,%s,%s)",
                               (*values, scope.tenant))
                    tx.execute("UPDATE tenants SET default_kb=%s WHERE id=%s AND default_kb IS NULL",
                               (kb_id,scope.tenant))
                    with self.connect() as pg:
                        register(pg,kb_id,scope.tenant)
                else:
                    tx.execute(f"INSERT INTO knowledge_bases ({BASE}) VALUES (%s,%s,%s,%s,%s)",values)
                return tx.one(f"SELECT {BASE} FROM knowledge_bases WHERE id=%s", (kb_id,))
        except pymysql.err.IntegrityError as exc:
            if exc.args[0] == 1062:
                raise DocumentConflict("知识库名称已存在") from exc
            raise

    def list_documents(self, kb_id):
        from .tenancy import visibility
        clause, params = visibility()
        with transaction() as tx:
            require(tx, kb_id)
            return tx.all(f"""SELECT {DOC},
                (SELECT COUNT(*) FROM chunks c WHERE c.document_id=d.id AND c.seq=d.current_seq
                 AND c.chunk_type='child') total_chunks,
                (SELECT COUNT(*) FROM chunks c WHERE c.document_id=d.id AND c.seq=d.current_seq
                 AND c.chunk_type='parent') parent_chunks
                FROM documents d WHERE knowledge_base_id=%s AND {clause} ORDER BY created_at,id""", (kb_id,*params))

    def get_document(self, document_id):
        with transaction() as tx:
            from .tenancy import document_access
            document_access(tx, document_id)
            row = tx.one("""SELECT d.*,r.content,r.parsed_content FROM documents d
                LEFT JOIN document_revisions r ON r.document_id=d.id AND r.seq=d.current_seq
                WHERE d.id=%s""", (document_id,))
            if row is None:
                raise KeyError("文档不存在")
            row.pop("current_seq")
            return row

    def list_chunks(self, document_id, chunk_type=None, parent_id=None):
        with transaction() as tx:
            from .tenancy import document_access
            document_access(tx, document_id)
            if not tx.one("SELECT id FROM documents WHERE id=%s", (document_id,)):
                raise KeyError("文档不存在")
            rows = tx.all(f"""SELECT c.* FROM {LIVE} WHERE d.id=%s
                AND (%s IS NULL OR c.chunk_type=%s) AND (%s IS NULL OR c.parent_id=%s)
                ORDER BY c.chunk_type DESC,c.chunk_index,c.chunk_id""",
                          (document_id, chunk_type, chunk_type, parent_id, parent_id))
            return [chunk_row(r) for r in rows]

    def get_chunk(self, chunk_id):
        with transaction() as tx:
            r = tx.one(f"SELECT c.*,d.title,d.knowledge_base_id FROM {LIVE} WHERE c.chunk_id=%s", (chunk_id,))
            if not r:
                raise KeyError("分块不存在")
            from .tenancy import document_access
            document_access(tx, r["document_id"])
            return dict(chunk_row(r), title=r["title"], knowledge_base_id=r["knowledge_base_id"])

    def chunk_counts(self, kb_id):
        from .tenancy import visibility
        clause, params = visibility()
        with transaction() as tx:
            require(tx, kb_id)
            return tx.one(f"""SELECT COUNT(IF(chunk_type='parent',1,NULL)) parent_chunks,
                COUNT(IF(chunk_type='child',1,NULL)) child_chunks FROM {LIVE}
                WHERE d.knowledge_base_id=%s AND {clause}""", (kb_id,*params))

    def count(self, kb_id):
        return self.chunk_counts(kb_id)["child_chunks"]

    def total_child_count(self):
        with transaction() as tx:
            return tx.one(f"SELECT COUNT(*) n FROM {LIVE} WHERE chunk_type='child'")["n"]

    def find_duplicate(self, kb_id, filename, digest):
        with transaction() as tx:
            row = tx.one("""SELECT id FROM documents WHERE knowledge_base_id=%s AND filename=%s
                AND content_hash=%s AND status='completed' ORDER BY created_at LIMIT 1""",
                          (kb_id, filename, digest))
            if row:
                from .tenancy import document_access
                document_access(tx,row["id"])
            return row

    def occupied(self, kb_id, did):
        with transaction() as tx:
            require(tx, kb_id)
            return tx.one("SELECT id,status FROM documents WHERE id=%s", (did,))

    def read_contexts(self, document_id, keys):
        with transaction() as tx:
            rows = tx.all(f"SELECT c.cache_key,c.payload FROM {LIVE} WHERE d.id=%s AND c.cache_key IS NOT NULL",
                          (document_id,))
            return {r["cache_key"]: r["payload"]["context_text"] for r in rows if r["cache_key"] in keys}

    def uploaded_document_ids(self, kb_id, file_path):
        with transaction() as tx:
            from .tenancy import visibility
            clause, params = visibility()
            return [r["id"] for r in tx.all(f"""SELECT id FROM documents d WHERE knowledge_base_id=%s AND {clause}
                AND file_path=%s AND status='completed' ORDER BY created_at,id""", (kb_id, *params, str(file_path)))]

    def file_is_referenced(self, path):
        with transaction() as tx:
            return bool(tx.one("SELECT 1 FROM documents WHERE file_path=%s LIMIT 1", (str(path),)))

    def start_upload(self, kb_id, document_id, filename, file_type, file_path, title, digest=None):
        with transaction() as tx:
            require(tx, kb_id, "FOR UPDATE")
            row = tx.one("SELECT * FROM documents WHERE id=%s FOR UPDATE", (document_id,))
            if row and row["status"] == "completed":
                return False
            if row and row["status"] != "failed":
                raise DocumentConflict("文档正在处理")
            store_header(tx, dict(id=document_id, knowledge_base_id=kb_id, filename=filename,
                         file_path=str(file_path), file_type=file_type, title=title, content_hash=digest,
                         status="pending", version=1, created_at=now(), updated_at=now()), None)
            return True

    def update_document_status(self, document_id, status, error=None, parsed=None):
        with transaction() as tx:
            tx.execute("""UPDATE documents SET status=%s,error_message=%s,title=COALESCE(%s,title),
                       updated_at=UTC_TIMESTAMP(6) WHERE id=%s AND status<>'completed'""",
                       (status, error, parsed.title if parsed else None, document_id))

