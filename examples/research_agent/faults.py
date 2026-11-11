"""Deterministic synthetic failure injection for the research agent.

Each fault perturbs one real mechanism (tool timeout, schema validation, budget, provider
HTTP) instead of fabricating an error record, so failures flow through the same tracing,
evaluation and diagnosis code paths as organic failures. Traces carry ``synthetic_fault``.
"""

from __future__ import annotations

from typing import Any

import httpx

from research_agent.config import FaultType


class FaultInjector:
    def __init__(self, fault: FaultType | None) -> None:
        self.fault = fault
        self.activations: list[dict[str, Any]] = []

    def _activated(self, what: str, **info: Any) -> None:
        self.activations.append({"fault": self.fault.value if self.fault else None, "what": what, **info})

    # -- tool hooks -----------------------------------------------------------------
    def before_tool(self, name: str, args: dict[str, Any]) -> None:
        return None

    def after_tool(self, name: str, output: dict[str, Any]) -> dict[str, Any]:
        if self.fault == FaultType.MALFORMED_TOOL_RESPONSE and name == "retrieve_passages":
            self._activated("stripped text/doc_id from retrieve_passages records")
            return {"passages": [{"passage_id": p["passage_id"], "heading": p["heading"]}
                                 for p in output.get("passages", [])], "missing": output.get("missing", [])}
        return output

    def delay_search(self, call_number: int) -> bool:
        if self.fault == FaultType.TOOL_TIMEOUT and call_number == 1:
            self._activated("delayed first search_documents call past its timeout")
            return True
        return False

    def stale_index_exclusions(self, engine: Any, query: str) -> set[str]:
        if self.fault != FaultType.RETRIEVAL_MISS:
            return set()
        from app.retrieval.pipeline import RetrievalStrategy

        probe = engine.search(query, RetrievalStrategy.BM25, top_k=10)
        excluded: list[str] = []
        for h in probe.hits:
            if h.doc_id not in excluded:
                excluded.append(h.doc_id)
            if len(excluded) == 3:
                break
        self._activated("searched a stale index", excluded_docs=excluded)
        return set(excluded)

    # -- agent hooks --------------------------------------------------------------------
    def tool_budget_override(self, max_tool_calls: int) -> int:
        if self.fault == FaultType.BUDGET_EXHAUSTION:
            self._activated("tool budget reduced to 2")
            return 2
        return max_tool_calls

    def followup_override(self, max_followups: int) -> int:
        return 3 if self.fault == FaultType.REPEATED_TOOL_CALL else max_followups

    def override_assessment(self, assessment: dict[str, Any], first_query: str) -> dict[str, Any]:
        if self.fault == FaultType.REPEATED_TOOL_CALL:
            self._activated("assessor forced to repeat the first query")
            return {"sufficient": False, "missing_information": "(fault) forced repeat",
                    "followup_query": first_query}
        return assessment

    def synth_timeout(self) -> float | None:
        if self.fault == FaultType.PROVIDER_TIMEOUT:
            self._activated("synthesis timeout set to 0.05s")
            return 0.05
        return None

    def synth_transport(self) -> httpx.BaseTransport | None:
        if self.fault == FaultType.RATE_LIMIT:
            self._activated("synthesis call routed to a local HTTP 429 stub")
            return httpx.MockTransport(
                lambda req: httpx.Response(429, headers={"retry-after": "30"},
                                           json={"error": "rate limit exceeded (synthetic stub)"})
            )
        return None

    def corrupt_citations(self, citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.fault == FaultType.UNSUPPORTED_CITATION:
            claim = citations[0]["claim"] if citations else "Supporting statement."
            fake = {"passage_id": "bess-spec#7", "claim": claim}
            self._activated("appended citation to non-existent passage bess-spec#7")
            return [*citations, fake]
        return citations
