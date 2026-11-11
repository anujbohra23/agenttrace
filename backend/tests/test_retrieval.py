"""Retrieval tests: corpus integrity (unit) and all four strategies with real models (ml)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.config import get_settings
from app.evaluation.datasets import load_dataset_file
from app.instrumentation.tracer import MemorySink, Tracer
from app.instrumentation.types import TraceRecord
from app.retrieval.corpus import load_corpus, parse_document
from app.retrieval.pipeline import RetrievalEngine, RetrievalStrategy


@pytest.fixture(scope="module")
def corpus():
    return load_corpus(get_settings().corpus_dir)


def test_corpus_ids_are_stable_and_unique(corpus) -> None:
    assert len(corpus.documents) == 18 and len(corpus.passages) == 75
    ids = [p.passage_id for p in corpus.passages]
    assert len(ids) == len(set(ids))
    assert corpus.get_passage("bess-spec#1").heading == "Ratings"
    assert load_corpus(get_settings().corpus_dir).content_hash == corpus.content_hash


def test_parse_document_front_matter() -> None:
    doc = parse_document("---\nid: d\ntitle: T\n---\n## A\none\n\n## B\ntwo  words\n", "fallback")
    assert [p.passage_id for p in doc.passages] == ["d#1", "d#2"] and doc.passages[1].text == "two words"


def test_dataset_references_exist(corpus) -> None:
    for path in get_settings().datasets_dir.glob("*.json"):
        ds, h = load_dataset_file(path, corpus)
        assert len(h) == 64 and ds.cases
        # questions must not leak expected answers into the agent prompt (they are separate fields)
        for c in ds.cases:
            assert c.expected_answer is None or c.expected_answer not in c.question


def test_bm25_lexical_search_and_exclusion(corpus) -> None:
    engine = RetrievalEngine(corpus, "unused", "unused")
    res = engine.search("turbine T4 gearbox lubrication pump", RetrievalStrategy.BM25, top_k=3)
    assert res.hits[0].doc_id == "incident-t4-gearbox"
    res2 = engine.search("turbine T4 gearbox lubrication pump", RetrievalStrategy.BM25, top_k=3,
                         exclude_doc_ids={"incident-t4-gearbox"})
    assert all(h.doc_id != "incident-t4-gearbox" for h in res2.hits)


@pytest.mark.ml
@pytest.mark.parametrize("strategy", list(RetrievalStrategy))
def test_all_strategies_with_real_models(corpus, strategy) -> None:
    s = get_settings()
    engine = RetrievalEngine(corpus, s.embedding_model, s.reranker_model, cache_dir=s.cache_dir / "embeddings")
    sink = MemorySink()
    tracer = Tracer(TraceRecord(trace_id="e" * 32, agent_id="t", agent_version="1", name="t",
                                started_at=datetime.now(UTC)), sink)
    res = engine.search("Why could the battery not black-start the grid after the storm?", strategy, top_k=5,
                        tracer=tracer)
    assert len(res.hits) == 5 and [h.rank for h in res.hits] == [1, 2, 3, 4, 5]
    assert any(h.doc_id == "outage-postmortem-2025" for h in res.hits)
    names = {sp.name for sp in sink.spans.values()}
    expected = {RetrievalStrategy.BM25: {"retrieval.bm25"}, RetrievalStrategy.DENSE: {"retrieval.dense"},
                RetrievalStrategy.HYBRID: {"retrieval.bm25", "retrieval.dense", "retrieval.rrf_fusion"},
                RetrievalStrategy.HYBRID_RERANK: {"retrieval.bm25", "retrieval.dense", "retrieval.rrf_fusion",
                                                  "retrieval.cross_encoder_rerank"}}[strategy]
    assert names == expected and set(res.stage_latency_ms) == {n.split(".", 1)[1] for n in expected}
