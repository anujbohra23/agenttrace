"""Information-retrieval metrics over a ranked list and graded relevance judgements.

Conventions (documented in docs/EVALUATION.md):
* ``ranking`` is a list of item IDs, best first; duplicates after the first occurrence are ignored.
* ``relevance`` maps item ID -> grade (>0 means relevant). Items not listed have grade 0.
* Recall@K    = |relevant in top K| / |relevant|
* Precision@K = |relevant in top K| / K            (K, not len(ranking): short lists are penalised)
* MRR@K       = 1 / rank of first relevant item within top K, else 0
* NDCG@K      = DCG@K / IDCG@K, gain = 2^grade - 1, discount = log2(rank + 1)
All metrics are undefined (``None``) when there are no relevant items.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence


def _dedupe(ranking: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for r in ranking:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def _check(k: int) -> None:
    if k <= 0:
        raise ValueError("k must be positive")


def recall_at_k(ranking: Sequence[str], relevance: Mapping[str, float], k: int) -> float | None:
    _check(k)
    rel = {d for d, g in relevance.items() if g > 0}
    if not rel:
        return None
    return len(rel & set(_dedupe(ranking)[:k])) / len(rel)


def precision_at_k(ranking: Sequence[str], relevance: Mapping[str, float], k: int) -> float | None:
    _check(k)
    rel = {d for d, g in relevance.items() if g > 0}
    if not rel:
        return None
    return len(rel & set(_dedupe(ranking)[:k])) / k


def mrr_at_k(ranking: Sequence[str], relevance: Mapping[str, float], k: int) -> float | None:
    _check(k)
    if not any(g > 0 for g in relevance.values()):
        return None
    for i, d in enumerate(_dedupe(ranking)[:k], start=1):
        if relevance.get(d, 0) > 0:
            return 1.0 / i
    return 0.0


def dcg(gains: Sequence[float]) -> float:
    return sum((2**g - 1) / math.log2(i + 1) for i, g in enumerate(gains, start=1))


def ndcg_at_k(ranking: Sequence[str], relevance: Mapping[str, float], k: int) -> float | None:
    _check(k)
    ideal = sorted((g for g in relevance.values() if g > 0), reverse=True)[:k]
    if not ideal:
        return None
    actual = [relevance.get(d, 0.0) for d in _dedupe(ranking)[:k]]
    return dcg(actual) / dcg(ideal)


def hit_at_k(ranking: Sequence[str], relevance: Mapping[str, float], k: int, min_grade: float = 1) -> bool | None:
    _check(k)
    if not any(g >= min_grade for g in relevance.values()):
        return None
    return any(relevance.get(d, 0) >= min_grade for d in _dedupe(ranking)[:k])


def all_metrics(ranking: Sequence[str], relevance: Mapping[str, float], ks: Sequence[int] = (1, 3, 5, 10)
                ) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for k in ks:
        out[f"recall@{k}"] = recall_at_k(ranking, relevance, k)
        out[f"precision@{k}"] = precision_at_k(ranking, relevance, k)
        out[f"mrr@{k}"] = mrr_at_k(ranking, relevance, k)
        out[f"ndcg@{k}"] = ndcg_at_k(ranking, relevance, k)
    return out


def doc_level(ranking: Sequence[str], relevance: Mapping[str, float]) -> tuple[list[str], dict[str, float]]:
    """Project passage-level ranking/judgements to document level (max grade per document)."""
    docs = _dedupe([p.split("#", 1)[0] for p in ranking])
    rel: dict[str, float] = {}
    for p, g in relevance.items():
        d = p.split("#", 1)[0]
        rel[d] = max(rel.get(d, 0.0), g)
    return docs, rel
