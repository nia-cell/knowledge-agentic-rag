"""切片与 BM25 共用的词表及标识符规则。"""
import json
import re
import unicodedata
from pathlib import Path

import jieba


class Terminology:
    def __init__(self, terms=None):
        if terms is None:
            terms = json.loads(Path(__file__).with_name("protected_terms.json").read_text(encoding="utf-8"))
        self.terms = sorted({term.strip() for term in terms if term.strip()}, key=len, reverse=True)
        patterns = [
            r"(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+(?![A-Za-z0-9_-])",
            r"(?<![A-Za-z0-9_.])v?\d+(?:\.\d+){1,3}(?![A-Za-z0-9_.])",
        ]
        patterns.extend(re.escape(term) for term in self.terms)
        self.pattern = re.compile("|".join(patterns), re.IGNORECASE)
        self.segmenter = jieba.Tokenizer()
        for term in self.terms:
            self.segmenter.add_word(unicodedata.normalize("NFKC", term).lower())

    def spans(self, text):
        return [(match.start(), match.end()) for match in self.pattern.finditer(text)]

    def matches(self, text):
        return [{"term": m.group(), "start": m.start(), "end": m.end()} for m in self.pattern.finditer(text)]

    def tokenize(self, text):
        text = unicodedata.normalize("NFKC", text).lower()
        tokens = []
        cursor = 0
        for match in self.pattern.finditer(text):
            tokens.extend(self._ordinary_tokens(text[cursor:match.start()]))
            term = match.group()
            tokens.append(term)
            if re.fullmatch(r"[\u4e00-\u9fff]+", term):
                # 业务术语额外保留普通中文分词，避免短查询失去匹配机会。
                tokens.extend(dict.fromkeys(word for word in jieba.cut(term) if word.strip() and word != term))
            cursor = match.end()
        tokens.extend(self._ordinary_tokens(text[cursor:]))
        return tokens

    def _ordinary_tokens(self, text):
        tokens = []
        for part in re.findall(r"[a-z]+[a-z0-9]*|\d+(?:\.\d+)?|[\u4e00-\u9fff]+", text):
            if re.fullmatch(r"[\u4e00-\u9fff]+", part):
                tokens.extend(word for word in self.segmenter.cut(part) if word.strip())
            else:
                tokens.append(part)
        return tokens
