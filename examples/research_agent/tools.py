"""Research agent tools. All are read-only views over the controlled corpus."""

from __future__ import annotations

import re
import time
from typing import Any

from app.execution.tools import ToolSpec
from app.retrieval.pipeline import RetrievalEngine, RetrievalStrategy
from app.retrieval.text import tokenize
from research_agent.schemas import (
    ReadDocumentArgs,
    ReadDocumentOutput,
    RetrievePassagesArgs,
    RetrievePassagesOutput,
    SearchArgs,
    SearchOutput,
    VerifyCitationArgs,
    VerifyCitationOutput,
)

SEARCH_TIMEOUT_S = 5.0
SUPPORT_THRESHOLD = 0.5
_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_BRACKETED = re.compile(r"^\[\s*([^\[\]\s]+)\s*\]$")


def canonical_passage_id(raw: str) -> tuple[str, bool]:
    """Canonicalise a cited passage id. Only surrounding whitespace and ONE enclosing pair of square
    brackets (the format the prompt uses to display ids, which models sometimes copy) are removed.
    Returns (id, format_issue). Anything else is left untouched and will fail verification."""
    s = raw.strip()
    m = _BRACKETED.match(s)
    return (m.group(1), True) if m else (s, s != raw)


def lexical_support(claim: str, passage_text: str) -> tuple[float, list[str], list[str]]:
    """Deterministic support heuristic: content-word overlap plus exact number matching.

    Returns (score, matched_terms, numbers in the claim that do not appear in the passage).
    This checks that a citation is *plausibly* about the claim; it is not semantic entailment.
    """
    claim_terms = set(tokenize(claim))
    passage_terms = set(tokenize(passage_text))
    if not claim_terms:
        return 0.0, [], []
    matched = sorted(claim_terms & passage_terms)
    passage_numbers = {n.replace(",", "") for n in _NUM.findall(passage_text)}
    missing = sorted({n.replace(",", "") for n in _NUM.findall(claim)} - passage_numbers)
    return round(len(matched) / len(claim_terms), 3), matched, missing


class ResearchTools:
    """Binds tool functions to one execution (engine, strategy, run evidence, faults)."""

    def __init__(self, engine: RetrievalEngine, strategy: RetrievalStrategy, candidate_k: int,
                 tracer: Any, faults: Any) -> None:
        self.engine = engine
        self.strategy = strategy
        self.candidate_k = candidate_k
        self.tracer = tracer
        self.faults = faults
        self.retrieved_ids: set[str] = set()
        self.search_calls = 0

    # -- tool functions --------------------------------------------------------
    def search_documents(self, args: SearchArgs) -> dict[str, Any]:
        self.search_calls += 1
        if self.faults.delay_search(self.search_calls):
            time.sleep(SEARCH_TIMEOUT_S + 1.5)
        exclude = self.faults.stale_index_exclusions(self.engine, args.query)
        result = self.engine.search(args.query, self.strategy, top_k=args.top_k, candidate_k=self.candidate_k,
                                    tracer=self.tracer, exclude_doc_ids=exclude or None)
        hits = []
        for h in result.hits:
            p = self.engine.corpus.get_passage(h.passage_id)
            assert p is not None
            self.retrieved_ids.add(p.passage_id)
            hits.append({"passage_id": p.passage_id, "doc_id": p.doc_id, "doc_title": p.doc_title,
                         "heading": p.heading, "rank": h.rank, "score": h.score, "snippet": p.text[:160]})
        return {"query": args.query, "strategy": self.strategy.value, "results": hits,
                "latency_ms": result.total_latency_ms, "stage_latency_ms": result.stage_latency_ms}

    def retrieve_passages(self, args: RetrievePassagesArgs) -> dict[str, Any]:
        found, missing = [], []
        for pid in args.passage_ids:
            p = self.engine.corpus.get_passage(pid)
            if p is None:
                missing.append(pid)
                continue
            found.append({"passage_id": p.passage_id, "doc_id": p.doc_id, "doc_title": p.doc_title,
                          "doc_type": p.doc_type, "doc_date": p.doc_date, "heading": p.heading, "text": p.text})
        return {"passages": found, "missing": missing}

    def read_document(self, args: ReadDocumentArgs) -> dict[str, Any]:
        doc = self.engine.corpus.documents.get(args.doc_id)
        if doc is None:
            raise KeyError(f"document {args.doc_id!r} does not exist")
        for p in doc.passages:
            self.retrieved_ids.add(p.passage_id)
        return {"doc_id": doc.doc_id, "title": doc.title, "doc_type": doc.doc_type, "date": doc.date,
                "source": doc.source,
                "sections": [{"passage_id": p.passage_id, "heading": p.heading} for p in doc.passages]}

    def verify_citation(self, args: VerifyCitationArgs) -> dict[str, Any]:
        pid, format_issue = canonical_passage_id(args.passage_id)
        extra = {"raw_passage_id": args.passage_id, "format_issue": format_issue}
        p = self.engine.corpus.get_passage(pid)
        if p is None:
            return {"passage_id": pid, "exists": False, "retrieved_in_run": False, "support_score": 0.0,
                    "supported": False, "matched_terms": [], "missing_numbers": [], **extra}
        score, matched, missing = lexical_support(args.claim, f"{p.heading}. {p.text}")
        retrieved = pid in self.retrieved_ids
        return {"passage_id": pid, "exists": True, "retrieved_in_run": retrieved,
                "support_score": score, "supported": retrieved and score >= SUPPORT_THRESHOLD and not missing,
                "matched_terms": matched[:20], "missing_numbers": missing, **extra}

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec("search_documents", "Search the corpus and return ranked passages.", SearchArgs,
                     SearchOutput, self.search_documents, timeout_s=SEARCH_TIMEOUT_S),
            ToolSpec("retrieve_passages", "Fetch full passage text by passage ID.", RetrievePassagesArgs,
                     RetrievePassagesOutput, self.retrieve_passages, timeout_s=2.0),
            ToolSpec("read_document", "Read a document's metadata and section list.", ReadDocumentArgs,
                     ReadDocumentOutput, self.read_document, timeout_s=2.0),
            ToolSpec("verify_citation", "Deterministically check a citation against the corpus.",
                     VerifyCitationArgs, VerifyCitationOutput, self.verify_citation, timeout_s=2.0),
        ]
