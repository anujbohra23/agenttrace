"""Okapi BM25 (Robertson/Sparck Jones) implemented directly for transparency and testability.

score(q, d) = sum_t IDF(t) * tf(t,d) * (k1 + 1) / (tf(t,d) + k1 * (1 - b + b * |d| / avgdl))
IDF(t)     = ln(1 + (N - df(t) + 0.5) / (df(t) + 0.5))      (non-negative variant)
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from app.retrieval.text import tokenize


class BM25Index:
    def __init__(self, ids: Sequence[str], texts: Sequence[str], k1: float = 1.5, b: float = 0.75) -> None:
        if len(ids) != len(texts):
            raise ValueError("ids and texts must have equal length")
        self.ids = list(ids)
        self.k1 = k1
        self.b = b
        self.doc_tfs: list[Counter[str]] = [Counter(tokenize(t)) for t in texts]
        self.doc_lens = [sum(tf.values()) for tf in self.doc_tfs]
        self.n = len(self.ids)
        self.avgdl = (sum(self.doc_lens) / self.n) if self.n else 0.0
        df: Counter[str] = Counter()
        for tf in self.doc_tfs:
            df.update(tf.keys())
        self.idf = {t: math.log(1 + (self.n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query: str) -> list[float]:
        q_terms = tokenize(query)
        scores = [0.0] * self.n
        for term in set(q_terms):
            idf = self.idf.get(term)
            if idf is None:
                continue
            qtf = q_terms.count(term)
            for i, tf in enumerate(self.doc_tfs):
                f = tf.get(term)
                if not f:
                    continue
                norm = self.k1 * (1 - self.b + self.b * self.doc_lens[i] / self.avgdl)
                scores[i] += qtf * idf * f * (self.k1 + 1) / (f + norm)
        return scores

    def search(self, query: str, k: int, allowed: set[str] | None = None) -> list[tuple[str, float]]:
        scored = [
            (pid, s) for pid, s in zip(self.ids, self.score(query), strict=True)
            if s > 0 and (allowed is None or pid in allowed)
        ]
        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored[:k]
