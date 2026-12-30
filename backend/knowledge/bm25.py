"""Per-knowledge-base BM25Okapi postings. The service lock protects publication."""
from array import array
from collections import Counter, defaultdict
from heapq import nsmallest
from math import fsum, log

import numpy as np


class BM25Index:
    def __init__(self, version=0):
        self.version = version
        self.rows = {}
        self.forward = {}
        self.documents = defaultdict(list)
        self.postings = {}
        self.histogram = Counter()
        self.total_length = 0
        # One stable integer per live chunk. Reuse holes without renumbering
        # unrelated postings or changing the external chunk IDs.
        self.slots = {}
        self.ids = []
        self.free = []
        self.lengths = array("d")
        self.negative_idf = 0.0
        self.tail = {}
        self._masks = {}

    def visibility_mask(self, docs, key):
        # IDs and slots are specific to this library and generation.
        key = (key, self.version, frozenset(docs))
        if key not in self._masks:
            mask = np.zeros(len(self.ids), dtype=bool)
            for did in docs:
                for cid in self.documents.get(did, ()):
                    mask[self.slots[cid]] = True
            mask.flags.writeable = False
            if len(self._masks) >= 8:
                self._masks.pop(next(iter(self._masks)))
            self._masks[key] = mask
        return self._masks[key]

    def _move(self, before, after):
        if before:
            self.histogram[before] -= 1
            if not self.histogram[before]:
                del self.histogram[before]
        if after:
            self.histogram[after] += 1

    def _insert(self, row, counts, length, *, bulk=False):
        cid = row["chunk_id"]
        self.rows[cid] = row
        self.documents[row["document_id"]].append(cid)
        self.forward[cid] = counts
        if self.free:
            slot = self.free.pop()
            self.ids[slot] = cid
            self.lengths[slot] = length
        else:
            slot = len(self.ids)
            self.ids.append(cid)
            self.lengths.append(length)
        self.slots[cid] = slot
        self.total_length += length
        for term, freq in counts.items():
            hits = self.postings.setdefault(term, {})
            if not bulk:
                self._move(len(hits), len(hits) + 1)
            hits[slot] = freq

    def _idf(self, df):
        return log(len(self.rows) - df + 0.5) - log(df + 0.5)

    def _refresh(self):
        # Recompute even when only N changed. Each bin shares the same raw IDF.
        total = fsum(n * self._idf(df) for df, n in self.histogram.items())
        self.negative_idf = 0.25 * total / max(1, len(self.postings))

    @classmethod
    def build(cls, rows, tokenize, *, read_counts=None):
        index = cls()
        for row in rows:
            text = row.get("retrieval_text") or "\n".join([*row["heading_path"], row["content"]])
            counts = read_counts(row, text) if read_counts else Counter(tokenize(text))
            if counts:
                index._insert(row, counts, sum(counts.values()), bulk=True)
        index.histogram = Counter(map(len, index.postings.values()))
        index._refresh()
        return index

    def publish(self, document_ids, delta, version, append=False):
        self._masks.clear()
        # Only mutate affected entries behind the lock. Discard this cache on any error.
        for did in document_ids:
            for cid in self.documents.pop(did, ()):
                del self.rows[cid]
                slot = self.slots.pop(cid)
                self.total_length -= int(self.lengths[slot])
                self.ids[slot] = None
                self.free.append(slot)
                for term in self.forward.pop(cid):
                    hits = self.postings[term]
                    del hits[slot]
                    self._move(len(hits) + 1, len(hits))
                    if not hits:
                        del self.postings[term]
        for cid, row in delta.rows.items():
            self._insert(row, delta.forward[cid], int(delta.lengths[delta.slots[cid]]))
        # Legacy update ranked existing UUIDs first, then the new children in source order.
        self.tail = {cid: i for i, cid in enumerate(delta.rows)} if append else {}
        if not self.rows:
            self.ids.clear()
            self.free.clear()
            self.lengths = array("d")
        self._refresh()
        self.version = version

    def _weight(self, hits):
        idf = self._idf(len(hits))
        return self.negative_idf if idf < 0 else idf

    def scores(self, tokens, mask=None):
        if not self.rows:
            return {}
        avg = self.total_length / len(self.rows)
        scores = {}
        lengths = self.lengths
        for term in tokens:
            hits = self.postings.get(term)
            if not hits:
                continue
            idf = self._weight(hits)
            if mask is not None:
                hits = {slot:freq for slot,freq in hits.items() if mask[slot]}
                if not hits:
                    continue
            # Avoid a redundant hash lookup for every hit of the first query term.
            if not scores:
                scores = {self.ids[slot]: idf * (freq * 2.5 / (freq + 1.5 * (0.25 + 0.75 * lengths[slot] / avg)))
                          for slot, freq in hits.items()}
            else:
                for slot, freq in hits.items():
                    cid = self.ids[slot]
                    norm = 1.5 * (0.25 + 0.75 * lengths[slot] / avg)
                    scores[cid] = scores.get(cid, 0.0) + idf * (freq * 2.5 / (freq + norm))
        return scores

    def rank_key(self, item):
        cid, score = item
        return (-score, 1, self.tail[cid]) if self.tail and cid in self.tail else (-score, 0, cid)

    def _tie_key(self, slot):
        return self.rank_key((self.ids[slot], 0))

    def _dense_top(self, tokens, k, mask=None):
        # Score in query order, including duplicate terms. Only posting hits
        # participate, even when the score at the cutoff is zero or negative.
        size = len(self.ids)
        avg = self.total_length / len(self.rows)
        lengths = np.frombuffer(self.lengths, dtype=np.float64)
        scores = np.zeros(size, dtype=np.float64)
        matched = np.zeros(size, dtype=bool)
        for term in tokens:
            hits = self.postings.get(term)
            if not hits:
                continue
            slots = np.fromiter(hits, dtype=np.intp, count=len(hits))
            freq = np.fromiter(hits.values(), dtype=np.float64, count=len(hits))
            if mask is not None:
                visible = mask[slots]
                slots, freq = slots[visible], freq[visible]
            norm = 1.5 * (0.25 + 0.75 * lengths[slots] / avg)
            scores[slots] += self._weight(hits) * (freq * 2.5 / (freq + norm))
            matched[slots] = True

        scores[~matched] = -np.inf
        if k >= np.count_nonzero(matched):
            selected = np.flatnonzero(matched).tolist()
        else:
            cutoff = np.partition(scores, -k)[-k]
            selected = np.flatnonzero(scores > cutoff).tolist()
            # Partition is unstable. Resolve all boundary ties by legacy order.
            tied = np.flatnonzero(scores == cutoff).tolist()
            tie_key = self._tie_key if self.tail else self.ids.__getitem__
            selected.extend(nsmallest(k - len(selected), tied, key=tie_key))
        return sorted(((self.ids[i], float(scores[i])) for i in selected), key=self.rank_key)

    def _sparse_top(self, tokens, k, mask=None):
        scores = self.scores(tokens, mask)
        if len(scores) > max(64, 4 * k):
            return nsmallest(k, scores.items(), key=self.rank_key)
        return sorted(scores.items(), key=self.rank_key)[:k]

    def search(self, tokens, k, mask=None):
        if k <= 0 or not self.rows:
            return []
        # Bound temporary array space relative to actual posting work.
        threshold = max(256, (len(self.ids) + 15) // 16)
        if any(len(self.postings.get(term, ())) >= threshold for term in tokens):
            ranked = self._dense_top(tokens, k, mask)
        else:
            ranked = self._sparse_top(tokens, k, mask)
        return [{**self.rows[cid], "rank": rank, "score": round(score, 4)}
                for rank, (cid, score) in enumerate(ranked, 1)]
