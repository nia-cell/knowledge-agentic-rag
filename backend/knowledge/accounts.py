"""Role-based access for a single deployment. Uses its existing business store."""
import os
import secrets
import time
from getpass import getpass
from threading import Lock
from enum import Enum
from uuid import uuid4

import jwt
import pymysql
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from psycopg.errors import UniqueViolation

from .database import Database, DocumentConflict
from .tenancy import current


class Role(str, Enum):
    employee = "employee"
    manager = "manager"
    admin = "admin"


RIGHTS = {
    Role.employee: ("read",),
    Role.manager: ("read", "write"),
    Role.admin: ("read", "write", "delete_base", "maintain", "accounts"),
}
ISSUER = "knowledge-api"
AUDIENCE = "knowledge"
TTL = 3600
PUBLIC = "id,username,role_name,enabled,revision"
USERS = """CREATE TABLE IF NOT EXISTS auth_users (
 id VARCHAR(36) PRIMARY KEY, username VARCHAR(64) NOT NULL UNIQUE,
 password_hash VARCHAR(255) NOT NULL, role_name VARCHAR(24) NOT NULL,
 enabled BOOLEAN NOT NULL, revision BIGINT NOT NULL DEFAULT 1
)"""
SESSIONS = """CREATE TABLE IF NOT EXISTS auth_sessions (
 jti VARCHAR(36) PRIMARY KEY, user_id VARCHAR(36) NOT NULL REFERENCES auth_users(id),
 expires_at BIGINT NOT NULL
)"""


def public(row):
    role = Role(row["role_name"])
    return dict(id=row["id"], username=row["username"], role=role.value,
                enabled=bool(row["enabled"]), permissions=RIGHTS[role], revision=row["revision"])


class InvalidLogin(Exception):
    pass


class TooManyAttempts(Exception):
    pass


class Accounts:
    def __init__(self, db, key):
        if len(key.encode()) < 32 or not key.strip():
            raise RuntimeError("JWT 模式需要独立、随机生成的至少 32 字节签名密钥")
        self.db, self.key = db, key
        self.hasher = PasswordHasher()
        self.dummy = self.hasher.hash(secrets.token_urlsafe())
        self.lock = Lock()
        self.attempts = {}

    def initialize(self):
        with self.db.business() as tx:
            tx.execute(USERS)
            tx.execute(SESSIONS)

    def users(self):
        with self.db.business() as tx:
            scope = current.get()
            where = " WHERE tenant_id=%s" if scope else ""
            return [public(row) for row in tx.execute(
                f"SELECT {PUBLIC} FROM auth_users{where} ORDER BY username", (scope.tenant,) if scope else ()).fetchall()]

    def create(self, username, password, role, *, first=False):
        uid = str(uuid4())
        hashed = self.hasher.hash(password)
        try:
            with self.db.business() as tx:
                if first and tx.execute("SELECT 1 FROM auth_users LIMIT 1").fetchone():
                    raise DocumentConflict("管理员已初始化，不能重复创建")
                args = (uid, username.lower(), hashed, role.value, True)
                scope = current.get()
                if scope:
                    tx.execute("""INSERT INTO auth_users(id,username,password_hash,role_name,enabled,tenant_id)
                                VALUES (%s,%s,%s,%s,%s,%s)""", (*args,scope.tenant))
                else:
                    tx.execute("""INSERT INTO auth_users(id,username,password_hash,role_name,enabled)
                                VALUES (%s,%s,%s,%s,%s)""", args)
                return public(tx.execute(f"SELECT {PUBLIC} FROM auth_users WHERE id=%s", (uid,)).fetchone())
        except (UniqueViolation, pymysql.err.IntegrityError) as exc:
            raise DocumentConflict("用户名已存在") from exc

    def update(self, actor, uid, revision, role, enabled, password=None):
        if actor == uid:
            raise DocumentConflict("不能修改自己的角色或状态，请使用个人改密功能")
        hashed = self.hasher.hash(password) if password is not None else None
        with self.db.business() as tx:
            # Serialize administrative changes, including concurrent administrator demotions.
            scope = current.get()
            guard = " AND tenant_id=%s" if scope else ""
            params = (scope.tenant,) if scope else ()
            admins = tx.execute(f"""SELECT id FROM auth_users WHERE role_name='admin'
                                   AND enabled=TRUE {guard} ORDER BY id FOR UPDATE""", params).fetchall()
            if actor not in {r["id"] for r in admins}:
                raise InvalidLogin()
            cur = tx.execute(f"""UPDATE auth_users SET role_name=%s,enabled=%s,
                password_hash=COALESCE(%s,password_hash),revision=revision+1
                WHERE id=%s AND revision=%s {guard}""", (role.value, enabled, hashed, uid, revision, *params))
            if not cur.rowcount:
                raise DocumentConflict("账号已变更或不存在，请刷新后重试")
            tx.execute("DELETE FROM auth_sessions WHERE user_id=%s", (uid,))
            return public(tx.execute(f"SELECT {PUBLIC} FROM auth_users WHERE id=%s", (uid,)).fetchone())

    def throttle(self, address):
        now = time.monotonic()
        with self.lock:
            self.attempts = {k:v for k,v in self.attempts.items() if v[0] > now}
            deadline, count = self.attempts.get(address, (now + 60, 0))
            if count >= 10:
                raise TooManyAttempts()
            self.attempts[address] = (deadline, count + 1)

    def verify(self, row, password):
        try:
            self.hasher.verify(row["password_hash"] if row else self.dummy, password)
        except VerifyMismatchError:
            raise InvalidLogin() from None
        if not row or not row["enabled"]:
            raise InvalidLogin()

    def login(self, username, password, address):
        self.throttle(address)
        with self.db.business() as tx:
            row = tx.execute("SELECT * FROM auth_users WHERE username=%s", (username.lower(),)).fetchone()
        self.verify(row, password)
        now, jti = int(time.time()), str(uuid4())
        with self.db.business() as tx:
            current = tx.execute("SELECT revision FROM auth_users WHERE id=%s FOR UPDATE", (row["id"],)).fetchone()
            if not current or current["revision"] != row["revision"]:
                raise InvalidLogin()
            tx.execute("DELETE FROM auth_sessions WHERE expires_at<=%s", (now,))
            tx.execute("INSERT INTO auth_sessions(jti,user_id,expires_at) VALUES (%s,%s,%s)",
                       (jti, row["id"], now + TTL))
        token = jwt.encode(dict(sub=row["id"], jti=jti, iat=now, exp=now + TTL, iss=ISSUER,
                                aud=AUDIENCE, rev=row["revision"]), self.key, algorithm="HS256")
        return dict(access_token=token, token_type="bearer", expires_in=TTL, user=public(row))

    def identify(self, token):
        try:
            data = jwt.decode(token, self.key, algorithms=["HS256"], issuer=ISSUER, audience=AUDIENCE,
                              options={"require": ["exp","iat","sub","jti","rev","iss","aud"]})
        except jwt.InvalidTokenError:
            raise InvalidLogin() from None
        with self.db.business() as tx:
            row = tx.execute("""SELECT u.id,u.username,u.role_name,u.enabled,u.revision FROM auth_users u
                JOIN auth_sessions s ON s.user_id=u.id WHERE s.jti=%s AND u.id=%s AND u.revision=%s
                AND u.enabled=TRUE AND s.expires_at>%s""",
                (data["jti"], data["sub"], data["rev"], int(time.time()))).fetchone()
        if not row:
            raise InvalidLogin()
        return public(row), data["jti"]

    def logout(self, jti):
        with self.db.business() as tx:
            tx.execute("DELETE FROM auth_sessions WHERE jti=%s", (jti,))

    def change_password(self, user, old, new, address):
        self.throttle(address)
        with self.db.business() as tx:
            row = tx.execute("SELECT * FROM auth_users WHERE id=%s", (user["id"],)).fetchone()
        self.verify(row, old)
        hashed = self.hasher.hash(new)
        with self.db.business() as tx:
            if not tx.execute("""UPDATE auth_users SET password_hash=%s,revision=revision+1
                        WHERE id=%s AND revision=%s""", (hashed, user["id"], user["revision"])).rowcount:
                raise InvalidLogin()
            tx.execute("DELETE FROM auth_sessions WHERE user_id=%s", (user["id"],))


def store(db):
    mode = os.getenv("KNOWLEDGE_AUTH_MODE", "off")
    if mode == "off":
        with db.business() as tx:
            if os.getenv("KNOWLEDGE_DB_MODE") == "dual":
                exists = tx.execute("""SELECT 1 FROM information_schema.tables WHERE
                    table_schema=DATABASE() AND table_name='auth_users'""").fetchone()
            else:
                exists = tx.execute("SELECT to_regclass('public.auth_users') AS t").fetchone()["t"]
            if exists and tx.execute("SELECT 1 FROM auth_users LIMIT 1").fetchone():
                raise RuntimeError("此业务库已经启用账号，禁止匿名启动")
        return None
    if mode != "jwt":
        raise RuntimeError("无效的 KNOWLEDGE_AUTH_MODE")
    accounts = Accounts(db, os.environ.get("KNOWLEDGE_JWT_SECRET", ""))
    accounts.initialize()
    return accounts


if __name__ == "__main__":
    import sys
    if not sys.stdin.isatty() or os.getenv("KNOWLEDGE_AUTH_MODE") != "jwt":
        raise SystemExit("请在交互式终端中启用 jwt 模式后初始化")
    if os.getenv("KNOWLEDGE_DB_MODE") == "dual":
        from .mysql_database import Catalog
        database = Catalog()
    elif os.getenv("KNOWLEDGE_DB_MODE", "single") == "single":
        database = Database(os.environ["DATABASE_URL"])
    else:
        raise SystemExit("无效的数据库模式")
    auth = store(database)
    if auth.users():
        raise SystemExit("已存在账号，不能重复初始化")
    password = getpass("设置首位管理员 admin 的密码（12 至 128 个字符） ")
    if not 12 <= len(password) <= 128 or not password.strip() or password != getpass("再次输入密码 "):
        raise SystemExit("密码不符合要求或两次输入不一致")
    auth.create("admin", password, Role.admin, first=True)
    print("管理员已创建，请启动服务并登录。")
