import unittest
from random import Random
from unittest.mock import patch
from uuid import UUID

from rank_bm25 import BM25Okapi
from knowledge.bm25 import BM25Index


def row(cid, text, did=None):
    return dict(chunk_id=cid, document_id=cid if did is None else did,
                heading_path=[], content=text)


class BM25Tests(unittest.TestCase):
    def compare(self, index, rows):
        corpus = [r["content"].split() for r in rows]
        reference = BM25Okapi(corpus)
        self.assertEqual(index.total_length, sum(map(len, corpus)))
        self.assertEqual(sum(index.histogram.values()), len(reference.idf))
        for query in ("all", "rare", "all rare rare", "t2 t4", "missing", ""):
            tokens = query.split()
            scores = reference.get_scores(tokens)
            expected = {r["chunk_id"]: s for r, s, terms in zip(rows, scores, corpus)
                        if set(tokens).intersection(terms)}
            actual = index.scores(tokens)
            self.assertEqual(actual.keys(), expected.keys())
            for cid, score in expected.items():
                self.assertAlmostEqual(actual[cid], score, places=10)
            top = sorted(expected, key=expected.get, reverse=True)[:5]
            self.assertEqual([(r["chunk_id"], r["score"], r["rank"]) for r in index.search(tokens, 5)],
                             [(cid, round(float(expected[cid]), 4), i) for i, cid in enumerate(top, 1)])

    def test_population_changes_and_heap(self):
        rng = Random(18)
        rows = [row(i, "all " + ("rare " if i % 19 == 0 else "") +
                    " ".join("t" + str(rng.randrange(25)) for _ in range(i % 8))) for i in range(110)]
        idx = BM25Index.build(rows, str.split)
        self.compare(idx, rows)
        fresh = [row(-2, "all rare", 3), row(-1, "all t4 t4", 3)]
        idx.publish([3], BM25Index.build(fresh, str.split), 1, append=True)
        rows = [r for r in rows if r["document_id"] != 3] + fresh
        self.compare(idx, rows)
        idx.publish([3, 4], BM25Index(), 2)
        self.compare(idx, [r for r in rows if r["document_id"] not in (3, 4)])
        idx.publish(list(idx.documents), BM25Index(), 3)
        self.assertFalse(idx.histogram or idx.postings or idx.search(["all"], 5))

    def test_ties_zero_negative_and_empty(self):
        idx = BM25Index.build([row(2, "x"), row(1, "y"), row(3, "")], str.split)
        self.assertEqual(idx.search(["x"], 5)[0]["score"], 0)
        idx.publish([1], BM25Index.build([row(1, "x")], str.split), 1, append=True)
        hits = idx.search(["x"], 5)
        self.assertEqual([r["chunk_id"] for r in hits], [2, 1])
        self.assertLess(hits[0]["score"], 0)
        idx.publish([4], BM25Index.build([row(4, "x")], str.split), 2)
        self.assertEqual([r["chunk_id"] for r in idx.search(["x"], 5)], [1, 2, 4])

    def test_dense_matches_sparse_with_reused_slots(self):
        rng = Random(60)
        rows = [row(UUID(int=i), "all " + ("rare " if i % 31 == 0 else "") +
                    " ".join(rng.choices(["t2", "t4", "other"], k=i % 7)))
                for i in range(900)]
        idx = BM25Index.build(rows, str.split)
        self.compare(idx, rows)
        removed = [r["document_id"] for r in rows[::3]]
        idx.publish(removed, BM25Index(), 1)
        fresh = [row(UUID(int=i), "all t4 rare", "new") for i in range(1500, 1400, -1)]
        idx.publish(["new"], BM25Index.build(fresh, str.split), 2, append=True)
        self.assertEqual(len(idx.ids), 900)
        self.compare(idx, [r for r in rows if r["document_id"] not in removed] + fresh)
        with patch.object(idx, "_dense_top", wraps=idx._dense_top) as dense:
            idx.search(["rare"], 5)
            dense.assert_not_called()
            idx.search(["rare", "all"], 5)
            dense.assert_called_once()
        for query in ("rare all", "t2 t4 t2 missing", "all rare rare"):
            for k in (1, 5, 100, 1000):
                tokens = query.split()
                self.assertEqual(idx._dense_top(tokens, k), idx._sparse_top(tokens, k))

    def test_dense_negative_zero_and_boundary_ties(self):
        rows = [row(i, "x z" if i < 300 else "y z") for i in reversed(range(600))]
        idx = BM25Index.build(rows, str.split)
        hits = idx.search(["x"], 500)
        self.assertEqual(len(hits), 300)
        self.assertEqual(hits[0]["score"], 0)
        self.assertEqual([r["chunk_id"] for r in idx.search(["x"], 5)], list(range(5)))
        idx.publish(range(301, 600), BM25Index(), 1)
        self.assertLess(idx.search(["x"], 5)[0]["score"], 0)
        self.assertEqual(len(idx.search(["x"], 500)), 300)
        idx.publish([0], BM25Index.build([row(0, "x z")], str.split), 2, append=True)
        self.assertEqual([r["chunk_id"] for r in idx.search(["x"], 5)], list(range(1, 6)))
        self.assertEqual(idx.search(["x"], 0), [])
