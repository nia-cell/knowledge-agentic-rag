import os
import secrets
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import jwt
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from api.main import app
from api.access import POLICY, PUBLIC
from knowledge.accounts import Role, store
from test_hnsw_search import temporary_db


class PolicyTests(unittest.TestCase):
    def test_every_route_has_a_policy(self):
        routes = [route.endpoint.__name__ for route in app.routes if isinstance(route, APIRoute)]
        self.assertEqual(set(routes), PUBLIC.union(*POLICY.values()))
        self.assertEqual(len(routes), len(set(routes)))

    def test_key_required(self):
        with patch.dict(os.environ, KNOWLEDGE_AUTH_MODE="jwt", KNOWLEDGE_JWT_SECRET=""):
            with self.assertRaises(RuntimeError):
                store(None)


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN"), "isolated PostgreSQL required")
class AccountTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.db = stack.enter_context(temporary_db())
        self.secret = secrets.token_urlsafe(48)
        self.password = secrets.token_urlsafe(18)
        stack.enter_context(patch.dict(os.environ, KNOWLEDGE_AUTH_MODE="jwt",
                            KNOWLEDGE_JWT_SECRET=self.secret, KNOWLEDGE_DB_MODE="single"))
        self.configure(stack)

    def configure(self, stack):
        auth = store(self.db)
        self.admin = auth.create("admin", self.password, Role.admin, first=True)
        fake = SimpleNamespace(db=self.db, search=lambda *args: dict(vector_results=[], bm25_results=[]),
                               create_knowledge_base=lambda name, desc: self.db.create_knowledge_base(uuid4(), name, desc))
        stack.enter_context(patch("api.main.KnowledgeBase", return_value=fake))
        self.client = stack.enter_context(TestClient(app))

    def login(self, username, password=None):
        result = self.client.post("/auth/login", json={"username":username, "password":password or self.password})
        self.assertEqual(result.status_code, 200, result.text)
        return {"Authorization": "Bearer " + result.json()["access_token"]}

    def test_roles_and_session_revocation(self):
        c = self.client
        self.assertEqual(c.get("/knowledge/bases").status_code, 401)
        self.assertEqual(c.post("/auth/login", json={"username":"admin","password":"badPassword123"}).status_code,401)
        invalid = c.post("/auth/login", json={"username":"admin","password":"short"})
        self.assertEqual(invalid.status_code,422)
        self.assertNotIn("short",invalid.text)
        admin = self.login("admin")
        user = dict(username="member",password=self.password)
        created = c.post("/auth/users", headers=admin, json=user)
        self.assertEqual(created.status_code,201,created.text)
        path = "/auth/users/" + created.json()["id"]
        self.assertNotIn("password",c.get("/auth/users",headers=admin).text)
        self.assertEqual(c.post("/auth/users", headers=admin,json=user).status_code,409)
        emp = self.login("member")
        self.assertEqual(c.get("/auth/users",headers=emp).status_code,403)
        self.assertEqual(c.get("/knowledge/bases",headers=emp).status_code,200)
        self.assertEqual(c.post("/search?query=abc",headers=emp).status_code,200)
        self.assertEqual(c.post("/knowledge/bases",headers=emp,json={"name":"no"}).status_code,403)
        self.assertEqual(c.delete(f"/knowledge/documents/{uuid4()}",headers=emp).status_code,403)
        edit = dict(revision=1,role="manager",enabled=True)
        self.assertEqual(c.put("/auth/users/"+self.admin["id"],headers=admin,json=edit).status_code,409)
        self.assertEqual(c.put(path,headers=admin,json=edit).status_code,200)
        self.assertEqual(c.put(path,headers=admin,json=edit).status_code,409)
        self.assertEqual(c.get("/auth/me",headers=emp).status_code,401)
        manager = self.login("member")
        self.assertEqual(c.post("/knowledge/bases", headers=manager, json={"name":"内部资料"}).status_code,201)
        self.assertEqual(c.delete(f"/knowledge/bases/{uuid4()}",headers=manager).status_code,403)
        self.assertEqual(c.post("/knowledge/reindex-embeddings", headers=manager).status_code,403)
        self.assertEqual(c.get("/auth/me",headers=manager).json()["role"],"manager")
        self.assertEqual(c.put(path, headers=admin,json=dict(edit,revision=2,enabled=False)).status_code,200)
        self.assertEqual(c.get("/auth/me",headers=manager).status_code,401)
        self.assertEqual(c.post("/auth/login",json=user).status_code,401)
        self.assertEqual(c.post("/auth/logout",headers=admin).status_code,200)
        self.assertEqual(c.get("/knowledge/bases",headers=admin).status_code,401)
        with patch.dict(os.environ, KNOWLEDGE_AUTH_MODE="off"):
            with self.assertRaises(RuntimeError):
                store(self.db)

    def test_claims_and_password(self):
        c = self.client
        admin = self.login("admin")
        token = admin["Authorization"].split()[1]
        data = jwt.decode(token, self.secret, algorithms=["HS256"],audience="knowledge")
        for key, payload in [(self.secret,dict(data,exp=1)), (self.secret,dict(data,aud="other")),
                             (secrets.token_urlsafe(32),data)]:
            h = {"Authorization":"Bearer "+jwt.encode(payload,key,algorithm="HS256")}
            self.assertEqual(c.get("/auth/me",headers=h).status_code,401)
        new = secrets.token_urlsafe(18)
        self.assertEqual(c.put("/auth/password",headers=admin,
                      json=dict(old_password=self.password,new_password=new)).status_code,200)
        self.assertEqual(c.get("/auth/me",headers=admin).status_code,401)
        self.login("admin",new)

    def test_reset_and_login_limits(self):
        c = self.client
        admin = self.login("admin")
        uid = c.post("/auth/users", headers=admin,
                     json=dict(username="reader",password=self.password)).json()["id"]
        reader = self.login("reader")
        new = secrets.token_urlsafe(18)
        updated = c.put("/auth/users/"+uid, headers=admin,
                        json=dict(role="employee", enabled=True, revision=1, password=new))
        self.assertEqual(updated.status_code,200)
        self.assertEqual(c.get("/auth/me",headers=reader).status_code,401)
        self.login("reader",new)
        for _ in range(11):
            response = c.post("/auth/login", json=dict(username="reader",password=self.password))
            if response.status_code == 429:
                break
            self.assertEqual(response.status_code,401)
        self.assertEqual(response.status_code,429)


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_MYSQL") == "1", "isolated MySQL required")
class MySQLAccountTests(AccountTests):
    def setUp(self):
        from knowledge.mysql_database import Catalog, mysql
        stack = ExitStack()
        self.addCleanup(stack.close)
        conn = stack.enter_context(mysql())
        conn.autocommit(True)
        name = "auth_test_" + uuid4().hex
        conn.cursor().execute(f"CREATE DATABASE {name}")
        stack.callback(conn.cursor().execute,f"DROP DATABASE {name}")
        self.secret = secrets.token_urlsafe(48)
        self.password = secrets.token_urlsafe(18)
        stack.enter_context(patch.dict(os.environ, MYSQL_DATABASE=name, KNOWLEDGE_AUTH_MODE="jwt",
                            KNOWLEDGE_JWT_SECRET=self.secret, KNOWLEDGE_DB_MODE="dual"))
        self.db = Catalog()
        self.db.init_mysql()
        self.configure(stack)
