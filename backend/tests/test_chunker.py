import unittest
import re

from ingestion.models import DocumentBlock, ParsedDocument
from ingestion.chunker import ParentChildChunker
from ingestion.terminology import Terminology


class ChunkerTests(unittest.TestCase):
    def document(self, blocks):
        return ParsedDocument(title="设备手册", content="测试正文", file_type="pdf", blocks=blocks)

    def test_heading_paths_and_cross_page_source(self):
        doc = self.document([
            DocumentBlock(type="heading", content="2 售后服务", level=1),
            DocumentBlock(type="heading", content="2.1 保修政策", level=2),
            DocumentBlock(type="text", content="保修期限为三年。", page_numbers=[2]),
            DocumentBlock(type="text", content="质量问题提供维修。", page_numbers=[3]),
            DocumentBlock(type="heading", content="2.2 退款政策", level=2),
            DocumentBlock(type="text", content="申请原路退款。", page_numbers=[3]),
        ])
        result = ParentChildChunker().split(doc)
        self.assertEqual(len(result.parents), 2)
        self.assertEqual(result.parents[0].heading_path, ["2 售后服务", "2.1 保修政策"])
        self.assertEqual(result.parents[0].page_numbers, [2, 3])
        self.assertNotIn("退款", result.parents[0].content)
        self.assertTrue(all(child.parent_index in (0, 1) for child in result.children))

    def test_protected_words_and_overlap_boundaries(self):
        text = "甲" * 36 + "XG-4090-PRO" + "乙" * 36 + "七天无理由退款" + "丙" * 75
        chunker = ParentChildChunker(parent_size=100, child_size=40, child_overlap=12)
        result = chunker.split(self.document([DocumentBlock(type="text", content=text)]))
        self.assertEqual("".join(parent.content for parent in result.parents), text)
        self.assertTrue(all(len(c.content) <= 40 for c in result.children))
        for parent in result.parents:
            spans = chunker.terminology.spans(parent.content)
            children = [c for c in result.children if c.parent_index == parent.chunk_index]
            covered = set()
            for child in children:
                covered.update(range(child.start_offset, child.end_offset))
                for start, end in spans:
                    self.assertFalse(start < child.start_offset < end)
                    self.assertFalse(start < child.end_offset < end)
            self.assertEqual(covered, set(range(len(parent.content))))

    def test_model_budget_includes_heading(self):
        count = lambda text: len(text) + 2
        chunker = ParentChildChunker(child_size=40, child_overlap=5, token_counter=count, max_tokens=25)
        doc = self.document([
            DocumentBlock(type="heading", content="标题", level=1),
            DocumentBlock(type="text", content="正文" * 60),
        ])
        result = chunker.split(doc)
        self.assertTrue(all(count(c.embedding_text) <= 25 for c in result.children))

    def test_oversized_protected_term_has_clear_error(self):
        doc = self.document([DocumentBlock(type="text", content="MODEL-" + "9" * 100)])
        with self.assertRaisesRegex(ValueError, "保护"):
            ParentChildChunker(parent_size=80, child_size=40, child_overlap=5).split(doc)

    def test_complete_table_and_repeated_header_for_long_table(self):
        table = "| 型号 | 保修 |\n| --- | --- |\n" + "\n".join(f"| XG-{i:04d} | 三年 |" for i in range(30))
        result = ParentChildChunker(parent_size=200, child_size=100, child_overlap=10).split(
            self.document([DocumentBlock(type="table", content=table, page_numbers=[2, 3])]))
        self.assertTrue(all(len(c.content) <= 100 for c in result.children))
        self.assertTrue(all(re.search(r"\|\s*型号\s*\|\s*保修\s*\|", c.content) for c in result.children))
        for child in result.children:
            for line in child.content.splitlines()[2:]:
                self.assertTrue(line.startswith("|") and line.endswith("|"), line)
        for i in range(30):
            self.assertTrue(any(f"XG-{i:04d}" in c.content for c in result.children))

    def test_bm25_keeps_identifiers_and_business_terms(self):
        terms = Terminology()
        tokens = terms.tokenize("支持 XG-4090-PRO，错误码 E-502，可申请七天无理由退款。")
        self.assertIn("xg-4090-pro", tokens)
        self.assertIn("e-502", tokens)
        self.assertIn("七天无理由退款", tokens)
        self.assertIn("退款", tokens)

    def test_registered_name_inside_long_identifier_is_fully_protected(self):
        text = "甲" * 18 + "RapidOCR-PRO-4090" + "乙" * 50
        result = ParentChildChunker(parent_size=80, child_size=30, child_overlap=5).split(
            self.document([DocumentBlock(type="text", content=text)]))
        self.assertTrue(any("RapidOCR-PRO-4090" in child.content for child in result.children))

    def test_docling_title_is_heading_context(self):
        result = ParentChildChunker().split(self.document([
            DocumentBlock(type="title", content="设备手册"),
            DocumentBlock(type="heading", content="保修政策", level=1),
            DocumentBlock(type="text", content="期限为三年。"),
        ]))
        self.assertEqual(len(result.parents), 1)
        self.assertEqual(result.parents[0].heading_path, ["设备手册", "保修政策"])

    def test_fitting_protected_term_is_not_rejected_by_token_shrinking(self):
        term = "MODEL-" + "9" * 17
        chunker = ParentChildChunker(child_size=40, child_overlap=5,
                                    token_counter=lambda text: len(text) + 2, max_tokens=25)
        result = chunker.split(self.document([DocumentBlock(type="text", content=term + "正文" * 20)]))
        self.assertTrue(any(term in child.content for child in result.children))

    def test_overlap_always_adds_new_content(self):
        result = ParentChildChunker().split(self.document([DocumentBlock(type="text", content="甲" * 1000)]))
        self.assertEqual(len(result.children), 3)
        ends = [c.end_offset for c in result.children]
        self.assertTrue(all(left < right for left, right in zip(ends, ends[1:])))

    def test_numbered_heading_without_space_keeps_ancestry(self):
        result = ParentChildChunker().split(self.document([
            DocumentBlock(type="heading", content="6 维护", level=1),
            DocumentBlock(type="heading", content="6.1后续维护安排", level=2),
            DocumentBlock(type="text", content="维护周期为90天。"),
        ]))
        self.assertEqual(result.parents[0].heading_path, ["6 维护", "6.1后续维护安排"])

    def test_overlap_does_not_force_splitting_a_fitting_sentence(self):
        sentence = "乙" * 37 + "。"
        result = ParentChildChunker(child_size=40, child_overlap=12).split(
            self.document([DocumentBlock(type="text", content="甲" * 30 + "。" + sentence)]))
        self.assertTrue(any(sentence in child.content for child in result.children))


if __name__ == "__main__":
    unittest.main()
