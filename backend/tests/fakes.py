"""Deterministic test doubles. ScriptedProvider is a *mock* LLM: tests using it verify
orchestration, tracing, persistence and evaluation logic - not model quality."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from app.llm.provider import LLMResult

Responder = Callable[[list[dict[str, str]], dict[str, Any] | None], str]


class ScriptedProvider:
    name = "scripted"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.overrides: dict[str, list[str]] = {}  # schema title -> queued raw responses

    def queue(self, schema_title: str, *responses: str) -> None:
        self.overrides.setdefault(schema_title, []).extend(responses)

    def list_models(self, timeout_s: float = 3.0) -> list[str]:
        return ["scripted-model"]

    def chat(self, messages: list[dict[str, str]], *, model: str, json_schema: dict[str, Any] | None = None,
             temperature: float = 0.0, timeout_s: float = 60.0, max_tokens: int = 1024, num_ctx: int = 8192,
             seed: int | None = 7) -> LLMResult:
        title = (json_schema or {}).get("title", "")
        if timeout_s < 0.1:  # mimic a real provider that cannot answer within a tiny timeout
            from app.core.errors import ProviderTimeoutError

            raise ProviderTimeoutError(f"scripted provider timed out after {timeout_s}s")
        self.calls.append({"schema": title, "messages": messages, "timeout_s": timeout_s})
        content = self.overrides[title].pop(0) if self.overrides.get(title) else self._default(title, messages)
        prompt_chars = sum(len(m["content"]) for m in messages)
        return LLMResult(content=content, model=model, provider=self.name, input_tokens=prompt_chars // 4,
                         output_tokens=len(content) // 4, latency_ms=1.0, done_reason="stop")

    @staticmethod
    def _default(title: str, messages: list[dict[str, str]]) -> str:
        user = messages[-1]["content"]
        if title == "TaskPlan":
            q = re.search(r"Question: (.+)", user)
            question = q.group(1).strip() if q else "battery"
            return json.dumps({"task_type": "factual", "search_queries": [question], "key_entities": []})
        if title == "EvidenceAssessment":
            return json.dumps({"sufficient": True, "missing_information": None, "followup_query": None})
        if title == "DraftAnswer":
            ids = re.findall(r"^\[([a-z0-9\-]+#\d+)\]", user, flags=re.M)
            texts = re.findall(r"^\[[^\]]+\] \([^)]*\)\n(.+)$", user, flags=re.M)
            if not ids:
                return json.dumps({"answer": "The passages do not contain this information.", "abstained": True,
                                   "citations": [], "uncertainty": "high", "uncertainty_reason": "no evidence",
                                   "conflicting_evidence": None})
            claim = texts[0].split(":", 1)[-1].strip()[:300] if texts else "see passage"
            answer = claim
            if "Answer every part of the question explicitly" in user or "name each listed item explicitly" in user:
                # Simulates a model that follows the completeness instruction: it covers every passage.
                answer = " ".join(t.split(":", 1)[-1].strip() for t in texts[:4])[:2900]
            return json.dumps({"answer": answer, "abstained": False,
                               "citations": [{"passage_id": ids[0], "claim": claim}], "uncertainty": "low",
                               "uncertainty_reason": "", "conflicting_evidence": None})
        if title == "LLMDiagnosis":
            spans = re.findall(r'"span_id": "([0-9a-f]{16})"', user)
            return json.dumps({"summary": "Scripted hypothesis.", "hypotheses": [{
                "category": "incorrect_answer", "hypothesis": "The synthesizer misread the evidence.",
                "supporting_span_ids": [*spans[:1], "deadbeefdeadbeef"], "supporting_evidence": "scripted",
                "confidence": 0.99, "alternative_explanations": ["acceptance criteria too strict"],
                "verification_step": "re-run with prompt v2", "remediation": "tighten prompt"}]})
        return "{}"
