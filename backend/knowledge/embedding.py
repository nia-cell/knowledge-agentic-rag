"""文本嵌入客户端：调用阿里云百炼（DashScope）OpenAI 兼容接口。"""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_EMBEDDING_MODEL = "text-embedding-v4"
DEFAULT_EMBEDDING_DIMENSION = 1024
DEFAULT_EMBEDDING_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
# 百炼 text-embedding-v4 单次请求最多 10 条输入。
MAX_BATCH_SIZE = 10


class EmbeddingError(RuntimeError):
    """嵌入模型调用失败。"""


class LocalMiniLM:
    """Explicit compatibility mode for stores built with Chroma's default encoder."""
    model = "all-MiniLM-L6-v2"
    dimension = 384
    batch_size = 32
    api_key = None

    def __init__(self):
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
        self.encoder = DefaultEmbeddingFunction()

    def __call__(self, texts):
        if not texts:
            return []
        return [row.tolist() for row in self.encoder(texts)]


class DashScopeEmbeddingFunction:
    """按 OpenAI embeddings 协议调用百炼，返回与输入顺序一致的向量列表。"""

    def __init__(self, api_key=None, model=None, dimension=None, base_url=None):
        self.api_key = (api_key if api_key is not None else os.getenv("DASHSCOPE_API_KEY", "")).strip()
        if not self.api_key:
            raise EmbeddingError("未配置 DASHSCOPE_API_KEY，无法调用文本嵌入模型")
        self.model = (model or os.getenv("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)).strip()
        self.dimension = int(dimension if dimension is not None else os.getenv("EMBEDDING_DIMENSION", DEFAULT_EMBEDDING_DIMENSION))
        if self.dimension <= 0:
            raise EmbeddingError("EMBEDDING_DIMENSION 必须为正整数")
        self.base_url = (base_url or os.getenv("EMBEDDING_BASE_URL", DEFAULT_EMBEDDING_BASE_URL)).rstrip("/")
        requested = int(os.getenv("EMBEDDING_BATCH_SIZE", str(MAX_BATCH_SIZE)))
        self.batch_size = max(1, min(MAX_BATCH_SIZE, requested))
        self.timeout = max(1.0, float(os.getenv("EMBEDDING_TIMEOUT", "60")))
        self.retries = max(0, min(5, int(os.getenv("EMBEDDING_MAX_RETRIES", "2"))))

    def __call__(self, input):
        texts = [str(text) for text in input]
        if not texts:
            return []
        embeddings = []
        for start in range(0, len(texts), self.batch_size):
            embeddings.extend(self._request(texts[start:start + self.batch_size]))
        if len(embeddings) != len(texts):
            raise EmbeddingError(
                f"Embedding 返回数量不一致: 期望 {len(texts)}，实际 {len(embeddings)}"
            )
        return embeddings

    def _request(self, texts):
        payload = json.dumps(
            {
                "model": self.model,
                "input": texts,
                "dimensions": self.dimension,
                "encoding_format": "float",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = Request(
            self.base_url + "/embeddings",
            data=payload,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
        )
        last_error = "unknown_error"
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    data = json.load(response)
                return self._parse(data, len(texts))
            except HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:500]
                exc.close()
                last_error = f"http_{exc.code}: {body}"
                if exc.code not in (408, 429) and exc.code < 500:
                    break
            except (URLError, OSError) as exc:
                last_error = f"timeout: {exc}" if isinstance(
                    getattr(exc, "reason", exc), TimeoutError
                ) else f"network_error: {exc}"
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                last_error = f"invalid_response: {exc}"
                break
            if attempt < self.retries:
                time.sleep(2 ** attempt)
        raise EmbeddingError(f"调用 {self.model} 失败: {last_error}")

    def _parse(self, data, count):
        items = data.get("data")
        if not isinstance(items, list) or len(items) != count:
            raise EmbeddingError(
                f"Embedding 返回数量不一致: 期望 {count}，实际 {len(items) if isinstance(items, list) else '无效'}"
            )
        ordered = sorted(items, key=lambda item: item.get("index", 0))
        vectors = []
        for item in ordered:
            vector = item.get("embedding")
            if not isinstance(vector, list) or len(vector) != self.dimension:
                raise EmbeddingError(
                    f"Embedding 维度不一致: 期望 {self.dimension}，"
                    f"实际 {len(vector) if isinstance(vector, list) else '无效'}"
                )
            vectors.append([float(value) for value in vector])
        return vectors
