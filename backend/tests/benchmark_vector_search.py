"""Run from backend: python -m tests.benchmark_vector_search (requires a test admin DSN)."""
from statistics import median, quantiles, mean
from time import perf_counter
from uuid import uuid4

import numpy as np

from .test_hnsw_search import ADMIN, ANN, EXACT, MODEL, seed, temporary_db, vector_literal


def benchmark(db, size=10000, samples=50):
    rng = np.random.default_rng(42)
    centers = rng.normal(size=(100, 1024))
    with db.connect() as conn:
        kb, doc = seed(conn, 0)
        seed(conn, 100)
        start = perf_counter()
        with conn.cursor().copy("""COPY chunks(id,document_id,chunk_type,content,chunk_index,
                                 embedding,embedding_model) FROM STDIN""") as stream:
            for i in range(size):
                v = centers[i % len(centers)] + rng.normal(size=1024) * 0.1
                stream.write_row((uuid4(), doc, "child", str(i), i, vector_literal(v), MODEL))
        print("insert with index (s)", round(perf_counter() - start, 2))
        conn.execute("ANALYZE chunks")
        conn.execute("ANALYZE documents")
        args = dict(kb=kb, q=vector_literal(centers[0]), k=5, model=MODEL, dim=1024)
        for query in (EXACT, ANN):
            plan = conn.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query, args).fetchone()
            print("HNSW index used:", "idx_chunks_hnsw_v4_1024" in str(plan))
        print("index bytes", conn.execute(
            "SELECT pg_relation_size('idx_chunks_hnsw_v4_1024') AS n").fetchone()["n"])

    times = {False: [], True: []}
    overlaps = []
    with db.connect() as conn:
        conn.prepare_threshold = None
        for i in range(samples + 4):
            query = vector_literal(centers[i % len(centers)] + rng.normal(size=1024) * 0.1)
            hits = {}
            for enabled in (bool(i % 2), not bool(i % 2)):
                db.vectors.ready = enabled
                with conn.transaction():
                    start = perf_counter()
                    rows = db.vectors.run(conn, kb, query, MODEL, 1024, 5)
                    if i >= 4:
                        times[enabled].append(1000 * (perf_counter() - start))
                    hits[enabled] = {r["chunk_id"] for r in rows}
            if i >= 4:
                overlaps.append(len(hits[False] & hits[True]) / 5)
    for key, vals in times.items():
        print("adaptive" if key else "exact", "median/P95 ms",
              round(median(vals), 2), round(quantiles(vals, n=100, method="inclusive")[94], 2))
    print("mean overlap@5", mean(overlaps))


if __name__ == "__main__":
    if not ADMIN:
        raise SystemExit("Set KNOWLEDGE_TEST_ADMIN_DSN for an isolated test server")
    with temporary_db() as db:
        benchmark(db)
