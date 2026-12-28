"""Docling 原生父块及安全边界校验，配合带专业词保护的递归子块。"""
import re
from bisect import bisect_right

from langchain_text_splitters import RecursiveCharacterTextSplitter
from pydantic import BaseModel, Field

from .models import ParsedDocument
from .terminology import Terminology
from .native_chunker import native_parents


CHUNKING_VERSION = "docling-hybrid-v1"


class ChunkPiece(BaseModel):
    chunk_type: str
    chunk_index: int
    parent_index: int | None = None
    content: str
    heading_path: list[str] = Field(default_factory=list)
    page_numbers: list[int] = Field(default_factory=list)
    protected_terms: list[str] = Field(default_factory=list)
    start_offset: int = 0
    end_offset: int = 0
    table_header_repeated: bool = False

    @property
    def embedding_text(self):
        return "\n".join([*self.heading_path, self.content])


class ChunkingResult(BaseModel):
    parents: list[ChunkPiece] = Field(default_factory=list)
    children: list[ChunkPiece] = Field(default_factory=list)


class ParentChildChunker:
    def __init__(self, parent_size=1500, child_size=400, child_overlap=60,
                 terminology=None, token_counter=None, max_tokens=None, parent_max_tokens=1024):
        if parent_size < child_size or child_size <= 0 or not 0 <= child_overlap < child_size:
            raise ValueError("父块长度须大于等于子块长度，overlap 须小于子块长度")
        if parent_max_tokens <= 0:
            raise ValueError("父块 token 预算必须大于 0")
        self.parent_max_tokens = parent_max_tokens
        self.parent_size = parent_size
        self.child_size = child_size
        self.child_overlap = child_overlap
        self.terminology = terminology or Terminology()
        self.token_counter = token_counter
        self.max_tokens = max_tokens

    def _windows(self, text, size, overlap=0, heading_path=(), prefix="", check_tokens=False, table_rows=False, token_budget=None):
        if not text:
            return []
        available = size - len(prefix)
        if available <= 0:
            raise ValueError("表头超过分块长度，请增大分块长度")
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=available, chunk_overlap=0, keep_separator="end",
            separators=["\n", ""] if table_rows else ["\n\n", "\n", "。", "！", "？", ";", "；", ". ", "，", " ", ""],
            strip_whitespace=False,
        )
        spans = self.terminology.spans(text)
        span_starts = [left for left, _ in spans]

        def safe_boundary(position):
            index = bisect_right(span_starts, position) - 1
            if index >= 0:
                left, right = spans[index]
                if left < position < right:
                    return left
            return position

        def fits(end):
            value = "\n".join([*heading_path, prefix + text[start:end]])
            budget = token_budget if token_budget is not None else self.max_tokens
            return not check_tokens or budget is None or (self.token_counter or len)(value) <= budget

        output, start = [], 0
        while start < len(text):
            limit = min(start + available, len(text))
            end = safe_boundary(limit)
            previous_end = output[-1][2] if output else start
            # 根据当前起点重新寻找附近自然边界，窗口长度有界，避免反复扫描全文。
            position = start
            candidates = []
            for part in splitter.split_text(text[start:min(start + 2 * available, len(text))]):
                position += len(part)
                if previous_end < position <= end and safe_boundary(position) == position:
                    candidates.append(position)
            if candidates:
                end = candidates[-1]
            elif previous_end > start:
                # 重叠前缀挤占完整句子的空间时，减少 overlap 后重新切分。
                start = previous_end
                continue
            # 缩短输入直到满足真实 tokenizer 上限，保护区间内的边界向前移动。
            while end > start and not fits(end):
                end = safe_boundary(start + max(0, (end - start) * 3 // 4))
                if table_rows:
                    row_end = text.rfind("\n", start, end)
                    if row_end >= start:
                        end = row_end + 1
            if end <= start:
                # 缩短步长可能跳进一个本来能放下的完整保护词，先真实检查最小单元。
                minimum_end = start + 1
                span_index = bisect_right(span_starts, start) - 1
                if span_index >= 0 and spans[span_index][0] == start:
                    minimum_end = spans[span_index][1]
                if minimum_end <= limit and fits(minimum_end):
                    end = minimum_end
            if end <= start:
                raise ValueError("专业词保护内容或标题超过分块/token 上限，请调整长度或词表")
            if output and end <= previous_end:
                # 很小的 token 预算下，缩减 overlap 后继续，避免只重复已有内容。
                start = previous_end
                continue
            output.append((prefix + text[start:end], start, end))
            if end == len(text):
                break
            next_start = end - min(overlap, end - start - 1)
            span_index = bisect_right(span_starts, next_start) - 1
            if span_index >= 0:
                left, right = spans[span_index]
                if left < next_start < right:
                    next_start = right
            start = next_start
        return output

    @staticmethod
    def _table(text):
        lines = text.splitlines(keepends=True)
        for index in range(len(lines) - 1):
            if lines[index].lstrip().startswith("|") and re.fullmatch(r"[\s|:\-]+", lines[index + 1].strip()):
                return "".join(lines[:index + 2]), "".join(lines[index + 2:])
        return "", text

    @staticmethod
    def _regions(text, captions):
        """定位原生块中的 Markdown 表格，表格前紧邻的说明随表头保留。"""
        pattern = re.compile(r"^\|[^\n]*\|[ \t]*\n\|[ \t|:\-]+\|[ \t]*(?:\n|$)", re.MULTILINE)
        headers = list(pattern.finditer(text))
        regions, cursor = [], 0
        for index, match in enumerate(headers):
            start = match.start()
            end = match.end()
            limit = headers[index + 1].start() if index + 1 < len(headers) else len(text)
            while end < limit:
                newline = text.find("\n", end, limit)
                line_end = newline if newline >= 0 else limit
                line = text[end:line_end].strip()
                if not (line.startswith("|") and line.endswith("|")):
                    break
                end = line_end + 1 if newline >= 0 else limit
            for caption in reversed(captions):
                location = text.rfind(caption, cursor, start)
                if location >= 0 and not text[location + len(caption):start].strip():
                    start = location
            if start > cursor and text[cursor:start].strip():
                regions.append((cursor, start, False))
            regions.append((start, end, True))
            cursor = end
        if cursor < len(text) and text[cursor:].strip():
            regions.append((cursor, len(text), False))
        return regions

    def _parent_windows(self, native):
        text = native.content
        value = "\n".join([*native.heading_path, text])
        if len(text) <= self.parent_size and (self.token_counter or len)(value) <= self.parent_max_tokens:
            return [(text, 0, len(text), False)]
        windows = []
        for begin, end, is_table in self._regions(text, native.captions):
            section = text[begin:end]
            header, raw = self._table(section) if is_table else ("", section)
            for content, start, stop in self._windows(
                raw, self.parent_size, prefix=header, table_rows=is_table,
                heading_path=native.heading_path, check_tokens=True, token_budget=self.parent_max_tokens,
            ):
                windows.append((content, begin + len(header) + start, begin + len(header) + stop, is_table))
        return windows

    def split(self, parsed: ParsedDocument):
        result = ChunkingResult()
        parents = native_parents(parsed, self.token_counter or len, self.parent_max_tokens, self.terminology)
        for native in parents:
            headings = native.heading_path
            # 原生父块满足项目上限时完整保留，超限时沿正文/表格边界做安全细分。
            for parent_text, pstart, pend, split_table in self._parent_windows(native):
                parent_index = len(result.parents)

                def pages(begin, end):
                    return sorted({page for left, right, values in native.sources
                                   if left < end and right > begin for page in values})

                parent_pages = native.page_numbers if split_table else pages(pstart, pend)
                result.parents.append(self._piece("parent", parent_index, parent_text, headings, parent_pages))
                # 同一个原生父块可以同时有正文和带说明的表格，子块分别沿合适的边界切分。
                for begin, end, is_table in self._regions(parent_text, native.captions):
                    region = parent_text[begin:end]
                    child_header, child_raw = self._table(region) if is_table else ("", region)
                    children = self._windows(child_raw, self.child_size, 0 if is_table else self.child_overlap,
                                             heading_path=headings, prefix=child_header, check_tokens=True,
                                             table_rows=is_table)
                    for child_text, start, stop in children:
                        child_pages = parent_pages if is_table or split_table else pages(pstart + begin + start, pstart + begin + stop)
                        child = self._piece("child", len(result.children), child_text, headings, child_pages)
                        child.parent_index = parent_index
                        child.start_offset = begin + len(child_header) + start
                        child.end_offset = begin + len(child_header) + stop
                        child.table_header_repeated = bool(child_header)
                        result.children.append(child)
        return result

    def _piece(self, kind, index, text, headings, pages):
        return ChunkPiece(chunk_type=kind, chunk_index=index, content=text,
                          heading_path=headings, page_numbers=pages, end_offset=len(text),
                          protected_terms=list(dict.fromkeys(m["term"] for m in self.terminology.matches(text))))
