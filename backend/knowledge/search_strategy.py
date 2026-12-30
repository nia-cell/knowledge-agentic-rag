"""向量路径配置。构建参数仅在新建索引时生效。"""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SearchConfig:
    enabled: bool = True
    threshold: int = 1000
    m: int = 16
    construction: int = 128
    min_ef: int = 40
    max_ef: int = 320

    @classmethod
    def from_env(cls):
        cfg = cls(
            os.getenv("HNSW_ENABLED", "true").lower() in ("1", "true", "yes", "on")
            and os.getenv("HNSW_ITERATIVE_SCAN", "strict_order") == "strict_order",
            int(os.getenv("HNSW_EXACT_THRESHOLD", "1000")),
            int(os.getenv("HNSW_M", "16")),
            int(os.getenv("HNSW_EF_CONSTRUCTION", "128")),
            int(os.getenv("HNSW_EF_SEARCH_MIN", "40")),
            int(os.getenv("HNSW_EF_SEARCH_MAX", "320")),
        )
        if not (cfg.threshold >= 0 and 2 <= cfg.m <= 100
                and 2 * cfg.m <= cfg.construction <= 1000
                and 1 <= cfg.min_ef <= cfg.max_ef <= 1000):
            raise ValueError("HNSW 配置超出范围")
        return cfg

    def initial_ef(self, k):
        width = self.min_ef
        while width < k and width < self.max_ef:
            width *= 2
        return min(width, self.max_ef)
