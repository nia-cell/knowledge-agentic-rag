"""Run only on isolated admin instances. Creates uniquely named temporary databases."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from test_document_updates import FakeEmbedding
from test_hnsw_search import temporary_db
from api.main import app
from knowledge.knowledge_base import KnowledgeBase


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN") and os.getenv("KNOWLEDGE_TEST_MYSQL") == "1",
                     "requires both isolated database servers")
class DualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from knowledge.mysql_database import mysql
        from knowledge.dual_admin import migrate
        scope = ExitStack()
        cls.addClassCleanup(scope.close)
        db = scope.enter_context(temporary_db())
        admin = scope.enter_context(mysql())
        admin.autocommit(True)
        name = "dual_test_" + uuid4().hex
        admin.cursor().execute(f"CREATE DATABASE {name}")
        scope.callback(admin.cursor().execute, f"DROP DATABASE {name}")
        folder = scope.enter_context(tempfile.TemporaryDirectory())
        scope.enter_context(patch.dict(os.environ, MYSQL_DATABASE=name, DATABASE_URL=db.dsn,
                            UPLOAD_DIRECTORY=folder, CONTEXTUAL_ENABLED="false",
                            KNOWLEDGE_DB_MODE="single", INDEX_RETRY_SECONDS="0"))
        scope.enter_context(patch.object(FakeEmbedding, "model", "text-embedding-v4"))
        scope.enter_context(patch("knowledge.knowledge_base.DashScopeEmbeddingFunction", FakeEmbedding))
        source = KnowledgeBase(db.dsn, folder)
        cls.source = source
        cls.legacy = source.create_knowledge_base("迁移样本", "")["id"]
        source.add_documents([dict(title="术语", content="ABC123 产品")], cls.legacy)
        os.environ["KNOWLEDGE_DB_MODE"] = "dual"
        tool = KnowledgeBase(db.dsn, folder, maintenance="migrate")
        migrate(tool)
        cls.client = scope.enter_context(TestClient(app))
        cls.k = app.state.knowledge_base
        cls.db = cls.k.db

    def setUp(self):
        self.kb = self.k.create_knowledge_base(uuid4().hex, "")["id"]
        self.params = dict(knowledge_base_id=str(self.kb))

    def add(self, text="保修 OLD123"):
        report = {}
        self.k.add_documents([dict(title="policy", content=text)], self.kb, report)
        return report["document_ids"][0]

    def test_edit_base_without_reindex(self):
        self.add()
        before = self.k.search("OLD123", kb_id=self.kb)
        base = next(b for b in self.db.list_knowledge_bases() if b["id"] == self.kb)
        path = f"/knowledge/bases/{self.kb}"
        stamp = {"expected_updated_at": base["updated_at"].isoformat()}
        self.assertEqual(self.client.put(path, params=stamp, json={"name": "迁移样本"}).status_code, 409)
        reply = self.client.put(path, params=stamp, json={"name": "设备", "description": "库存"})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["description"], "库存")
        self.assertEqual(self.client.put(path, params=stamp, json={"name": "旧数据"}).status_code, 409)
        self.assertEqual(self.k.search("OLD123", kb_id=self.kb), before)
        self.assertEqual(self.client.put(f"/knowledge/bases/{uuid4()}", params=stamp,
                                         json={"name": "不存在"}).status_code, 404)

    def test_migration_and_contract(self):
        self.assertTrue(self.db.vectors.ready)
        did = self.db.list_documents(self.legacy)[0]["id"]
        self.assertEqual(self.db.get_document(did), self.source.db.get_document(did))
        self.assertEqual(self.db.list_chunks(did), self.source.db.list_chunks(did))
        self.assertEqual(self.k.search("ABC123", kb_id=self.legacy), self.source.search("ABC123", kb_id=self.legacy))
        self.assertEqual(self.k.search("ABC123", kb_id=self.kb)["bm25_results"], [])
        self.assertEqual(self.client.post("/knowledge/bases", json={"name":"迁移样本"}).status_code, 409)

    def test_upload_lookup_update_delete(self):
        raw = '[{"title":"A","content":"OLD123"},{"title":"B","content":"XYZ987"}]'.encode()
        def upload():
            return self.client.post("/knowledge/upload", params=self.params, files={"file":("data.json",raw)})
        reply = upload()
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(upload().json()["added_chunks"], 0)
        did = reply.json()["document_ids"][0]
        path = "/knowledge/documents/" + did
        children = self.client.get(path+"/chunks?chunk_type=child").json()
        parent = self.client.get("/knowledge/chunks/" + children[0]["parent_id"]).json()
        self.assertEqual(parent["document_id"], did)
        self.assertEqual(self.client.post(path+"/reindex?contextual=false").status_code,200)
        update = dict(title="A",content="NEW456 修订")
        self.assertEqual(self.client.put(path+"/content?expected_version=1",json=update).status_code,200)
        self.assertEqual(self.client.put(path+"/content?expected_version=1",json=update).status_code,409)
        result = self.client.post("/search",params=dict(self.params,query="NEW456")).json()
        self.assertEqual(set(result), {"knowledge_base_id","query","vector_results","bm25_results"})
        for route in ("vector_results","bm25_results"):
            self.assertIn(did, {hit["document_id"] for hit in result[route]})
        self.assertEqual(self.client.delete(path+"?expected_version=2").status_code,200)
        self.assertEqual(self.client.get(path).status_code,404)
        self.assertEqual(self.k.search("NEW456", kb_id=self.kb)["bm25_results"], [])
        self.assertEqual(self.db.count(self.kb), 1)
        self.assertEqual(self.k.delete_knowledge_base(self.kb)["deleted_documents"],1)
        with self.assertRaises(KeyError):
            self.k.search("XYZ987",kb_id=self.kb)

    def test_failure_before_publish_and_retry(self):
        did = self.add()
        text = dict(title="policy",content="NEW456")
        with patch.object(self.db,"_publish",side_effect=RuntimeError("abort")):
            with self.assertRaises(RuntimeError):
                self.k.update_document(did,text=text)
        self.assertEqual(self.db.get_document(did)["version"],1)
        self.assertTrue(self.k.search("OLD123",kb_id=self.kb)["bm25_results"])
        orig = self.db.project
        calls = []
        def flaky(*args):
            calls.append(1)
            if len(calls)==1:
                raise psycopg.OperationalError("retry")
            return orig(*args)
        with patch.object(self.db,"project",side_effect=flaky):
            self.k.update_document(did,text=text)
        self.assertEqual(len(calls),2)
        self.assertTrue(self.k.search("NEW456",kb_id=self.kb)["bm25_results"])

    def test_version_fence_and_reuse(self):
        did = self.add()
        old = self.k._embedding_function
        with patch.object(self.k,"_embedding_function",side_effect=AssertionError("unnecessary embedding")):
            self.k.reindex_document(did,False)
        self.assertEqual(self.db.get_document(did)["version"],1)
        with self.db.connect() as pg:
            original = pg.execute("SELECT valid_from FROM kb_index.search_chunks WHERE document_id=%s",(did,)).fetchone()
            self.assertEqual(original["valid_from"], 1)
        with self.db.snapshot(self.kb) as (pg,state):
            self.k.update_document(did,text=dict(title="policy",content="NEW456"))
            rows = self.db.rows(pg,self.kb,state["version"])
            self.assertIn("OLD123", rows[0]["content"])
        self.assertIn("NEW456", self.k.search("NEW456",kb_id=self.kb)["vector_results"][0]["content"])
        with patch.dict(os.environ, EMBEDDING_REVISION="changed"), patch.object(self.k,"_embedding_function",wraps=old) as spy:
            self.k.reindex_document(did,False)
            self.assertTrue(spy.called)

    def test_detect_and_repair(self):
        from knowledge.dual_admin import inspect_library
        self.add()
        with self.db.connect() as pg:
            pg.execute("UPDATE kb_index.search_chunks SET counts='{}' WHERE knowledge_base_id=%s",(self.kb,))
        self.assertEqual(inspect_library(self.k,self.kb),1)
        self.assertEqual(inspect_library(self.k,self.kb,repair=True),1)
        self.assertEqual(inspect_library(self.k,self.kb),0)
        with self.db.connect() as pg:
            pg.execute("DELETE FROM kb_index.search_chunks WHERE knowledge_base_id=%s",(self.kb,))
        self.assertEqual(inspect_library(self.k,self.kb,repair=True),1)
        self.assertTrue(self.k.search("OLD123",kb_id=self.kb)["bm25_results"])


    def test_ambiguous_publish_and_interrupted_preparation(self):
        from knowledge.mysql_database import transaction
        did = self.add()
        original = self.db._publish
        def lost_ack(*args):
            original(*args)
            raise ConnectionError("lost acknowledgement")
        with patch.object(self.db, "_publish", side_effect=lost_ack):
            self.k.update_document(did,text=dict(title="policy", content="NEW456"))
        self.assertEqual(self.db.get_document(did)["version"],2)
        with patch.object(self.db, "_publish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.k.update_document(did,text=dict(title="policy", content="NEVER789"))
        self.assertTrue(self.k.search("NEW456",kb_id=self.kb)["bm25_results"])
        self.db.initialize()
        self.db.initialize()
        self.assertFalse(self.k.search("NEVER789",kb_id=self.kb)["bm25_results"])
        with transaction() as tx:
            last = tx.one("SELECT * FROM index_outbox WHERE knowledge_base_id=%s ORDER BY seq DESC LIMIT 1",(self.kb,))
            self.assertEqual(last["state"],"failed")
        self.k.update_document(did,text=dict(title="policy", content="FINAL666"))
        self.assertEqual(self.db.get_document(did)["version"],3)
        self.assertTrue(self.k.search("FINAL666",kb_id=self.kb)["bm25_results"])

    def test_hnsw_generation_and_partial_reuse(self):
        from knowledge.search_strategy import SearchConfig
        before = "# 产品手册\n## 保修\nOLD123 退货。\n## 物流\nXYZ987 配送。"
        did = self.add(before)
        self.assertEqual(self.db.count(self.kb),2)
        with patch.object(self.k, "_embedding_function", wraps=self.k._embedding_function) as spy:
            self.k.update_document(did,text=dict(title="policy",content=before.replace("OLD123","NEW456")))
            self.assertEqual(sum(len(call.args[0]) for call in spy.call_args_list),1)
        with patch.object(self.db.vectors,"config", SearchConfig(threshold=0)):
            with self.assertLogs("knowledge.vector_search") as trace:
                results = self.k.search("NEW456",1,self.kb)
            self.assertIn("requested_path=hnsw",trace.output[0])
            for route in ("vector_results","bm25_results"):
                self.assertEqual(results[route][0]["knowledge_base_id"],self.kb)
                self.assertNotIn("OLD123",results[route][0]["content"])

    def test_file_and_deleted_library(self):
        did = self.add()
        path = f"/knowledge/documents/{did}"
        self.assertEqual(self.client.put(path+"/file?expected_version=1",
                        files={"file":("new.txt",b"NEXT435")}).status_code,200)
        self.assertEqual(self.client.get(path).json()["version"],2)
        self.assertEqual(self.client.delete(f"/knowledge/bases/{self.kb}").status_code,200)
        self.assertEqual(self.client.get(path).status_code,404)
        self.assertEqual(self.client.post("/search",params=dict(self.params,query="NEXT435")).status_code,404)
        with self.db.connect() as pg:
            self.assertIsNone(pg.execute("SELECT 1 FROM kb_index.search_chunks WHERE knowledge_base_id=%s",
                                         (self.kb,)).fetchone())
