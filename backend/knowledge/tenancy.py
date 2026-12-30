"""Authenticated tenant scope. Only offline maintenance runs without a request scope."""
import os
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from .database import DEFAULT_KB_ID
from .mysql_database import LIVE, dump, mutex, transaction

FIRST = "00000000-0000-4000-8000-000000000010"
current = ContextVar("knowledge_scope", default=None)


@dataclass(frozen=True)
class Scope:
    tenant: str
    name: str
    uid: str
    role: str
    version: int
    revision: int
    default: UUID | None

    @property
    def admin(self):
        return self.role == "admin"


def enabled():
    return os.environ.get("KNOWLEDGE_TENANCY") == "on"


def identity(user):
    with transaction() as tx:
        row = tx.one("""SELECT t.*,u.role_name FROM auth_users u JOIN tenants t ON t.id=u.tenant_id
            WHERE u.id=%s AND u.enabled=1 AND u.revision=%s""", (user["id"], user["revision"]))
        if not row:
            raise KeyError("账号不可用")
        return Scope(row["id"], row["name"], user["id"], row["role_name"], row["acl_version"],
                     user["revision"], row["default_kb"])


def unchanged(scope, jti):
    with transaction() as tx:
        return bool(tx.one("""SELECT 1 FROM tenants t JOIN auth_users u ON t.id=u.tenant_id
          JOIN auth_sessions s ON s.user_id=u.id WHERE t.id=%s AND t.acl_version=%s
          AND u.id=%s AND u.revision=%s AND u.enabled=1 AND s.jti=%s AND s.expires_at>UNIX_TIMESTAMP()""",
                           (scope.tenant, scope.version, scope.uid, scope.revision, jti)))


def base_access(tx, kb):
    scope = current.get()
    if scope and not tx.one("SELECT 1 FROM knowledge_bases WHERE id=%s AND tenant_id=%s", (kb, scope.tenant)):
        raise KeyError("知识库不存在")


def visibility():
    """Return a predicate on documents d, including its tenant and read ACL."""
    scope = current.get()
    if not scope:
        return "TRUE", ()
    clause = "d.knowledge_base_id IN (SELECT id FROM knowledge_bases WHERE tenant_id=%s)"
    if scope.admin:
        return clause, (scope.tenant,)
    clause += """ AND EXISTS (SELECT 1 FROM document_policy p WHERE p.document_id=d.id AND
        (p.owner_id=%s OR p.visibility='company' OR (p.visibility='selected' AND
        EXISTS (SELECT 1 FROM document_grants g WHERE g.document_id=p.document_id AND
            ((g.subject_type='user' AND g.subject_id=%s) OR
             (g.subject_type='department' AND g.subject_id IN (
              SELECT m.department_id FROM department_members m JOIN departments a ON a.id=m.department_id
              WHERE m.user_id=%s AND a.tenant_id=%s)))))))"""
    return clause, (scope.tenant, scope.uid, scope.uid, scope.uid, scope.tenant)


def document_access(tx, did, write=False):
    scope = current.get()
    if not scope:
        return
    clause, params = visibility()
    row = tx.one(f"""SELECT d.id,p.owner_id FROM documents d LEFT JOIN document_policy p ON p.document_id=d.id
                    WHERE d.id=%s AND {clause}""", (did, *params))
    if not row or (write and not scope.admin and row["owner_id"] != scope.uid):
        raise KeyError("文档不存在或不可管理")


def check_target(kb=None, did=None, cid=None, write=False):
    with transaction() as tx:
        if kb is not None:
            base_access(tx, kb)
        if cid is not None:
            row = tx.one(f"SELECT d.id FROM {LIVE} WHERE c.chunk_id=%s", (cid,))
            if not row:
                raise KeyError("分块不存在")
            did = row["id"]
        if did is not None:
            document_access(tx, did, write)


def visible_ids(tx, kb):
    clause, params = visibility()
    return [row["id"] for row in tx.all(f"""SELECT d.id FROM documents d WHERE
        d.knowledge_base_id=%s AND d.status='completed' AND {clause}""", (kb, *params))]


def record(tx, resource, action, data):
    scope = current.get()
    tx.execute("UPDATE tenants SET acl_version=acl_version+1 WHERE id=%s", (scope.tenant,))
    tx.execute("""INSERT INTO permission_logs(tenant_id,actor_id,resource_id,action_name,changes)
                  VALUES (%s,%s,%s,%s,%s)""", (scope.tenant,scope.uid,str(resource),action,dump(data)))


def new_policy(tx, did):
    scope = current.get()
    if scope:
        tx.execute("""INSERT INTO document_policy(document_id,owner_id) VALUES (%s,%s)
            ON DUPLICATE KEY UPDATE document_id=document_policy.document_id""", (did, scope.uid))


def reader_role(dsn):
    # The login is unique to this database; errors cannot downgrade to the owner.
    from hashlib import sha256
    from psycopg.conninfo import conninfo_to_dict
    name = conninfo_to_dict(dsn)["dbname"]
    return "kb_reader_" + sha256(name.encode()).hexdigest()[:16]


def reader(dsn):
    return psycopg.connect(make_conninfo(dsn,user=reader_role(dsn),password=os.environ["KB_READER_PASSWORD"]),
                           row_factory=dict_row)


def register(pg, kb, tenant):
    row = pg.execute("""INSERT INTO kb_index.tenant_bases(knowledge_base_id,tenant_id) VALUES (%s,%s)
      ON CONFLICT(knowledge_base_id) DO UPDATE SET tenant_id=excluded.tenant_id
      WHERE tenant_bases.tenant_id=excluded.tenant_id RETURNING tenant_id""", (kb,tenant)).fetchone()
    if not row:
        raise RuntimeError("知识库归属冲突")


def setup_pg(dsn, bases):
    password = os.environ["KB_READER_PASSWORD"]
    if len(password) < 32:
        raise RuntimeError("需要独立的随机只读账号密码")
    role = reader_role(dsn)
    ident = sql.Identifier(role)
    with psycopg.connect(dsn) as pg:
        if not pg.execute("SELECT 1 FROM pg_roles WHERE rolname=%s",(role,)).fetchone():
            pg.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                ident,sql.Literal(password)))
        pg.execute("""CREATE TABLE IF NOT EXISTS kb_index.tenant_bases(
            knowledge_base_id UUID PRIMARY KEY,tenant_id UUID NOT NULL)""")
        for row in bases:
            register(pg, row["id"], row["tenant_id"])
        pg.execute(sql.SQL("GRANT USAGE ON SCHEMA kb_index TO {}").format(ident))
        for table in ("tenant_bases","search_chunks","index_batches"):
            name = sql.Identifier("kb_index",table)
            pg.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(name))
            pg.execute(sql.SQL("DROP POLICY IF EXISTS tenant_read ON {}").format(name))
            rule = "tenant_id=NULLIF(current_setting('kb.tenant',true),'')::uuid"
            if table != "tenant_bases":
                rule = "knowledge_base_id IN (SELECT knowledge_base_id FROM kb_index.tenant_bases)"
            pg.execute(sql.SQL("CREATE POLICY tenant_read ON {} FOR SELECT TO {} USING ({})").format(
                name,ident,sql.SQL(rule)))
            pg.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(name,ident))


def verify_reader(dsn):
    with reader(dsn) as pg:
        for table in ("tenant_bases","search_chunks","index_batches"):
            if not pg.execute("SELECT row_security_active(%s::regclass) AS ok",
                              ("kb_index."+table,)).fetchone()["ok"]:
                raise RuntimeError("查询账号没有启用行级隔离")


def setup(dsn):
    """Offline, repeatable migration. Use only after JWT and the paired DBs exist."""
    from .search_projection import Projection
    Projection(dsn).verify_pair()
    with mutex("tenant_setup"):
        with transaction() as tx:
            if not tx.one("SELECT 1 FROM auth_users WHERE role_name='admin' AND enabled=TRUE"):
                raise RuntimeError("请先初始化 JWT 管理员")
            tx.execute("REPLACE INTO catalog_settings VALUES ('tenancy','migrating')")
            tx.conn.commit()
            for statement in Path(__file__).with_name("tenant_schema.sql").read_text("utf8").split(";"):
                if statement.strip():
                    tx.execute(statement)
            tx.execute("INSERT IGNORE INTO tenants(id,name) VALUES (%s,'默认企业')", (FIRST,))
            for table in ("knowledge_bases","auth_users"):
                if not tx.one("""SELECT 1 FROM information_schema.columns WHERE table_schema=DATABASE()
                              AND table_name=%s AND column_name='tenant_id'""", (table,)):
                    tx.execute(f"ALTER TABLE {table} ADD tenant_id VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
                tx.execute(f"UPDATE {table} SET tenant_id=%s WHERE tenant_id IS NULL",(FIRST,))
                if not tx.one("""SELECT 1 FROM information_schema.statistics WHERE table_schema=DATABASE()
                              AND table_name=%s AND index_name='tenant_scope'""",(table,)):
                    unique = ", DROP INDEX name, ADD UNIQUE KEY tenant_name(tenant_id,name)" if table=="knowledge_bases" else ""
                    tx.execute(f"""ALTER TABLE {table} MODIFY tenant_id VARCHAR(36) CHARACTER SET utf8mb4
                      COLLATE utf8mb4_0900_ai_ci NOT NULL, ADD INDEX tenant_scope(tenant_id),
                      ADD FOREIGN KEY (tenant_id) REFERENCES tenants(id){unique}""")
            tx.execute("""INSERT IGNORE INTO document_policy(document_id) SELECT id FROM documents""")
            bases = tx.all("SELECT id,tenant_id FROM knowledge_bases ORDER BY created_at,id")
            if bases:
                default = next((r["id"] for r in bases if r["id"] == DEFAULT_KB_ID), bases[0]["id"])
                tx.execute("""UPDATE tenants SET default_kb=%s WHERE id=%s AND default_kb IS NULL
                              AND EXISTS(SELECT 1 FROM knowledge_bases WHERE id=%s AND tenant_id=%s)""",
                           (default,FIRST,default,FIRST))
        setup_pg(dsn,bases)
        verify_reader(dsn)
        with transaction() as tx:
            tx.execute("REPLACE INTO catalog_settings VALUES ('tenancy','on')")


def provision(name, username, hashed):
    tid = str(uuid4())
    with transaction() as tx:
        if not tx.one("SELECT 1 FROM catalog_settings WHERE setting_key='tenancy' AND setting_value='on'"):
            raise RuntimeError("请先完成企业隔离初始化")
        tx.execute("INSERT INTO tenants(id,name) VALUES (%s,%s)", (tid,name))
        tx.execute("""INSERT INTO auth_users(id,username,password_hash,role_name,enabled,tenant_id)
                      VALUES (%s,%s,%s,'admin',TRUE,%s)""", (str(uuid4()),username.lower(),hashed,tid))
    return tid


if __name__ == "__main__":
    import sys
    import re
    from getpass import getpass
    from argon2 import PasswordHasher
    if os.getenv("KNOWLEDGE_DB_MODE") != "dual":
        raise SystemExit("仅支持双库")
    if sys.argv[1:] == ["setup"]:
        setup(os.environ["DATABASE_URL"])
    elif sys.argv[1:] == ["create"] and sys.stdin.isatty():
        name = input("企业名称 ").strip()
        username = input("首位企业管理员账号 ").strip()
        password = getpass("管理员密码（12 至 128 位） ")
        if not (1 <= len(name) <= 100 and re.fullmatch(r"[a-zA-Z0-9_.-]{3,64}",username)
                and 12 <= len(password) <= 128 and password.strip() and password == getpass("确认密码 ")):
            raise SystemExit("输入不符合要求")
        print(provision(name, username, PasswordHasher().hash(password)))
    else:
        raise SystemExit("使用 setup 或 create")
