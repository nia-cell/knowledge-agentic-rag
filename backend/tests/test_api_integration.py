"""使用独立临时 PostgreSQL 数据库验证完整链路，显式提供测试管理员 DSN 后运行。"""
import os
import unittest
from uuid import UUID, uuid4
from unittest.mock import patch
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from fastapi.testclient import TestClient

from api.main import app


@unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_ADMIN_DSN"), "需要 KNOWLEDGE_TEST_ADMIN_DSN，测试会创建独立数据库")
class ApiIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_dsn = os.environ["KNOWLEDGE_TEST_ADMIN_DSN"]
        cls.database_name = "chunking_test_" + uuid4().hex
        with psycopg.connect(cls.admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(cls.database_name)))
        config = conninfo_to_dict(cls.admin_dsn)
        config["dbname"] = cls.database_name
        cls.dsn = make_conninfo(**config)
        cls.previous_dsn = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = cls.dsn
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        if cls.previous_dsn is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = cls.previous_dsn
        with psycopg.connect(cls.admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(cls.database_name)))

    def test_xlsx_upload_and_edit_base(self):
        from io import BytesIO
        from openpyxl import Workbook
        client = self.client
        base = client.post("/knowledge/bases", json={"name": "设备库"}).json()
        kb = base["id"]
        params = {"knowledge_base_id": kb}
        book = Workbook()
        book.active.title = "型号"
        book.active.append(["产品", "编号", "库存"])
        book.active.append(["RTX-4090", "0012", 0])
        book.create_sheet("空表")
        book.create_sheet("售后").append(["SERVICE123"])
        hidden = book.create_sheet("内部")
        hidden.append(["SECRET123"])
        hidden.sheet_state = "hidden"
        stream = BytesIO()
        book.save(stream)
        result = client.post("/knowledge/upload", params=params, files={"file": ("产品.xlsx", stream.getvalue())})
        self.assertEqual(result.status_code, 200, result.text)
        doc = "/knowledge/documents/" + result.json()["document_ids"][0]
        data = client.get(doc).json()
        self.assertEqual(data["file_type"], "xlsx")
        self.assertEqual([b["content"] for b in data["parsed_content"]["blocks"] if b["type"] == "heading"],
                         ["型号", "售后"])
        self.assertIn("0012", data["content"])
        self.assertNotIn("SECRET123", str(data))
        before = client.get(doc + "/chunks").json()
        self.assertIn("SERVICE123", str(before))
        path = "/knowledge/bases/" + kb
        current = next(x for x in client.get("/knowledge/bases").json() if x["id"] == kb)
        stamp = {"expected_updated_at": current["updated_at"]}
        body = {"name": " 新设备库 ", "description": " 售后政策 "}
        self.assertEqual(client.put(path, params=stamp, json={"name":" "}).status_code, 422)
        self.assertEqual(client.put(path, params=stamp, json={"name":"默认知识库"}).status_code, 409)
        edited = client.put(path, params=stamp, json=body).json()
        self.assertEqual((edited["id"], edited["name"], edited["description"]), (kb, "新设备库", "售后政策"))
        self.assertEqual(client.put(path, params=stamp, json=body).status_code, 409)
        self.assertEqual(client.get(doc + "/chunks").json(), before)
        hits = client.post("/search", params=dict(params, query="SERVICE123")).json()
        self.assertTrue(hits["bm25_results"], [(r["chunk_type"], r["content"]) for r in before])
        self.assertTrue(hits["vector_results"])
        book["售后"]["A1"] = "NEW456"
        replacement = BytesIO()
        book.save(replacement)
        changed = client.put(doc + "/file", params={"expected_version": 1},
                             files={"file": ("更新.XLSX", replacement.getvalue())})
        self.assertEqual(changed.status_code, 200, changed.text)
        current_doc = client.get(doc).json()
        self.assertIn("NEW456", current_doc["content"])
        self.assertNotIn("SERVICE123", current_doc["content"])
        for raw in (b"broken", self.empty_xlsx()):
            rejected = client.post("/knowledge/upload", params=params, files={"file": ("空.xlsx", raw)})
            self.assertEqual(rejected.status_code, 422, rejected.text)

    @staticmethod
    def empty_xlsx():
        from io import BytesIO
        from openpyxl import Workbook
        buf = BytesIO()
        Workbook().save(buf)
        return buf.getvalue()

    def test_contextual_index_cache_and_fallback(self):
        client = self.client
        ctx = app.state.knowledge_base.contextualizer
        kb = client.post("/knowledge/bases", json={"name": "增强验证"}).json()["id"]
        payload = {"documents": [{"title": "申请条件", "content": "# 申请\n需提前三天申请。\n# 审批\n审批后生效。"}]}
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": "XG-4090-PRO 售后流程。"}}],
                 "usage": {"prompt_cache_hit_tokens": 125}}
        with patch.object(ctx, "key", "test"), patch.object(ctx, "_request", side_effect=[reply, TimeoutError()]), patch.object(ctx, "retries", 0):
            result = client.post("/knowledge/add", params={"knowledge_base_id": kb}, json=payload).json()
        doc = result["document_ids"][0]
        stats = result["contextualization"]
        self.assertEqual((stats["generated"], stats["failed"], stats["prompt_cache_hit_tokens"]), (1, 1, 125))
        path = f"/knowledge/documents/{doc}"
        rows = client.get(path + "/chunks?chunk_type=child").json()
        self.assertEqual(rows[1]["fallback_reason"], "timeout")
        self.assertIn("4090", rows[0]["retrieval_text"])
        self.assertNotIn("4090", rows[0]["content"])
        hits = client.post("/search", params={"knowledge_base_id": kb, "query": "XG-4090-PRO"}).json()
        self.assertEqual(len(hits["bm25_results"]), 1)
        self.assertEqual(len(hits["vector_results"]), 2)
        with patch.object(ctx, "key", ""), patch.object(ctx, "_request") as request:
            stats = client.post(path + "/reindex").json()["contextualization"]
            self.assertEqual(stats["reused"], 1)
            self.assertEqual(stats["fallback_reasons"], {"missing_api_key": 1})
            stats = client.post(path + "/reindex?contextual=false").json()["contextualization"]
            self.assertEqual(stats["disabled"], 2)
            request.assert_not_called()
        hits = client.post("/search", params={"knowledge_base_id": kb, "query": "XG-4090-PRO"}).json()
        self.assertEqual(hits["bm25_results"], [])

    def test_preview_import_lookup_reindex_and_failure_preserves_old_chunks(self):
        client = self.client
        kb = client.post("/knowledge/bases", json={"name": "分块验证"}).json()["id"]
        text = "# 售后服务\n## 保修政策\n" + ("设备支持XG-4090-PRO，保修期限为三年。" * 35) + "\n## 退款政策\n支持七天无理由退款，可申请原路退款。"
        preview = client.post("/knowledge/chunking/preview", json={"content": text})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertGreater(preview.json()["parent_count"], 1)
        self.assertTrue(all(c["embedding_token_count"] <= 256 for c in preview.json()["children"]))
        self.assertTrue(any("xg-4090-pro" in c["bm25_tokens"] for c in preview.json()["children"]))
        self.assertEqual(client.post("/knowledge/chunking/preview", json={"content": ""}).status_code, 422)
        self.assertEqual(client.post("/knowledge/chunking/preview", json={"content": text, "child_overlap": 400}).status_code, 422)
        imported = client.post("/knowledge/add", params={"knowledge_base_id": kb},
                               json={"documents": [{"title": "测试手册", "content": text}]})
        self.assertEqual(imported.status_code, 200, imported.text)
        document = client.get(f"/knowledge/bases/{kb}/documents").json()[0]
        document_id = document["id"]
        self.assertEqual(document["chunking_version"], "docling-hybrid-v1")
        detail = client.get(f"/knowledge/documents/{document_id}").json()
        self.assertTrue(detail["parsed_content"]["docling_document"])
        self.assertEqual(preview.json()["parent_strategy"], "Docling HybridChunker")
        parents = client.get(f"/knowledge/documents/{document_id}/chunks", params={"chunk_type": "parent"}).json()
        children = client.get(f"/knowledge/documents/{document_id}/chunks", params={"chunk_type": "child"}).json()
        parent_ids = {p["chunk_id"] for p in parents}
        self.assertTrue(all(c["parent_id"] in parent_ids for c in children))
        self.assertEqual(len(children), imported.json()["added_chunks"])
        self.assertEqual(document["parent_chunks"], len(parents))
        chosen_parent = children[0]["parent_id"]
        self.assertEqual(client.get(f"/knowledge/chunks/{chosen_parent}").json()["chunk_type"], "parent")
        siblings = client.get(f"/knowledge/documents/{document_id}/chunks", params={"parent_id": chosen_parent}).json()
        self.assertTrue(all(c["parent_id"] == chosen_parent for c in siblings))
        before = {c["chunk_id"] for c in children}
        self.assertEqual(client.get(f"/knowledge/documents/{document_id}/chunking-preview").status_code, 200)
        self.assertEqual(client.post(f"/knowledge/documents/{document_id}/reindex").status_code, 200)
        after = client.get(f"/knowledge/documents/{document_id}/chunks", params={"chunk_type": "child"}).json()
        self.assertEqual(before, {c["chunk_id"] for c in after})
        kb_service = app.state.knowledge_base
        _, parsed = kb_service.parsed_document(document_id)
        invalid_records = kb_service._chunk_records(UUID(document_id), parsed)
        invalid_records[-1]["embedding"] = [1.0, 2.0]
        with patch.object(kb_service, "_chunk_records", return_value=invalid_records):
            with self.assertRaises(psycopg.errors.CheckViolation):
                client.post(f"/knowledge/documents/{document_id}/reindex")
        rolled_back = client.get(f"/knowledge/documents/{document_id}/chunks", params={"chunk_type": "child"}).json()
        self.assertEqual(before, {c["chunk_id"] for c in rolled_back})
        found = client.post("/search", params={"query": "XG-4090-PRO", "knowledge_base_id": kb}).json()
        for group in ("bm25_results", "vector_results"):
            self.assertTrue(found[group])
            self.assertTrue(all(c["chunk_type"] == "child" and c["parent_id"] for c in found[group]))
        self.assertEqual(client.get("/knowledge/stats", params={"knowledge_base_id": kb}).json()["child_chunks"], len(children))
        duplicate = client.post("/knowledge/add", params={"knowledge_base_id": kb},
                                json={"documents": [{"title": "测试手册", "content": text}]}).json()
        self.assertEqual(duplicate["added_chunks"], 0)
        with psycopg.connect(self.dsn) as conn:
            # 验证旧模型结构仍可读取，失败重建不会删除原有可检索片段。
            conn.execute("UPDATE documents SET parsed_content = NULL, content = NULL WHERE id = %s", (document_id,))
        self.assertEqual(client.post(f"/knowledge/documents/{document_id}/reindex").status_code, 422)
        remaining = client.get(f"/knowledge/documents/{document_id}/chunks", params={"chunk_type": "child"}).json()
        self.assertEqual(before, {c["chunk_id"] for c in remaining})

    def test_text_upload_and_legacy_record_are_compatible(self):
        kb = self.client.post("/knowledge/bases", json={"name": "上传兼容验证"}).json()["id"]
        payload = "# 操作说明\n## 排查\n出现 E-502 时，请检查 XG-4090-PRO。"
        result = self.client.post("/knowledge/upload", params={"knowledge_base_id": kb},
                                  files={"file": ("说明.txt", payload.encode(), "text/plain")})
        self.assertEqual(result.status_code, 200, result.text)

        document_id = result.json()["document_ids"][0]
        duplicate = self.client.post("/knowledge/upload", params={"knowledge_base_id": kb},
                                     files={"file": ("说明.txt", payload.encode(), "text/plain")})
        self.assertEqual(duplicate.json()["added_chunks"], 0)
        children = self.client.get(f"/knowledge/documents/{document_id}/chunks", params={"chunk_type": "child"}).json()
        child = children[0]
        # 旧版本片段 parent_id 为空、元数据为空仍须兼容检索。
        with psycopg.connect(self.dsn) as conn:
            conn.execute("UPDATE chunks SET parent_id = NULL, heading_path = '[]' WHERE id = %s", (child["chunk_id"],))
        result = self.client.post("/search", params={"query": "E-502", "knowledge_base_id": kb})
        self.assertEqual(result.status_code, 200, result.text)


    @unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_PDF"), "需要扫描 PDF 测试文件")
    def test_pdf_upload_stores_native_document_and_page_provenance(self):
        kb = self.client.post("/knowledge/bases", json={"name": "原生 PDF 验证"}).json()["id"]
        result = self.client.post("/knowledge/upload", params={"knowledge_base_id": kb},
                                  files={"file": ("扫描测试.pdf", Path(os.environ["KNOWLEDGE_TEST_PDF"]).read_bytes(), "application/pdf")})
        self.assertEqual(result.status_code, 200, result.text)
        document_id = result.json()["document_ids"][0]
        detail = self.client.get(f"/knowledge/documents/{document_id}").json()
        self.assertTrue(detail["parsed_content"]["docling_document"])
        self.assertEqual(detail["parsed_content"]["docling_input_source"], "native_parser")
        self.assertIn("SCAN-86427", detail["content"])
        preview = self.client.get(f"/knowledge/documents/{document_id}/chunking-preview").json()
        self.assertEqual(preview["docling_input_source"], "native_parser")
        self.assertTrue(any(3 in p["page_numbers"] for p in preview["parents"]))
        self.assertEqual(self.client.post(f"/knowledge/documents/{document_id}/reindex").status_code, 200)
if __name__ == "__main__":
    unittest.main()

