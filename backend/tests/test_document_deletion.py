"""在隔离数据库验证删除级联、索引切换和文件清理，不调用真实模型。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import test_document_updates as updates


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN"), "需要隔离测试数据库")
class DocumentDeletionTests(unittest.TestCase):
    setUpClass = classmethod(updates.DocumentUpdateTests.setUpClass.__func__)
    tearDownClass = classmethod(updates.DocumentUpdateTests.tearDownClass.__func__)
    setUp = updates.DocumentUpdateTests.setUp
    add = updates.DocumentUpdateTests.add
    get = updates.DocumentUpdateTests.get
    chunks = updates.DocumentUpdateTests.chunks
    put = updates.DocumentUpdateTests.put

    def delete(self, did, version=1):
        return self.client.delete(f"/knowledge/documents/{did}", params={"expected_version": version})

    def upload(self, name="policy.txt", raw=b"ABC123"):
        result = self.client.post("/knowledge/upload", params={"knowledge_base_id": self.kb},
                                  files={"file": (name, raw)})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["document_ids"]

    def cache(self, did):
        with self.service.db.connect() as conn:
            conn.execute("INSERT INTO context_cache(document_id,cache_key,context_text) VALUES (%s,'test','context')",
                         (did,))

    def test_cascade_and_empty_search_and_no_resurrection(self):
        did = self.add()
        before = self.service.db.list_chunks(did)
        self.cache(did)
        result = self.delete(did)
        self.assertEqual(result.status_code, 200, result.text)
        data = result.json()
        self.assertTrue(data["deleted"])
        self.assertEqual(data["deleted_parent_chunks"], sum(c["chunk_type"] == "parent" for c in before))
        self.assertEqual(data["deleted_child_chunks"], sum(c["chunk_type"] == "child" for c in before))
        self.assertEqual(data["deleted_cache_entries"], 1)
        self.assertEqual(self.client.get(f"/knowledge/documents/{did}").status_code, 404)
        self.assertEqual(self.client.get(f"/knowledge/documents/{did}/chunks").status_code, 404)
        with self.service.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM context_cache WHERE document_id = %s",
                                          (did,)).fetchone()["n"], 0)
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM chunks WHERE document_id = %s",
                                          (did,)).fetchone()["n"], 0)
        found = self.client.post("/search", params={"query": "ABC123", "knowledge_base_id": self.kb}).json()
        self.assertEqual(found["vector_results"], [])
        self.assertEqual(found["bm25_results"], [])
        self.assertEqual(self.delete(did).status_code, 404)
        self.service._rebuild_bm25_index(UUID(self.kb))
        self.assertEqual(self.service.db.count(UUID(self.kb)), 0)

    def test_other_documents_and_index_survive(self):
        did = self.add()
        other = self.add("保留标记XYZ789", "保留文档")
        result = self.delete(did)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.get(other)["title"], "保留文档")
        for term, matched in (("ABC123", False), ("XYZ789", True)):
            found = self.client.post("/search", params={"query": term, "knowledge_base_id": self.kb}).json()
            self.assertEqual(bool(found["bm25_results"]), matched)
            self.assertTrue(all(r["document_id"] == other for r in found["vector_results"]))

    def test_version_conflict_and_processing_guard(self):
        did = self.add()
        self.assertEqual(self.put(did).status_code, 200)
        self.assertEqual(self.delete(did).status_code, 409)
        with self.service.db.connect() as conn:
            conn.execute("UPDATE documents SET status = 'parsing' WHERE id = %s", (did,))
        self.assertEqual(self.delete(did, 2).status_code, 409)
        with self.service.db.connect() as conn:
            conn.execute("UPDATE documents SET status = 'failed' WHERE id = %s", (did,))
        self.assertEqual(self.delete(did, 2).status_code, 200)

    def test_transaction_failure_keeps_document_cache_file_and_bm25(self):
        did = self.upload()[0]
        original = self.get(did)
        self.cache(did)
        real = self.service.db.delete_document
        def rollback(*args):
            real(*args)
            raise RuntimeError("simulated commit failure")
        with patch.object(self.service.db, "delete_document", side_effect=rollback):
            with self.assertRaises(RuntimeError):
                self.delete(did)
        self.assertEqual(self.get(did), original)
        self.assertTrue(Path(original["file_path"]).is_file())
        with self.service.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM context_cache WHERE document_id = %s",
                                          (did,)).fetchone()["n"], 1)
        self.assertTrue(self.service._bm25_search("ABC123", 5, original["knowledge_base_id"]))
        with patch.object(self.service, "_build_bm25_index", side_effect=RuntimeError("index failure")):
            with self.assertRaises(RuntimeError):
                self.delete(did)
        self.assertEqual(self.get(did), original)

    def test_shared_json_file_kept_until_last_reference_deleted(self):
        raw = json.dumps([{"title": "A", "content": "ABC123"}, {"title": "B", "content": "XYZ789"}]).encode()
        a, b = self.upload("shared.json", raw)
        source = Path(self.get(a)["file_path"])
        self.assertEqual(self.get(a)["file_path"], self.get(b)["file_path"])
        result = self.delete(a).json()
        self.assertGreaterEqual(result["file_cleanup"]["shared"], 1)
        self.assertTrue(source.is_file())
        self.assertEqual(self.delete(b).status_code, 200)
        self.assertFalse(source.exists())

    def test_current_and_old_version_files_removed(self):
        did = self.upload()[0]
        files = [Path(self.get(did)["file_path"])]
        for content in (b"version two", b"version three"):
            result = self.client.put(f"/knowledge/documents/{did}/file", files={"file": ("policy.txt", content)})
            self.assertEqual(result.status_code, 200, result.text)
            files.append(Path(self.get(did)["file_path"]))
        self.assertTrue(all(p.is_file() for p in files))
        result = self.delete(did, 3)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(all(not p.exists() for p in files))

    def test_files_outside_upload_directory_not_deleted(self):
        did = self.add()
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory) / "external.txt"
            outside.write_text("keep")
            with self.service.db.connect() as conn:
                conn.execute("UPDATE documents SET file_path = %s WHERE id = %s", (str(outside), did))
            result = self.delete(did).json()
            self.assertTrue(result["deleted"])
            self.assertEqual(result["file_cleanup"]["outside_uploads"], 1)
            self.assertTrue(outside.is_file())

    def test_file_failure_reports_warning_after_database_delete(self):
        did = self.upload()[0]
        source = Path(self.get(did)["file_path"])
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            result = self.delete(did)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertGreater(result.json()["file_cleanup"]["failed"], 0)
        self.assertEqual(self.client.get(f"/knowledge/documents/{did}").status_code, 404)
        self.assertTrue(source.is_file())

    def test_bm25_incremental_paths_and_recovery(self):
        kb = UUID(self.kb)
        db = self.service.db
        index = self.service._bm25_indexes[kb]
        with patch.object(db, "retrieval_rows", wraps=db.retrieval_rows) as reads:
            first = self.add()
            second = self.upload("hardware.txt", b"RTX-4090")[0]
            self.service.reindex_document(UUID(second), contextual=False)
            self.assertEqual(self.put(first).status_code, 200)
            self.assertEqual(self.delete(second).status_code, 200)
            self.assertEqual([list(map(str, c.args[1])) for c in reads.call_args_list],
                             [[first], [second], [second], [first], [second]])
        self.assertIs(self.service._bm25_indexes[kb], index)
        self.assertEqual(index.version, 5)
        self.assertFalse(self.service.search("ABC123", kb_id=kb)["bm25_results"])
        self.assertTrue(self.service.search("XYZ789", kb_id=kb)["bm25_results"])
        with patch.object(index, "publish", side_effect=RuntimeError("publication failed")):
            with self.assertLogs("knowledge.knowledge_base", level="ERROR"):
                self.add("RECOVER009", "recovery")
        self.assertNotIn(kb, self.service._bm25_indexes)
        with patch.object(db, "retrieval_rows", side_effect=RuntimeError("rebuild failed")):
            with self.assertRaises(RuntimeError):
                self.service.search("RECOVER009", kb_id=kb)
        self.assertNotIn(kb, self.service._bm25_indexes)
        self.assertTrue(self.service.search("RECOVER009", kb_id=kb)["bm25_results"])
        restored = self.service._bm25_indexes[kb]
        self.assertEqual(restored.version, 6)
        restored.version -= 1
        self.service.search("RECOVER009", kb_id=kb)
        self.assertIsNot(restored, self.service._bm25_indexes[kb])
        self.assertEqual(self.service._bm25_indexes[kb].version, 6)
