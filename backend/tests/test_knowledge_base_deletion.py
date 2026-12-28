"""隔离数据库验证整个知识库的永久删除和重启行为。"""
import os
import unittest
from pathlib import Path
from uuid import UUID
from unittest.mock import patch

import test_document_updates as updates
from knowledge.database import DEFAULT_KB_ID
from knowledge.knowledge_base import KnowledgeBase


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN"), "需要隔离测试数据库")
class KnowledgeBaseDeletionTests(unittest.TestCase):
    setUpClass = classmethod(updates.DocumentUpdateTests.setUpClass.__func__)
    tearDownClass = classmethod(updates.DocumentUpdateTests.tearDownClass.__func__)
    setUp = updates.DocumentUpdateTests.setUp
    add = updates.DocumentUpdateTests.add

    def metadata(self, kb=None):
        return next(b for b in self.client.get("/knowledge/bases").json() if b["id"] == (kb or self.kb))

    def delete(self, kb=None, stamp=None):
        return self.client.delete("/knowledge/bases/" + str(kb or self.kb),
                                  params={"expected_updated_at": stamp} if stamp else {})

    def upload(self, raw=b"ABC123", name="policy.txt"):
        response = self.client.post("/knowledge/upload", params={"knowledge_base_id": self.kb},
                                    files={"file": (name, raw)})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["document_ids"][0]

    def test_a_existing_database_adds_marker_without_reseeding(self):
        before = self.service.db.count(DEFAULT_KB_ID)
        with self.service.db.connect() as conn:
            conn.execute("DELETE FROM service_initializations WHERE name = 'default_knowledge_base'")
        with patch.object(KnowledgeBase, "_default_documents", side_effect=AssertionError("must not reseed")):
            service = KnowledgeBase(self.service.db.dsn, str(Path(self.directory.name) / "legacy"))
        self.assertEqual(service.db.count(DEFAULT_KB_ID), before)

    def test_cascade_vectors_cache_and_other_knowledge_base(self):
        first = self.upload()
        second = self.add("同库另一篇XYZ789", "另一篇")
        source = Path(self.service.db.get_document(first)["file_path"])
        other = self.client.post("/knowledge/bases", json={"name": "保留库-" + self.kb}).json()["id"]
        keeper = self.client.post("/knowledge/add", params={"knowledge_base_id": other},
                                 json={"documents": [{"title": "保留", "content": "保留标记KEEP001"}]}).json()["document_ids"][0]
        with self.service.db.connect() as conn:
            for did in (first, second):
                conn.execute("INSERT INTO context_cache(document_id,cache_key,context_text) VALUES (%s,'cache','背景')", (did,))
        result = self.delete(stamp=self.metadata()["updated_at"])
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertEqual(payload["deleted_documents"], 2)
        self.assertEqual(payload["deleted_cache_entries"], 2)
        self.assertGreater(payload["deleted_child_chunks"], 0)
        self.assertNotIn(UUID(self.kb), self.service._bm25_indexes)
        self.assertFalse(source.exists())
        for did in (first, second):
            self.assertEqual(self.client.get(f"/knowledge/documents/{did}").status_code, 404)
            self.assertEqual(self.client.get(f"/knowledge/documents/{did}/chunks").status_code, 404)
        self.assertEqual(self.client.get(f"/knowledge/bases/{self.kb}/documents").status_code, 404)
        self.assertEqual(self.client.post("/search", params={"query": "ABC123", "knowledge_base_id": self.kb}).status_code, 404)
        self.assertEqual(self.client.get(f"/knowledge/documents/{keeper}").status_code, 200)
        hits = self.client.post("/search", params={"query": "KEEP001", "knowledge_base_id": other}).json()
        self.assertTrue(hits["bm25_results"])
        self.assertEqual(self.delete().status_code, 404)

    def test_conflict_and_active_upload_guard(self):
        old = self.metadata()["updated_at"]
        did = self.add()
        self.assertEqual(self.delete(stamp=old).status_code, 409)
        with self.service.db.connect() as conn:
            conn.execute("UPDATE documents SET status = 'indexing' WHERE id = %s", (did,))
        self.assertEqual(self.delete().status_code, 409)
        with self.service.db.connect() as conn:
            conn.execute("UPDATE documents SET status = 'failed' WHERE id = %s", (did,))
        self.assertEqual(self.delete().status_code, 200)

    def test_default_can_be_deleted_without_recreation(self):
        response = self.delete(DEFAULT_KB_ID)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get('/health').status_code, 200)
        service = KnowledgeBase(self.service.db.dsn, str(Path(self.directory.name) / "legacy"))
        self.assertNotIn(DEFAULT_KB_ID, {b["id"] for b in service.db.list_knowledge_bases()})
        self.assertTrue(any(b["id"] == UUID(self.kb) for b in service.db.list_knowledge_bases()))

    def test_empty_base_delete(self):
        result = self.delete().json()
        self.assertEqual(result["deleted_documents"], 0)
        self.assertEqual(result["deleted_parent_chunks"], 0)
        self.assertEqual(result["deleted_child_chunks"], 0)

    def test_rollback_keeps_files_cache_and_memory_index(self):
        did = self.upload()
        source = Path(self.service.db.get_document(did)["file_path"])
        with self.service.db.connect() as conn:
            conn.execute("INSERT INTO context_cache(document_id,cache_key,context_text) VALUES (%s,'cache','背景')", (did,))
        real = self.service.db.delete_knowledge_base
        def fail(*args):
            real(*args)
            raise RuntimeError("database failure")
        with patch.object(self.service.db, "delete_knowledge_base", side_effect=fail):
            with self.assertRaises(RuntimeError):
                self.delete()
        self.assertTrue(source.exists())
        self.assertEqual(self.client.get(f"/knowledge/documents/{did}").status_code, 200)
        self.assertIn(UUID(self.kb), self.service._bm25_indexes)
        with self.service.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM context_cache WHERE document_id = %s", (did,)).fetchone()["n"], 1)
        self.assertTrue(self.service._bm25_search("ABC123", 5, UUID(self.kb)))

    def test_shared_file_outside_library_preserved(self):
        did = self.upload()
        source = Path(self.service.db.get_document(did)["file_path"])
        other = self.client.post("/knowledge/bases", json={"name": "共享保留-" + self.kb}).json()["id"]
        keeper = self.client.post("/knowledge/add", params={"knowledge_base_id": other},
                                 json={"documents": [{"title": "引用", "content": "另一库引用"}]}).json()["document_ids"][0]
        with self.service.db.connect() as conn:
            conn.execute("UPDATE documents SET file_path = %s WHERE id = %s", (str(source), keeper))
        result = self.delete().json()
        self.assertGreater(result["file_cleanup"]["shared"], 0)
        self.assertTrue(source.exists())
        self.assertEqual(self.client.get(f"/knowledge/documents/{keeper}").status_code, 200)

    def test_file_cleanup_error_does_not_reverse_success(self):
        did = self.upload()
        source = Path(self.service.db.get_document(did)["file_path"])
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            result = self.delete()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["deleted"])
        self.assertGreater(result.json()["file_cleanup"]["failed"], 0)
        self.assertTrue(source.exists())

    def test_zz_last_base_and_restart_remains_empty(self):
        for base in self.client.get("/knowledge/bases").json():
            self.assertEqual(self.delete(base["id"]).status_code, 200)
        service = KnowledgeBase(self.service.db.dsn, str(Path(self.directory.name) / "legacy"))
        self.assertEqual(service.db.list_knowledge_bases(), [])
        self.assertEqual(service._bm25_indexes, {})
        self.assertEqual(self.client.get('/health').json(), {'status': 'ok', 'total_chunks': 0})
        created = self.client.post("/knowledge/bases", json={"name": "重新创建"}).json()["id"]
        self.assertEqual(self.client.get(f"/knowledge/bases/{created}/documents").json(), [])
