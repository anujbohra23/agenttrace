"""Retrieval pipeline: BM25 | dense | hybrid (RRF) | hybrid + cross-encoder reranking.

Each stage is wrapped in its own span when a tracer is supplied, so traces show per-stage
latency and the candidate lists each stage produced.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind
from app.retrieval.bm25 import BM25Index
from app.retrieval.corpus import Corpus, Passage
from app.retrieval.dense import DenseIndex
from app.retrieval.fusion import reciprocal_rank_fusion
from app.retrieval.models import get_cross_encoder


class RetrievalStrategy(StrEnum):
    BM25 = "bm25"
    DENSE = "dense"
    HYBRID = "hybrid"
    HYBRID_RERANK = "hybrid_rerank"


STRATEGY_LABELS = {
    RetrievalStrategy.BM25: "BM25 (lexical)",
    RetrievalStrategy.DENSE: "Dense (MiniLM embeddings)",
    RetrievalStrategy.HYBRID: "Hybrid (BM25 + dense, RRF)",
    RetrievalStrategy.HYBRID_RERANK: "Hybrid + cross-encoder rerank",
}


@dataclass
class Hit:
    passage_id: str
    doc_id: str
    rank: int
    score: float
    stage_scores: dict[str, float] = field(default_factory=dict)


@dataclass
class RetrievalResult:
    query: str
    strategy: RetrievalStrategy
    hits: list[Hit]
    stage_latency_ms: dict[str, float]
    total_latency_ms: float

    @property
    def passage_ids(self) -> list[str]:
        return [h.passage_id for h in self.hits]


def _top_preview(items: list[tuple[str, float]], n: int = 10) -> list[dict[str, Any]]:
    return [{"id": pid, "score": round(s, 4)} for pid, s in items[:n]]


class RetrievalEngine:
    """Holds the indexes for one corpus. Thread-safe for concurrent searches."""

    def __init__(self, corpus: Corpus, embedding_model: str, reranker_model: str, cache_dir: Any = None) -> None:
        self.corpus = corpus
        self.embedding_model = embedding_model
        self.reranker_model = reranker_model
        ids = [p.passage_id for p in corpus.passages]
        texts = [p.index_text for p in corpus.passages]
        self.bm25 = BM25Index(ids, texts)
        self._dense: DenseIndex | None = None
        self._dense_lock = threading.Lock()
        self._rerank_lock = threading.Lock()
        self._ids, self._texts, self._cache_dir = ids, texts, cache_dir

    @property
    def dense(self) -> DenseIndex:
        with self._dense_lock:
            if self._dense is None:
                self._dense = DenseIndex(self._ids, self._texts, self.embedding_model,
                                         self.corpus.content_hash, self._cache_dir)
            return self._dense

    def warm(self, rerank: bool = True) -> None:
        _ = self.dense
        self.dense.search("warm up", 1)  # loads the query encoder, not just cached vectors
        if rerank:
            get_cross_encoder(self.reranker_model)

    def search(self, query: str, strategy: RetrievalStrategy, *, top_k: int = 5, candidate_k: int = 20,
               rrf_k: int = 60, tracer: Tracer | None = None,
               exclude_doc_ids: set[str] | None = None) -> RetrievalResult:
        allowed = None
        if exclude_doc_ids:
            allowed = {p.passage_id for p in self.corpus.passages if p.doc_id not in exclude_doc_ids}
        t_start = time.perf_counter()
        stage_ms: dict[str, float] = {}
        stage_scores: dict[str, dict[str, float]] = {}

        def run_stage(name: str, kind: SpanKind, fn, **attrs):
            t0 = time.perf_counter()
            if tracer is None:
                out = fn()
            else:
                with tracer.span(f"retrieval.{name}", kind, input=query, attributes=attrs) as sp:
                    out = fn()
                    sp.set_output(_top_preview(out))
                    sp.set_attribute("result_count", len(out))
            stage_ms[name] = round((time.perf_counter() - t0) * 1000, 3)
            stage_scores[name] = dict(out)
            return out

        if strategy == RetrievalStrategy.BM25:
            final = run_stage("bm25", SpanKind.RETRIEVAL, lambda: self.bm25.search(query, top_k, allowed),
                              k=top_k)
        elif strategy == RetrievalStrategy.DENSE:
            final = run_stage("dense", SpanKind.RETRIEVAL, lambda: self.dense.search(query, top_k, allowed),
                              k=top_k, model=self.embedding_model)
        else:
            lex = run_stage("bm25", SpanKind.RETRIEVAL, lambda: self.bm25.search(query, candidate_k, allowed),
                            k=candidate_k)
            sem = run_stage("dense", SpanKind.RETRIEVAL,
                            lambda: self.dense.search(query, candidate_k, allowed),
                            k=candidate_k, model=self.embedding_model)
            fused = run_stage("rrf_fusion", SpanKind.RETRIEVAL,
                              lambda: reciprocal_rank_fusion([[p for p, _ in lex], [p for p, _ in sem]], k=rrf_k),
                              rrf_k=rrf_k)
            if strategy == RetrievalStrategy.HYBRID:
                final = fused[:top_k]
            else:
                pool = fused[:candidate_k]
                final = run_stage("cross_encoder_rerank", SpanKind.RERANK, lambda: self._rerank(query, pool, top_k),
                                  model=self.reranker_model, candidates=len(pool))
        hits = []
        for rank, (pid, score) in enumerate(final, start=1):
            passage = self.corpus.get_passage(pid)
            assert passage is not None
            hits.append(Hit(passage_id=pid, doc_id=passage.doc_id, rank=rank, score=round(score, 5),
                            stage_scores={s: round(v[pid], 5) for s, v in stage_scores.items() if pid in v}))
        return RetrievalResult(query=query, strategy=strategy, hits=hits, stage_latency_ms=stage_ms,
                               total_latency_ms=round((time.perf_counter() - t_start) * 1000, 3))

    def _rerank(self, query: str, pool: list[tuple[str, float]], top_k: int) -> list[tuple[str, float]]:
        if not pool:
            return []
        model = get_cross_encoder(self.reranker_model)
        passages: list[Passage] = [self.corpus.get_passage(pid) for pid, _ in pool]  # type: ignore[misc]
        pairs = [(query, p.index_text) for p in passages]
        with self._rerank_lock:
            scores = model.predict(pairs, show_progress_bar=False)
        ranked = sorted(zip([pid for pid, _ in pool], (float(s) for s in scores), strict=True),
                        key=lambda x: (-x[1], x[0]))
        return ranked[:top_k]
