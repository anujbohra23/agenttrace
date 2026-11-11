"""Unit tests: IR metrics, answer correctness, statistics - checked against hand calculations."""

from __future__ import annotations

import math

import pytest

from app.evaluation.correctness import Correctness, judge_answer, normalize
from app.evaluation.ir_metrics import (
    all_metrics,
    doc_level,
    hit_at_k,
    mrr_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)
from app.evaluation.stats import paired_bootstrap_ci, percentile, sign_test_p
from app.retrieval.bm25 import BM25Index
from app.retrieval.fusion import reciprocal_rank_fusion

REL = {"a": 2, "b": 1, "c": 1}


def test_recall_precision_mrr() -> None:
    ranking = ["x", "b", "y", "a", "z"]
    assert recall_at_k(ranking, REL, 3) == pytest.approx(1 / 3)
    assert recall_at_k(ranking, REL, 5) == pytest.approx(2 / 3)
    assert precision_at_k(ranking, REL, 5) == pytest.approx(2 / 5)
    assert precision_at_k(["b"], REL, 5) == pytest.approx(1 / 5)  # short lists are penalised
    assert mrr_at_k(ranking, REL, 5) == pytest.approx(1 / 2)
    assert mrr_at_k(ranking, REL, 1) == 0.0


def test_ndcg_matches_hand_calculation() -> None:
    ranking = ["b", "x", "a"]
    dcg = (2**1 - 1) / math.log2(2) + 0 + (2**2 - 1) / math.log2(4)
    idcg = (2**2 - 1) / math.log2(2) + (2**1 - 1) / math.log2(3) + (2**1 - 1) / math.log2(4)
    assert ndcg_at_k(ranking, REL, 3) == pytest.approx(dcg / idcg)
    assert ndcg_at_k(["a", "b", "c"], REL, 3) == pytest.approx(1.0)


def test_metrics_undefined_without_judgements_and_duplicates_ignored() -> None:
    assert recall_at_k(["a"], {}, 5) is None
    assert ndcg_at_k(["a"], {}, 5) is None
    assert hit_at_k(["a"], {"a": 1}, 5, min_grade=2) is None
    assert recall_at_k(["b", "b", "b"], REL, 3) == pytest.approx(1 / 3)
    with pytest.raises(ValueError):
        recall_at_k(["a"], REL, 0)
    assert set(all_metrics(["a"], REL, ks=(1,))) == {"recall@1", "precision@1", "mrr@1", "ndcg@1"}


def test_doc_level_projection() -> None:
    docs, rel = doc_level(["d1#2", "d1#3", "d2#1"], {"d1#1": 2, "d2#1": 1})
    assert docs == ["d1", "d2"] and rel == {"d1": 2, "d2": 1}


def test_normalize() -> None:
    assert normalize("€212,000 and seven votes to two, 71% (24MWh)") == "eur 212000 and 7 votes to 2, 71 percent (24 mwh)"


@pytest.mark.parametrize("answer,abstained,answerable,expected", [
    ("The battery stores 24 MWh.", False, True, Correctness.CORRECT),
    ("It is about 30 MWh.", False, True, Correctness.INCORRECT),
    ("The passages do not contain this information.", True, True, Correctness.FALSE_ABSTENTION),
    ("The documents do not mention 2025 figures.", False, False, Correctness.CORRECT_ABSTENTION),
    ("It was 80 percent.", False, False, Correctness.MISSED_ABSTENTION),
    (None, None, True, Correctness.NOT_EVALUABLE),
])
def test_judge_answer(answer, abstained, answerable, expected) -> None:
    res = judge_answer(answer, abstained, answerable=answerable, acceptance={"must_include": [["24 mwh"]]})
    assert res.label == expected


def test_judge_partial_and_forbidden() -> None:
    acc = {"must_include": [["2.4"], ["30 percent"]], "must_not_include": ["grid-forming disabled"]}
    assert judge_answer("Firmware 2.4 was installed.", False, answerable=True, acceptance=acc).label == Correctness.PARTIAL
    bad = judge_answer("2.4 and 30% but grid-forming disabled", False, answerable=True, acceptance=acc)
    assert bad.label == Correctness.INCORRECT and bad.forbidden_hits


def test_stats() -> None:
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([5], 95) == 5
    assert percentile([], 50) is None
    assert percentile(list(range(1, 101)), 95) == pytest.approx(95.05)
    ci1 = paired_bootstrap_ci([0.1, 0.2, -0.05, 0.3, 0.0])
    assert ci1 == paired_bootstrap_ci([0.1, 0.2, -0.05, 0.3, 0.0])  # reproducible
    assert ci1 is not None and ci1[0] <= ci1[1]
    assert paired_bootstrap_ci([1.0]) is None
    assert sign_test_p(0, 0) is None
    assert sign_test_p(5, 5) == 1.0
    assert sign_test_p(10, 0) == pytest.approx(2 / 1024)


def test_bm25_formula_and_ranking() -> None:
    idx = BM25Index(["d1", "d2", "d3"], ["battery battery storage", "wind turbine", "battery fire"])
    scores = idx.score("battery")
    assert scores[1] == 0.0
    assert scores[0] > scores[2] > 0  # higher tf ranks higher
    n, df = 3, 2
    idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
    avgdl = (3 + 2 + 2) / 3
    tf, dl = 1, 2
    expected = idf * tf * 2.5 / (tf + 1.5 * (1 - 0.75 + 0.75 * dl / avgdl))
    assert scores[2] == pytest.approx(expected)
    assert [d for d, _ in idx.search("battery", 5)] == ["d1", "d3"]
    assert idx.search("battery", 5, allowed={"d3"})[0][0] == "d3"


def test_rrf() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "c", "d"]], k=60)
    scores = dict(fused)
    assert fused[0][0] == "b"
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["d"] == pytest.approx(1 / 63)
    assert reciprocal_rank_fusion([["a", "a"]])[0][1] == pytest.approx(1 / 61)
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["a"]], k=0)
