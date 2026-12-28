"""Docling HybridChunker 的项目适配层，保留原生结构和来源信息。"""
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Callable

from docling.chunking import HierarchicalChunker, HybridChunker
from docling_core.transforms.chunker.hierarchical_chunker import ChunkingDocSerializer, ChunkingSerializerProvider
from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer
from docling_core.transforms.serializer.markdown import MarkdownTableSerializer
from docling_core.types.doc import DocItemLabel, DoclingDocument, RefItem


class CountingTokenizer(BaseTokenizer):
    counter: Callable[[str], int]
    limit: int

    def count_tokens(self, text: str) -> int:
        return self.counter(text)

    def get_max_tokens(self) -> int:
        return self.limit

    def get_tokenizer(self) -> Any:
        return self.counter


class MarkdownTableProvider(ChunkingSerializerProvider):
    def get_serializer(self, doc):
        return ChunkingDocSerializer(doc=doc, table_serializer=MarkdownTableSerializer())


@dataclass
class NativeParent:
    content: str
    heading_path: list[str]
    page_numbers: list[int]
    sources: list[tuple[int, int, list[int]]]
    captions: list[str]


def document_from_blocks(parsed):
    """旧记录和文本输入使用结构适配，不制造 PDF 坐标或页码。"""
    doc = DoclingDocument(name=parsed.title)
    page_map = {}
    table_converter = None
    for block in parsed.blocks:
        if not block.content.strip():
            continue
        if block.type == "heading":
            items = [doc.add_heading(text=block.content, level=block.level or 1)]
        elif block.type == "table":
            from docling.datamodel.base_models import DocumentStream, InputFormat
            from docling.document_converter import DocumentConverter
            if table_converter is None:
                table_converter = DocumentConverter(allowed_formats=[InputFormat.MD])
            converted = table_converter.convert(DocumentStream(
                name="table.md", stream=BytesIO(block.content.encode("utf-8"))))
            if not converted.document.tables:
                raise ValueError("旧记录的表格无法还原，请重新上传原文档")
            items = [doc.add_table(data=table.data) for table in converted.document.tables]
        elif block.type == "list_item":
            items = [doc.add_list_item(text=block.content)]
        else:
            label = DocItemLabel.TITLE if block.type == "title" else DocItemLabel.TEXT
            items = [doc.add_text(label=label, text=block.content)]
        for item in items:
            page_map[item.self_ref] = block.page_numbers
    parsed.docling_document = doc.export_to_dict()
    parsed.docling_page_map = page_map
    parsed.docling_input_source = "blocks_adapter"
    return doc


def native_parents(parsed, counter, max_tokens, terminology):
    doc = DoclingDocument.model_validate(parsed.docling_document) if parsed.docling_document else document_from_blocks(parsed)
    chunker = HybridChunker(tokenizer=CountingTokenizer(counter=counter, limit=max_tokens),
                            merge_peers=True, serializer_provider=MarkdownTableProvider())
    serializer = chunker.serializer_provider.get_serializer(doc=doc)
    for structural in HierarchicalChunker().chunk(dl_doc=doc, doc_serializer=serializer):
        # 与锁定版本 HybridChunker 的预算算法保持一致，防止丢失标题或先拆坏长术语。
        available = max_tokens - chunker._doc_chunk_length(structural).other_len
        if available <= 0:
            raise ValueError("标题或表格说明超过 Docling 父块 token 预算，请缩短标题或增大 parent_max_tokens")
        for match in terminology.matches(structural.text):
            if counter(match["term"]) > available:
                raise ValueError("专业词保护内容超过 Docling 父块可用 token 预算，请调整词表或 parent_max_tokens")
    chunks = list(chunker.chunk(dl_doc=doc))
    # 同一原始元素被 native tokenizer 拆分时，检查专业词是否横跨输出边界。
    for index in range(1, len(chunks)):
        previous, current = chunks[index - 1], chunks[index]
        shared = {item.self_ref for item in previous.meta.doc_items} & {item.self_ref for item in current.meta.doc_items}
        if not shared or previous.meta.headings != current.meta.headings:
            continue
        boundary = len(previous.text)
        for match in terminology.matches(previous.text + current.text):
            if match["start"] < boundary < match["end"]:
                # 确认该词确实来自同一源元素，避免拼接后误识别新的标识符。
                if any(match["term"] in getattr(RefItem(cref=item.self_ref).resolve(doc), "text", "")
                       for item in current.meta.doc_items if item.self_ref in shared):
                    suffix = previous.text[match["start"]:]
                    chunks[index - 1] = previous.model_copy(update={"text": previous.text[:match["start"]]})
                    chunks[index] = current.model_copy(update={"text": suffix + current.text})
                    break
    parents = []
    for chunk in chunks:
        if not chunk.text.strip():
            continue
        sources, all_pages = [], set()
        cursor = 0
        # DocChunk 元数据中的元素可能是通用 DocItem，回查原生文档恢复真实类型与完整属性。
        items = [RefItem(cref=item.self_ref).resolve(doc) for item in chunk.meta.doc_items]
        for item in items:
            if item.self_ref in parsed.docling_page_map:
                pages = parsed.docling_page_map[item.self_ref]
            elif parsed.file_type in {"pdf", "pptx"}:
                pages = sorted({prov.page_no for prov in item.prov if prov.page_no > 0})
            else:
                pages = []
            all_pages.update(pages)
            original = getattr(item, "text", "")
            start = chunk.text.find(original, cursor) if original else -1
            if start >= 0:
                end = start + len(original)
                cursor = end
                sources.append((start, end, pages))
            else:
                # 原生表格序列化或一个元素被切成多块时，来源范围保守保留。
                sources.append((0, len(chunk.text), pages))
        parents.append(NativeParent(
            content=chunk.text, heading_path=list(chunk.meta.headings or []),
            page_numbers=sorted(all_pages),
            sources=sources,
            captions=[item.text for item in items if item.label == DocItemLabel.CAPTION and hasattr(item, "text")],
        ))
    return parents
