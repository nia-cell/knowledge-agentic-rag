"""独立数据库验证更新，模拟模型输出避免调用收费 API。"""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from fastapi.testclient import TestClient
from api.main import app
from knowledge.embedding import EmbeddingError


class FakeEmbedding:
    model = "test-embedding"
    dimension = 1024
    batch_size = 10
    api_key = "test"

    def __call__(self, input):
        return [[float(hashlib.sha256(t.encode()).digest()[0]) / 255] + [0.] * 1023 for t in input]


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN"), "需要独立测试数据库")
class DocumentUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = os.environ["KNOWLEDGE_TEST_ADMIN_DSN"]
        cls.name = "update_test_" + uuid4().hex
        with psycopg.connect(cls.admin, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(cls.name)))
        config = conninfo_to_dict(cls.admin)
        config["dbname"] = cls.name
        cls.directory = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ, DATABASE_URL=make_conninfo(**config),
                             UPLOAD_DIRECTORY=cls.directory.name, CONTEXTUAL_ENABLED="false")
        cls.env.start()
        cls.embedding = patch("knowledge.knowledge_base.DashScopeEmbeddingFunction", FakeEmbedding)
        cls.embedding.start()
        cls.client = TestClient(app)
        cls.client.__enter__()
        cls.service = app.state.knowledge_base

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.embedding.stop()
        cls.env.stop()
        cls.directory.cleanup()
        with psycopg.connect(cls.admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(cls.name)))

    def setUp(self):
        self.kb = self.client.post("/knowledge/bases", json={"name": uuid4().hex}).json()["id"]

    def add(self, text="旧版暗号ABC123", title="更新测试"):
        response = self.client.post("/knowledge/add", params={"knowledge_base_id": self.kb},
                                   json={"documents": [{"title": title, "content": text}]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["document_ids"][0]

    def get(self, did):
        return self.client.get(f"/knowledge/documents/{did}").json()

    def chunks(self, did):
        return self.client.get(f"/knowledge/documents/{did}/chunks?chunk_type=child").json()

    def put(self, did, text="新版暗号XYZ789", version=1, title="更新测试"):
        return self.client.put(f"/knowledge/documents/{did}/content", params={"expected_version": version},
                               json={"title": title, "content": text})

    def test_snapshots_restore_repair_and_cascade(self):
        from uuid import UUID
        kb = UUID(self.kb)
        did = self.add()
        service = self.service
        with patch.object(service, "_tokenize", side_effect=AssertionError("retokenized")):
            service._rebuild_bm25_index(kb)
        with service.db.connect() as conn:
            cid = conn.execute("SELECT id FROM chunks WHERE document_id=%s AND chunk_type='child'",
                               (did,)).fetchone()["id"]
            conn.execute("UPDATE bm25_snapshots SET counts='{}' WHERE chunk_id=%s", (cid,))
        with patch.object(service, "_tokenize", wraps=service._tokenize) as tokenize:
            service._rebuild_bm25_index(kb)
            self.assertEqual(tokenize.call_count, 1)
        result = service.search("ABC123", kb_id=kb)["bm25_results"]
        self.assertEqual(result[0]["chunk_id"], cid)
        self.assertNotIn("_counts", result[0])
        self.assertNotIn("_signature", result[0])
        service.delete_document(UUID(did))
        with service.db.connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM bm25_snapshots WHERE chunk_id=%s",
                                           (cid,)).fetchone())

    def test_independent_worker_write_during_search(self):
        from uuid import UUID
        from knowledge.knowledge_base import KnowledgeBase
        kb = UUID(self.kb)
        did = UUID(self.add())
        peer = KnowledgeBase(os.environ["DATABASE_URL"], str(Path(self.directory.name) / "peer"))
        reader = self.service
        original_run = reader.db.vectors.run

        def commit_before_vector(*args):
            peer.update_document(did, text={"title": "revised", "content": "NEXT7799"}, expected_version=1)
            return original_run(*args)

        with patch.object(reader.db.vectors, "run", side_effect=commit_before_vector):
            before = reader.search("ABC123", kb_id=kb)
        after = reader.search("NEXT7799", kb_id=kb)
        for route in ("vector_results", "bm25_results"):
            self.assertIn("ABC123", before[route][0]["content"])
            self.assertIn("NEXT7799", after[route][0]["content"])
        self.assertEqual(reader._bm25_indexes[kb].tail, peer._bm25_indexes[kb].tail)

    def test_text_update_skip_search_conflict_and_reindex(self):
        did = self.add()
        old = self.get(did)
        self.assertEqual(old["version"], 1)
        self.assertEqual(old["content_hash"], hashlib.sha256("旧版暗号ABC123".encode()).hexdigest())
        with patch.object(self.service, "_chunk_records", side_effect=AssertionError("相同内容不应处理")):
            response = self.put(did, "旧版暗号ABC123")
            self.assertFalse(response.json()["updated"])
        response = self.put(did)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"], 2)
        self.assertEqual(response.json()["document_id"], did)
        self.assertEqual(self.get(did)["content"], "新版暗号XYZ789")
        self.assertEqual(len(self.client.get(f"/knowledge/bases/{self.kb}/documents").json()), 1)
        for phrase, exists in (("ABC123", False), ("XYZ789", True)):
            result = self.client.post("/search", params={"query": phrase, "knowledge_base_id": self.kb}).json()
            self.assertEqual(bool(result["bm25_results"]), exists)
            self.assertTrue(all(r["document_id"] == did for r in result["vector_results"]))
        self.assertEqual(self.put(did).status_code, 409)
        self.assertEqual(self.put(uuid4()).status_code, 404)
        self.client.post(f"/knowledge/documents/{did}/reindex?contextual=false")
        self.assertEqual(self.get(did)["version"], 2)
        self.assertEqual(self.get(did)["content_hash"], response.json()["content_hash"])
        # 再新增初始内容，不可因原内容派生 ID 被占用而跳过或错误复用。
        fresh = self.add()
        self.assertNotEqual(did, fresh)
        self.assertEqual(self.get(fresh)["content"], "旧版暗号ABC123")

    def test_prepare_and_database_failure_preserve_old_version(self):
        did = self.add()
        before, chunks = self.get(did), self.chunks(did)
        with patch.object(self.service, "_chunk_records", side_effect=RuntimeError("embedding error")):
            with self.assertRaises(RuntimeError):
                self.put(did)
        self.assertEqual(self.get(did), before)
        with patch.object(self.service, "_chunk_records", side_effect=EmbeddingError("model unavailable")):
            self.assertEqual(self.put(did).status_code, 502)
        self.assertEqual(self.get(did), before)
        real = self.service._chunk_records
        def invalid(*args):
            rows = real(*args)
            rows[-1]["embedding"] = [1.0, 2.0]
            return rows
        with patch.object(self.service, "_chunk_records", side_effect=invalid):
            with self.assertRaises(psycopg.errors.CheckViolation):
                self.put(did)
        self.assertEqual(self.get(did), before)
        self.assertEqual(self.chunks(did), chunks)
        result = self.client.post("/search", params={"query": "ABC123", "knowledge_base_id": self.kb}).json()
        self.assertTrue(result["bm25_results"])

    def test_file_update_and_invalid_file_preserves_file(self):
        response = self.client.post("/knowledge/upload", params={"knowledge_base_id": self.kb},
                                    files={"file": ("policy.txt", "旧文件ABC123".encode())})
        self.assertEqual(response.status_code, 200, response.text)
        did = response.json()["document_ids"][0]
        path = f"/knowledge/documents/{did}/file"
        original = self.get(did)
        old_bytes = Path(original["file_path"]).read_bytes()
        response = self.client.put(path, params={"expected_version": 1},
                                   files={"file": ("renamed.txt", old_bytes)})
        self.assertFalse(response.json()["updated"])
        response = self.client.put(path, files={"file": ("policy.txt", "新文件XYZ789".encode())})
        self.assertEqual(response.status_code, 200, response.text)
        new = self.get(did)
        self.assertEqual(new["version"], 2)
        self.assertNotEqual(new["file_path"], original["file_path"])
        self.assertEqual(Path(original["file_path"]).read_bytes(), old_bytes)
        self.assertEqual(Path(new["file_path"]).read_text(), "新文件XYZ789")
        for filename, raw in (("bad.json", b"[]"), ("bad.txt", b"\xff"), ("bad.exe", b"x"),
                              ("multi.json", b'[{"title":"a","content":"a"},{"title":"b","content":"b"}]')):
            response = self.client.put(path, files={"file": (filename, raw)})
            self.assertIn(response.status_code, (400, 422), response.text)
            self.assertEqual(self.get(did), new)
        self.service.db.backfill_document_hashes()
        self.assertEqual(self.get(did)["content_hash"], hashlib.sha256("新文件XYZ789".encode()).hexdigest())
        duplicate = self.client.post("/knowledge/upload", params={"knowledge_base_id": self.kb},
                                    files={"file": ("policy.txt", "新文件XYZ789".encode())}).json()
        self.assertEqual(duplicate["added_chunks"], 0)
        self.assertEqual(duplicate["document_ids"], [did])
        fresh = self.client.post("/knowledge/upload", params={"knowledge_base_id": self.kb},
                                files={"file": ("policy.txt", old_bytes)}).json()
        self.assertNotEqual(fresh["document_ids"], [did])

    def test_commit_checks_version_again(self):
        did = self.add()
        real = self.service._chunk_records
        def concurrent(*args):
            rows = real(*args)
            with self.service.db.connect() as conn:
                conn.execute("UPDATE documents SET version = version + 1 WHERE id = %s", (did,))
            return rows
        with patch.object(self.service, "_chunk_records", side_effect=concurrent):
            response = self.put(did)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.get(did)["content"], "旧版暗号ABC123")

    def test_file_database_failure_cleans_new_file(self):
        response = self.client.post("/knowledge/upload", params={"knowledge_base_id": self.kb},
                                    files={"file": ("file.txt", b"old data")}).json()
        did = response["document_ids"][0]
        old = self.get(did)
        files = set(Path(self.directory.name).rglob("*"))
        with patch.object(self.service.db, "replace_document", side_effect=RuntimeError("write error")):
            with self.assertRaises(RuntimeError):
                self.client.put(f"/knowledge/documents/{did}/file", files={"file": ("file.txt", b"new data")})
        self.assertEqual(self.get(did), old)
        self.assertEqual({p for p in Path(self.directory.name).rglob("*") if p.is_file()},
                         {p for p in files if p.is_file()})

    def test_legacy_hash_backfill(self):
        did = self.add()
        with self.service.db.connect() as conn:
            conn.execute("UPDATE documents SET content_hash = NULL WHERE id = %s", (did,))
        self.service.db.backfill_document_hashes()
        self.assertEqual(self.get(did)["content_hash"], hashlib.sha256("旧版暗号ABC123".encode()).hexdigest())
