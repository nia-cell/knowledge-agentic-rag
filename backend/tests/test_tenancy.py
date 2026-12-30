"""Tenant migration, row security and permission-aware dual retrieval in disposable stores."""
import os
import secrets
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from api.main import app
from knowledge.accounts import Role, store
from knowledge.bm25 import BM25Index
from knowledge.knowledge_base import KnowledgeBase
from knowledge.mysql_database import mysql
from knowledge.tenancy import reader, provision, setup, reader_role
from test_document_updates import FakeEmbedding
from test_hnsw_search import temporary_db


class MaskTest(unittest.TestCase):
    def test_sparse_dense_and_slot_reuse(self):
        def build(n, start):
            return BM25Index.build([dict(chunk_id=i,document_id=i,heading_path=[],chunk_index=i,content="common rare" if i==start else "common")
                                    for i in range(start,start+n)],str.split)
        index = build(310,0)
        mask = index.visibility_mask([0,8], ("company","user",1))
        self.assertEqual({r["chunk_id"] for r in index.search(["common"],5,mask)}, {0,8})
        self.assertEqual(index.search(["rare"],5,index.visibility_mask([8],("company","user",2))),[])
        index.publish([0,400],build(1,400),2)
        self.assertEqual(index.search(["rare"],5,index.visibility_mask([0,8],("company","user",1))),[])


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN") and os.getenv("KNOWLEDGE_TEST_MYSQL")=="1",
                     "requires isolated MySQL and PostgreSQL")
class TenantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from knowledge.dual_admin import migrate
        s = ExitStack()
        cls.addClassCleanup(s.close)
        admin = s.enter_context(mysql())
        admin.autocommit(True)
        name = "tenant_test_"+uuid4().hex
        admin.cursor().execute(f"CREATE DATABASE {name}")
        s.callback(admin.cursor().execute,f"DROP DATABASE {name}")
        def cleanup_role():
            with psycopg.connect(os.environ["KNOWLEDGE_TEST_ADMIN_DSN"],autocommit=True) as pg:
                pg.execute(psycopg.sql.SQL("DROP ROLE IF EXISTS {}").format(psycopg.sql.Identifier(reader_role(cls.dsn))))
        s.callback(cleanup_role)
        cls.dsn = s.enter_context(temporary_db()).dsn
        folder = s.enter_context(tempfile.TemporaryDirectory())
        s.enter_context(patch.dict(os.environ,MYSQL_DATABASE=name,DATABASE_URL=cls.dsn,
                         KNOWLEDGE_AUTH_MODE="jwt",KNOWLEDGE_JWT_SECRET=secrets.token_urlsafe(48),
                         KNOWLEDGE_DB_MODE="single",CONTEXTUAL_ENABLED="false",UPLOAD_DIRECTORY=folder,
                         KB_READER_PASSWORD=secrets.token_urlsafe(48)))
        s.enter_context(patch.object(FakeEmbedding,"model","text-embedding-v4"))
        s.enter_context(patch("knowledge.knowledge_base.DashScopeEmbeddingFunction",FakeEmbedding))
        kb = KnowledgeBase(cls.dsn,folder)
        os.environ["KNOWLEDGE_DB_MODE"]="dual"
        service = KnowledgeBase(cls.dsn,folder,maintenance="migrate")
        migrate(service)
        auth = store(service.db)
        cls.password = secrets.token_urlsafe(20)
        auth.create("admin",cls.password,Role.admin)
        cls.employee = auth.create("staff",cls.password,Role.employee)["id"]
        setup(cls.dsn)
        setup(cls.dsn)
        provision("企业B","second",auth.hasher.hash(cls.password))
        os.environ["KNOWLEDGE_TENANCY"]="on"
        cls.c = s.enter_context(TestClient(app))
        for user in ("admin","staff","second"):
            reply = cls.c.post("/auth/login",json=dict(username=user,password=cls.password))
            assert reply.status_code==200,reply.text
            setattr(cls,user,{"Authorization":"Bearer "+reply.json()["access_token"]})

    def call(self, method, path, who=None, code=200, **kw):
        r=self.c.request(method,path,headers=who or self.admin,**kw)
        self.assertEqual(r.status_code,code,r.text[:300])
        return r.json()

    def test_filtered_ann_fallback_and_concurrent_revoke(self):
        from knowledge import vector_search
        from knowledge.mysql_database import transaction
        from knowledge.search_strategy import SearchConfig
        k = app.state.knowledge_base
        kb = self.call("POST","/knowledge/bases",code=201,json={"name":"候选过滤"})["id"]
        ids = self.call("POST","/knowledge/add",params={"knowledge_base_id":kb},
                        json={"documents":[{"title":str(i),"content":"STOCK001 "+str(i)} for i in range(3)]})["document_ids"]
        with patch.object(k,"_embedding_function",side_effect=AssertionError):
            for did in ids[1:]:
                self.call("PUT","/access/documents/"+did,json={"visibility":"company","revision":1})
        path = "/search?query=STOCK001&top_k=1&knowledge_base_id="+kb
        with patch.object(k.db.vectors,"config",SearchConfig(threshold=0)):
            with self.assertLogs("knowledge.vector_search") as log:
                hits = self.call("POST",path,self.staff)
            self.assertIn("requested_path=hnsw",log.output[0])
            self.assertIn(hits["vector_results"][0]["document_id"],ids[1:])
            with patch.object(vector_search,"ANN",vector_search.ANN.replace("LIMIT %(k)s","LIMIT 0")):
                with self.assertLogs("knowledge.vector_search") as log:
                    hits = self.call("POST",path,self.staff)
                self.assertIn("fallback=True",log.output[0])
                for key in ("vector_results","bm25_results"):
                    self.assertIn(hits[key][0]["document_id"],ids[1:])
        original = k._embedding_function
        def revoke(texts):
            with transaction() as tx:
                tx.execute("UPDATE document_policy SET visibility='private' WHERE visibility='company'")
                tx.execute("UPDATE tenants SET acl_version=acl_version+1")
            return original(texts)
        with patch.object(k,"_embedding_function",side_effect=revoke):
            self.call("POST",path,self.staff,409)
        self.assertEqual(self.call("POST",path,self.staff)["vector_results"],[])

    def test_isolation_and_permissions(self):
        get = lambda path,who=None:self.call("GET",path,who)
        kbpath="/knowledge/bases"
        def create(header):
            return self.call("POST",kbpath,header,201,json={"name":"共享名称"})["id"]
        a,b = create(self.admin),create(self.second)
        self.assertEqual([r["id"] for r in get(kbpath,self.second)],[b])
        self.assertEqual(get("/knowledge/stats",self.second)["knowledge_base_id"],b)
        self.call("POST","/search?query=ABC&knowledge_base_id="+a,self.second,404)
        self.call("DELETE",kbpath+"/"+a,self.second,404)
        self.assertEqual(len(get("/auth/users",self.second)),1)
        self.call("POST","/auth/users",self.second,201,json=dict(username="b_staff",password=self.password))
        self.assertNotIn("b_staff",[u["username"] for u in get("/auth/users")])
        self.call("PUT","/auth/users/"+self.employee,self.second,409,
                  json=dict(role="admin",revision=1,enabled=True))
        params={"knowledge_base_id":a}
        docs=[{"title":name,"content":"ABC123 "+name} for name in ("奖金","福利")]
        ids=self.call("POST","/knowledge/add",params=params,json={"documents":docs})["document_ids"]
        private,shared=ids
        dpath="/knowledge/documents/"+private
        permissions="/access/documents/"+private
        rows=get(dpath+"/chunks")
        self.assertTrue(rows)
        for who in (self.staff,self.second):
            self.call("GET",dpath,who,404)
            self.call("GET",dpath+"/chunks",who,404)
            self.call("GET",dpath+"/chunking-preview",who,404)
            for r in rows:
                self.call("GET","/knowledge/chunks/"+r["chunk_id"],who,404)
        def search():
            hits=self.call("POST","/search?query=ABC123&knowledge_base_id="+a,self.staff)
            return {k:hits[k] for k in ("vector_results","bm25_results")}
        with patch.object(app.state.knowledge_base,"_embedding_function",side_effect=AssertionError):
            self.assertEqual(search(),dict(bm25_results=[],vector_results=[]))
        def allow(doc,visibility,**extra):
            path="/access/documents/"+doc
            revision=get(path)["revision"]
            self.call("PUT",path,json=dict(visibility=visibility,revision=revision,**extra))
        allow(shared,"company")
        for hits in search().values():
            self.assertEqual({r["document_id"] for r in hits},{shared})
        allow(private,"selected",users=[self.employee])
        self.assertEqual(len(get(kbpath+"/"+a+"/documents",self.staff)),2)
        self.assertEqual(len(search()["vector_results"]),2)
        dep=self.call("POST","/access/departments",code=201,json={"name":"人事"})["id"]
        allow(private,"selected",departments=[dep])
        for members,want in [([self.employee],2),([],1)]:
            self.call("PUT",f"/access/departments/{dep}/members",
                      json=dict(users=members,version=get("/access/directory")["version"]))
            for hits in search().values():
                self.assertEqual(len(hits),want)
        self.assertEqual(self.call("GET","/knowledge/stats",self.staff,params=params)["child_chunks"],1)
        self.call("GET",dpath,self.staff,404)
        self.call("PUT",permissions,code=422,json=dict(visibility="selected",revision=3,
                  users=[get("/auth/me",self.second)["id"]]))
        self.assertTrue(get("/access/logs"))
        monitor = "/access/bases/" + a
        self.assertTrue(get(monitor + "/indexes")["synced"])
        self.call("GET", monitor + "/indexes", self.staff, 403)
        self.call("GET", monitor + "/indexes", self.second, 404)
        self.assertEqual(set(get(monitor+"/visibility",self.staff)), {shared})
        self.call("GET","/access/activity",self.staff,403)
        self.assertNotIn("set_access", [r["action_name"] for r in get("/access/activity",self.second)])
        self.assertEqual(get("/auth/status"), {"enabled": True})
        self.assertNotIn("tenant_id", get("/auth/me"))
        upload = {"file": ("sample.txt", b"Tenant A document for verification.", "text/plain")}
        self.call("POST", "/knowledge/upload", self.second, 404, params=params, files=upload)
        doc = self.call("POST", "/knowledge/upload", params=params, files=upload)["document_ids"][0]
        path = "/knowledge/documents/" + doc
        root = app.state.knowledge_base.upload_dir / get("/auth/organization")["tenant_id"]
        self.assertTrue(any(p.is_file() for p in root.rglob("*")))
        self.call("GET", path, self.staff, 404)
        self.call("PUT", path + "/content", self.second, 404, json=dict(title="Edit", content="Other"))
        self.call("DELETE", path, self.second, 404)
        self.call("DELETE", path)
        self.call("GET", path, self.admin, 404)
        names = {r["action_name"] for r in get("/access/activity")}
        self.assertTrue({"op:delete_document", "op:upload_knowledge", "set_access"} <= names)
        self.assertEqual(get(monitor+"/indexes")["business"],2)
        with reader(self.dsn) as pg:
            self.assertFalse(pg.execute("SELECT id FROM kb_index.search_chunks").fetchall())
            pg.execute("SELECT set_config('kb.tenant',%s,true)",(get("/auth/organization",self.second)["tenant_id"],))
            self.assertFalse(pg.execute("SELECT id FROM kb_index.search_chunks WHERE knowledge_base_id=%s",(a,)).fetchall())

