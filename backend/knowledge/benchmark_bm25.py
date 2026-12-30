"""Run from backend with python -m knowledge.benchmark_bm25."""
import gc
import math
import random
import statistics
import time
import tracemalloc
from uuid import UUID

from rank_bm25 import BM25Okapi
from ingestion.terminology import Terminology
from .bm25 import BM25Index


def measure(fn, runs):
    fn()
    times = []
    for _ in range(runs):
        start = time.perf_counter_ns()
        fn()
        times.append((time.perf_counter_ns() - start) / 1e6)
    return f"{statistics.median(times):.4f}/{sorted(times)[math.ceil(.95 * runs) - 1]:.4f}"


def peak(fn):
    gc.collect()
    tracemalloc.start()
    result = fn()
    size = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return result, size / 1024**2


def chinese_queries():
    """Synthetic Chinese policies using the same tokenizer as the service."""
    tokenize = Terminology().tokenize
    rows = []
    for i in range(10000):
        model = "RTX-4090" if i % 500 == 0 else "RTX-4080"
        policy = "设备保修期内可申请维修。" if i % 4 else "设备不在保修期内。"
        note = "需要提交采购凭证。" if i % 3 else "请联系管理员。"
        rows.append(dict(chunk_id=UUID(int=i), document_id=i // 10,
                         retrieval_text=f"{model} {policy}{note}工单编号 AA-{i}"))
    idx = BM25Index.build(rows, tokenize)
    print("Synthetic Chinese, jieba, 10000 chunks, 40 runs, scalar/current median/p95 ms")
    for query in ("设备", "维修", "设备 维修", "设备 RTX-4090", "RTX-4090"):
        tokens = tokenize(query)
        def scalar():
            ranked = idx._sparse_top(tokens, 5)
            return [{**idx.rows[cid], "rank": i, "score": round(score, 4)}
                    for i, (cid, score) in enumerate(ranked, 1)]

        def current():
            return idx.search(tokens, 5)

        assert scalar() == current()
        print(tokens, len(idx.scores(tokens)), measure(scalar, 40), measure(current, 40))


def main():
    rng = random.Random(18)
    rows = [dict(chunk_id=UUID(int=i), document_id=i // 10,
                 retrieval_text="device " + ("RTX-4090 " if i % 500 == 0 else "") +
                 " ".join("t" + str(rng.randrange(1000)) for _ in range(rng.randrange(8, 25))))
            for i in range(10000)]

    def baseline():
        corpus = [r["retrieval_text"].split() for r in rows]
        return BM25Okapi(corpus), corpus

    def build():
        return BM25Index.build(rows, str.split)

    (old, corpus), old_mb = peak(baseline)
    idx, new_mb = peak(build)
    print("10000 chunks, seed 18, 10 chunks/doc, top 5, median/p95 ms")
    print("build extra Python peak MiB (old/new)", round(old_mb, 2), round(new_mb, 2))
    print("build 7 runs (old/new)", measure(baseline, 7), measure(build, 7))
    for tokens in (["RTX-4090"], ["device"], ["device", "RTX-4090"]):
        def legacy():
            scores = old.get_scores(tokens)
            query = set(tokens)
            result = []
            for i in sorted(range(len(scores)), key=lambda i: float(scores[i]), reverse=True):
                if query.intersection(corpus[i]):
                    result.append({**rows[i], "score": round(float(scores[i]), 4), "rank": len(result)+1})
                    if len(result) == 5:
                        break
            return result

        def full_sort():
            ranked = sorted(idx.scores(tokens).items(), key=idx.rank_key)[:5]
            return [{**idx.rows[cid], "rank": i, "score": round(score, 4)}
                    for i, (cid, score) in enumerate(ranked, 1)]

        def adaptive():
            return idx.search(tokens, 5)

        assert legacy() == full_sort() == adaptive()
        print(tokens, len(idx.scores(tokens)), "hits, 40 runs (old/sort/adaptive)",
              measure(legacy, 40), measure(full_sort, 40), measure(adaptive, 40))

    def update():
        rows[0]["retrieval_text"] = "device RTX-4090 v" + str(idx.version)
        idx.publish([0], BM25Index.build(rows[:10], str.split), idx.version + 1, append=True)

    print("replace 10 chunks 40 runs (delta only)", measure(update, 40))
    assert idx.histogram == build().histogram
    chinese_queries()


if __name__ == "__main__":
    main()
