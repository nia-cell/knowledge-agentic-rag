import unittest
from unittest.mock import patch

from docling_core.types.doc import DocItemLabel, DoclingDocument, TableCell, TableData
from ingestion.chunker import ParentChildChunker
from ingestion.models import DocumentBlock, ParsedDocument


class NativeChunkerTests(unittest.TestCase):
    def test_native_document_controls_parent_structure(self):
        doc = DoclingDocument(name="native")
        doc.add_heading(text="原生保修章节", level=1)
        doc.add_text(label=DocItemLabel.TEXT, text="设备保修期限为三年。")
        doc.add_text(label=DocItemLabel.TEXT, text="提供购买记录后可以申请维修。")
        parsed = ParsedDocument(title="测试", content="回退正文", file_type="pdf",
                                blocks=[DocumentBlock(type="text", content="回退正文")],
                                docling_document=doc.export_to_dict(), docling_input_source="native_parser")
        result = ParentChildChunker().split(parsed)
        self.assertEqual(len(result.parents), 1)
        self.assertIn("设备保修期限", result.parents[0].content)
        self.assertIn("购买记录", result.parents[0].content)
        self.assertEqual(result.parents[0].heading_path, ["原生保修章节"])
        self.assertNotIn("回退正文", result.parents[0].content)

    def test_block_adapter_preserves_source_pages_and_native_document(self):
        parsed = ParsedDocument(title="旧文档", content="旧正文", file_type="pdf", blocks=[
            DocumentBlock(type="heading", content="保修政策", level=1),
            DocumentBlock(type="text", content="保修三年。", page_numbers=[2]),
            DocumentBlock(type="text", content="提供维修服务。", page_numbers=[3]),
        ])
        result = ParentChildChunker().split(parsed)
        self.assertEqual(result.parents[0].page_numbers, [2, 3])
        self.assertTrue(parsed.docling_document)
        self.assertEqual(parsed.docling_input_source, "blocks_adapter")
        again = ParentChildChunker().split(ParsedDocument.model_validate(parsed.model_dump()))
        self.assertEqual(result.model_dump(), again.model_dump())

    def test_native_parent_limit_and_professional_boundary(self):
        text = ("设备采用XG-4090-PRO，支持原路退款。" * 30)
        parsed = ParsedDocument(title="测试", content=text, file_type="text",
                                blocks=[DocumentBlock(type="text", content=text)])
        result = ParentChildChunker(parent_size=150, child_size=40, child_overlap=10,
                                    parent_max_tokens=80, token_counter=len, max_tokens=50).split(parsed)
        self.assertGreater(len(result.parents), 1)
        self.assertTrue(all(len("\n".join([*p.heading_path, p.content])) <= 80 for p in result.parents))
        self.assertTrue(all(len(c.embedding_text) <= 50 for c in result.children))
        self.assertTrue(any("XG-4090-PRO" in c.content for c in result.children))

    def test_native_serialization_keeps_underscore_identifiers(self):
        parsed = ParsedDocument(title="错误码", content="设备返回ERROR_CODE_502。", file_type="text",
                                blocks=[DocumentBlock(type="text", content="设备返回ERROR_CODE_502。")])
        result = ParentChildChunker().split(parsed)
        self.assertIn("ERROR_CODE_502", result.parents[0].content)
        self.assertIn("ERROR_CODE_502", result.children[0].protected_terms)

    def test_oversized_native_heading_is_rejected_before_hybrid_split(self):
        from docling.chunking import HybridChunker
        parsed = ParsedDocument(title="标题", content="正文", file_type="text", blocks=[
            DocumentBlock(type="heading", content="长" * 80, level=1),
            DocumentBlock(type="text", content="有效正文。"),
        ])
        with patch.object(HybridChunker, "chunk", side_effect=AssertionError("不应进入无法容纳标题的原生切分")):
            with self.assertRaisesRegex(ValueError, "标题"):
                ParentChildChunker(parent_max_tokens=32, token_counter=len, max_tokens=256).split(parsed)

    def test_long_dictionary_term_is_rejected_before_native_fragmentation(self):
        from ingestion.terminology import Terminology
        term = "甲乙丙丁戊己庚辛壬癸" * 10
        parsed = ParsedDocument(title="术语", content=term, file_type="text",
                                blocks=[DocumentBlock(type="text", content=term)])
        with self.assertRaisesRegex(ValueError, "保护"):
            ParentChildChunker(parent_max_tokens=32, token_counter=len, max_tokens=256,
                               terminology=Terminology(terms=[term])).split(parsed)

    def test_captioned_table_children_keep_header_and_complete_rows(self):
        doc = DoclingDocument(name="表格")
        caption = doc.add_text(label=DocItemLabel.CAPTION, text="Table 7 Warranty policy")
        cells = [TableCell(text="Model" if i == 0 else f"XG-{i:03d}",
                           start_row_offset_idx=i, end_row_offset_idx=i + 1,
                           start_col_offset_idx=0, end_col_offset_idx=1, column_header=(i == 0))
                 for i in range(16)]
        doc.add_table(data=TableData(num_rows=16, num_cols=1, table_cells=cells), caption=caption)
        parsed = ParsedDocument(title="表格", content="表格", file_type="pdf",
                                blocks=[DocumentBlock(type="text", content="表格")],
                                docling_document=doc.export_to_dict(), docling_input_source="native_parser")
        result = ParentChildChunker(child_size=80, child_overlap=10, token_counter=len, max_tokens=256).split(parsed)
        data_children = [c for c in result.children if "XG-" in c.content]
        self.assertTrue(data_children)
        for child in data_children:
            self.assertTrue(child.table_header_repeated, child.content)
            self.assertIn("Model", child.content)
            self.assertIn("Table 7 Warranty policy", child.content)
            for line in child.content.splitlines():
                if "XG-" in line:
                    self.assertTrue(line.startswith("|") and line.endswith("|"), line)

    def test_adjacent_native_tables_keep_their_own_headers(self):
        doc = DoclingDocument(name="多个表格")
        for heading, prefix in [("Model", "AA"), ("Warranty", "BB")]:
            cells = [TableCell(text=heading if i == 0 else f"{prefix}-{i:03d}",
                               start_row_offset_idx=i, end_row_offset_idx=i + 1,
                               start_col_offset_idx=0, end_col_offset_idx=1, column_header=(i == 0))
                     for i in range(8)]
            doc.add_table(data=TableData(num_rows=8, num_cols=1, table_cells=cells))
        parsed = ParsedDocument(title="表格", content="表格", file_type="pdf",
                                blocks=[DocumentBlock(type="text", content="表格")],
                                docling_document=doc.export_to_dict(), docling_input_source="native_parser")
        result = ParentChildChunker(child_size=70, child_overlap=10).split(parsed)
        for child in result.children:
            if "BB-" in child.content:
                self.assertIn("Warranty", child.content)
            if "AA-" in child.content:
                self.assertIn("Model", child.content)


if __name__ == "__main__":
    unittest.main()
