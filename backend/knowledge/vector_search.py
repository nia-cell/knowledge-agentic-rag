"""按候选规模选择 L2 检索路径。查询和回退复用同一向量、快照和过滤条件。"""
import logging
from pathlib import Path
from time import perf_counter

import psycopg

from .search_stats import SearchStats
from .search_strategy import SearchConfig

log = logging.getLogger(__name__)

_SCOPE = """
    FROM chunks c JOIN documents d ON d.id = c.document_id
    WHERE d.knowledge_base_id = %(kb)s AND d.status = 'completed'
      AND c.chunk_type = 'child' AND c.embedding_model = %(model)s
      AND vector_dims(c.embedding) = %(dim)s
"""
_FIELDS = """c.id AS chunk_id, c.document_id, c.parent_id, c.chunk_type, c.content,
    c.context_text, c.retrieval_text, c.retrieval_mode, c.context_status,
    c.fallback_reason, c.context_metadata, c.chunk_index, c.page_number,
    c.legacy_chunk_id, d.title, d.knowledge_base_id, c.heading_path,
    c.page_numbers, c.protected_terms"""
# + 0 阻止优化器把精确回退重新规划为 ANN 扫描。
EXACT = f"""SELECT {_FIELDS}, c.embedding <-> %(q)s::vector AS distance
    {_SCOPE} ORDER BY (c.embedding <-> %(q)s::vector) + 0, c.id LIMIT %(k)s"""
# 将固定模型和维度写入 SQL，使通用计划也能识别部分索引。
_ANN_SCOPE = _SCOPE.replace("%(model)s", "'text-embedding-v4'").replace("%(dim)s", "1024")
ANN = f"""SELECT * FROM (
    SELECT {_FIELDS}, c.embedding::vector(1024) <-> %(q)s::vector(1024) AS distance
    {_ANN_SCOPE} ORDER BY distance LIMIT %(k)s
) candidates ORDER BY distance, chunk_id"""
# 仅探测是否存在第 threshold + 1 条，避免为选路做全量计数。
PROBE = f"""SELECT 1 {_ANN_SCOPE} LIMIT 1 OFFSET %(threshold)s"""


# Dual mode reads a single published generation. The ranking strategy stays shared.
def _published_query(sql):
    return (sql.replace("FROM chunks c JOIN documents d ON d.id = c.document_id",
                        "FROM kb_index.search_chunks c")
            .replace("d.knowledge_base_id", "c.knowledge_base_id").replace("d.title", "c.title")
            .replace("d.status = 'completed'",
                     "c.valid_from <= %(seq)s AND (c.valid_to IS NULL OR c.valid_to > %(seq)s)"))


class VectorSearch:
    def __init__(self, dual=False):
        self.dual = dual
        self.config = SearchConfig.from_env()
        self.stats = SearchStats()
        self.ready = False

    def initialize(self, conn):
        cfg = self.config
        self.ready = False
        if not cfg.enabled:
            return
        version = conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()
        if not version or tuple(map(int, version["extversion"].split(".")[:2])) < (0, 8):
            log.warning("pgvector 不支持迭代扫描，沿用精确检索")
            return
        ddl = Path(__file__).with_name("hnsw.sql").read_text(encoding="utf-8")
        table = "kb_index.search_chunks" if self.dual else "chunks"
        index = ("kb_index." if self.dual else "") + "idx_chunks_hnsw_v4_1024"
        if self.dual:
            ddl = ddl.replace("ON chunks USING", "ON kb_index.search_chunks USING")
            ddl = ddl.replace("chunks_embedding_dim_stats", "kb_index.chunks_embedding_dim_stats")
            ddl = ddl.replace("FROM chunks;", "FROM kb_index.search_chunks;")
        try:
            with conn.transaction():
                first_build = conn.execute(
                    "SELECT to_regclass(%s) IS NULL AS needed", (index,)
                ).fetchone()["needed"]
                conn.execute(ddl.format(m=cfg.m, construction=cfg.construction))
                if first_build:
                    conn.execute("ANALYZE " + table)
                self.ready = bool(conn.execute("""
                    SELECT 1 FROM pg_index WHERE indisvalid AND indrelid = %s::regclass
                      AND indexrelid = to_regclass(%s)
                """, (table, index)).fetchone())
        except psycopg.Error:
            log.exception("HNSW 建索引失败，沿用精确检索")

    def run(self, conn, kb_id, literal, model, dim, k, seq=None, allowed=None, coverage=1.0):
        start = perf_counter()
        cfg = self.config
        args = dict(kb=kb_id, q=literal, model=model, dim=dim, k=k, threshold=max(cfg.threshold, k))
        probe, ann, exact = PROBE, ANN, EXACT
        if self.dual:
            if seq is None:
                raise ValueError("Missing published batch")
            args["seq"] = seq
            probe, ann, exact = map(_published_query, (probe, ann, exact))
        if allowed is not None:
            if not allowed:
                return []
            args["allowed"] = list(allowed)
            predicate = "WHERE c.document_id=ANY(%(allowed)s::uuid[]) AND "
            probe, ann, exact = (s.replace("WHERE ", predicate, 1) for s in (probe, ann, exact))
        # Very selective filters favour exact search over a shared graph.
        use_ann = (coverage >= 0.05 and cfg.enabled and self.ready and model == "text-embedding-v4"
                   and dim == 1024 and k <= cfg.max_ef
                   and conn.execute(probe, args).fetchone() is not None)
        width, fallback = 0, False
        if use_ann:
            key = kb_id, cfg.initial_ef(k)
            if allowed is not None:
                key += ("limited" if coverage < 0.5 else "broad",)
            width = self.stats.width(key)
            conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            conn.execute("SELECT set_config('hnsw.ef_search', %s, true)", (str(width),))
            rows = conn.execute(ann, args).fetchall()
            fallback = len(rows) < k
            self.stats.record(key, width, fallback, cfg.max_ef)
        if not use_ann or fallback:
            rows = conn.execute(exact, args).fetchall()
        for rank, row in enumerate(rows, 1):
            row["score"] = round(1 - row.pop("distance") ** 2, 4)
            row["rank"] = rank
        log.info("vector_search kb=%s requested_path=%s ef=%d k=%d rows=%d fallback=%s ms=%.2f",
                 kb_id, "hnsw" if use_ann else "exact", width, k, len(rows), fallback,
                 (perf_counter() - start) * 1000)
        return rows
