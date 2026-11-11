"""Deterministic diagnosis rules for objectively recorded failures.

Rules only fire on facts present in the trace (span error categories, error details, eval
metrics). They never call a model: a recorded timeout or HTTP 429 does not need an LLM.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.core.errors import ERROR_DESCRIPTIONS, ErrorCategory
from app.diagnosis.schemas import Finding

C = ErrorCategory
Evidence = dict[str, Any]


def _spans_with(ev: Evidence, *cats: ErrorCategory) -> list[dict[str, Any]]:
    values = {c.value for c in cats}
    return [s for s in ev["failed"]["failed"] if s["error_category"] in values]


def _origin(ev: Evidence, spans: list[dict[str, Any]]) -> dict[str, Any]:
    """The span where the error originated: the recorded earliest leaf error if it is among the
    hits, otherwise the earliest hit that is not merely a parent re-raising a child's error."""
    earliest = ev["failed"].get("earliest_error") or {}
    for s in spans:
        if s["span_id"] == earliest.get("span_id"):
            return s
    parents = {s["parent_span_id"] for s in spans}
    leaves = [s for s in spans if s["span_id"] not in parents] or spans
    return min(leaves, key=lambda s: s["offset_ms"])


def _recorded(cat: ErrorCategory, rule_id: str, title: str, hypothesis: str, verification: str,
              remediation: str, severity: str = "critical", alternatives: list[str] | None = None
              ) -> Callable[[Evidence], Finding | None]:
    def rule(ev: Evidence) -> Finding | None:
        hits = _spans_with(ev, cat)
        if not hits:
            return None
        first = _origin(ev, hits)
        hits = [first, *[h for h in hits if h is not first]]
        return Finding(
            category=cat, title=title, rule_id=rule_id, method="deterministic", severity=severity,
            confidence=0.95,
            observed=f"Span '{first['name']}' failed at +{first['offset_ms']:.0f} ms with category "
                     f"'{cat.value}': {first['error_message'] or ERROR_DESCRIPTIONS[cat]}",
            hypothesis=hypothesis,
            evidence_span_ids=[h["span_id"] for h in hits][:6],
            evidence=[f"{h['name']}: {h['error_message']}" for h in hits][:4],
            alternatives=alternatives or [], verification=verification, remediation=remediation,
        )
    return rule


RECORDED_RULES = [
    _recorded(C.PROVIDER_TIMEOUT, "R01_provider_timeout", "Model provider timeout",
              "The model call exceeded its configured timeout, so the agent could not produce an answer.",
              "Re-run the same input with the default timeout and check `ollama ps` for model load / queueing.",
              "Raise the LLM timeout for this node, use a smaller model, or reduce prompt size.",
              alternatives=["The Ollama server was busy with another request (requests are serialised).",
                            "The model was cold-loading into memory."]),
    _recorded(C.RATE_LIMITED, "R02_rate_limited", "Provider rate limit (HTTP 429)",
              "The provider rejected the request with HTTP 429.",
              "Inspect the response headers (retry-after) and retry after the window.",
              "Add bounded retry with backoff honouring retry-after, or lower request concurrency."),
    _recorded(C.PROVIDER_CONNECTION, "R03_provider_connection", "Model provider unreachable",
              "The agent could not open a connection to the model provider.",
              "Check the readiness endpoint and that `ollama serve` is running.",
              "Start the provider; consider failing fast at execution start using the readiness check."),
    _recorded(C.PROVIDER_ERROR, "R04_provider_error", "Model provider error response",
              "The provider returned an error status (e.g. model runner crash or unknown model).",
              "Check the provider logs around the span's timestamp.",
              "Verify the model name; reduce schema/grammar complexity; restart the provider."),
    _recorded(C.TOOL_TIMEOUT, "R05_tool_timeout", "Tool timeout",
              "A tool call did not finish within its time limit and the execution was aborted.",
              "Re-run the tool with the same arguments in isolation and measure its latency.",
              "Investigate the slow dependency; allow a bounded retry or degrade gracefully to a cached index.",
              alternatives=["Index warm-up (first dense search loads the embedding model)."]),
    _recorded(C.TOOL_ARGUMENT_VALIDATION, "R06_tool_args", "Invalid tool arguments", 
              "The agent produced tool arguments that violate the tool's schema.",
              "Inspect the tool span input and the validation errors in its details.",
              "Constrain argument generation (schema in prompt / structured output) or sanitise before calling.",
              severity="high"),
    _recorded(C.SCHEMA_VALIDATION, "R08_schema", "Structured output failed validation",
              "The model's JSON did not satisfy the required schema (after the bounded retry).",
              "Replay the prompt and inspect the raw output in the LLM span preview.",
              "Simplify the schema, add an example, or use a model with stronger JSON adherence.",
              severity="high"),
    _recorded(C.INVALID_MODEL_OUTPUT, "R09_invalid_output", "Unparseable model output",
              "The model returned text that is not valid JSON.",
              "Check whether the output was truncated (done_reason=length) in the LLM span.",
              "Raise max output tokens or enforce JSON mode.", severity="high"),
    _recorded(C.STEP_BUDGET_EXHAUSTED, "R10_budget", "Execution budget exhausted",
              "The agent consumed its step/tool/LLM-call budget before finishing.",
              "Compare the number of tool calls against a successful trace for the same question.",
              "Raise the budget only if the extra calls are productive; otherwise reduce planned searches.",
              alternatives=["The budget is configured too low for multi-part questions.",
                            "The agent is looping without making progress."]),
    _recorded(C.REPEATED_LOOP, "R11_loop", "Repeated identical tool calls (loop)",
              "The agent issued the same tool call repeatedly without new information and was stopped.",
              "Inspect the assessment outputs preceding each repeated call.",
              "Feed previous queries back to the assessor and reject duplicate follow-up queries."),
    _recorded(C.CONTEXT_EXHAUSTION, "R12_context", "Context window exhausted",
              "The prompt filled the model context window, so input was truncated or rejected.",
              "Check prompt token counts against num_ctx in the LLM span.",
              "Pass fewer/shorter passages or raise num_ctx."),
    _recorded(C.UNSUPPORTED_ANSWER, "R14_unsupported", "Answer not supported by citations",
              "None of the answer's citations passed the deterministic support check.",
              "Read the cited passages next to each claim.",
              "Require at least one supported citation per claim; abstain otherwise.", severity="high"),
    _recorded(C.INTERRUPTED, "R15_interrupted", "Execution interrupted",
              "The worker stopped while this execution was running (e.g. process restart).",
              "Check worker logs and the job table for an expired lease.",
              "Re-run the execution; the partial trace is retained for inspection.", severity="medium"),
]


def malformed_tool_rule(ev: Evidence) -> Finding | None:
    hits = [t for t in ev["tools"]["errors"] if (t.get("details") or {}).get("malformed_output")]
    if not hits:
        return None
    h = hits[0]
    return Finding(
        category=C.TOOL_EXCEPTION, title="Malformed tool response", rule_id="R07_malformed_tool",
        method="deterministic", severity="critical", confidence=0.95,
        observed=f"Tool '{h['tool_name']}' returned output that failed its output schema: {h['error_message']}",
        hypothesis="The tool's response contract was violated (missing required fields), so downstream nodes "
                   "could not use its result.",
        evidence_span_ids=[t["span_id"] for t in hits],
        evidence=[str(t.get("details", {}).get("errors", ""))[:300] for t in hits],
        verification="Call the tool directly with the recorded arguments and validate the payload.",
        remediation="Fix the tool implementation or add an adapter that validates and repairs its payload.",
    )


def generic_tool_rule(ev: Evidence) -> Finding | None:
    hits = [t for t in ev["tools"]["errors"]
            if t["error_category"] == C.TOOL_EXCEPTION.value and not (t.get("details") or {}).get("malformed_output")]
    if not hits:
        return None
    h = hits[0]
    return Finding(
        category=C.TOOL_EXCEPTION, title="Tool raised an exception", rule_id="R07b_tool_exception",
        method="deterministic", severity="critical", confidence=0.9, observed=f"{h['name']}: {h['error_message']}",
        hypothesis="A tool implementation raised an exception for the given arguments.",
        evidence_span_ids=[t["span_id"] for t in hits],
        verification="Re-run the tool in isolation with the recorded input.",
        remediation="Handle the failing input in the tool or validate arguments earlier.",
    )


def retrieval_rule(ev: Evidence) -> Finding | None:
    er = ev.get("evaluation") or {}
    if not er.get("evaluated") or er.get("passed") or not er.get("answerable"):
        return None
    ir = er.get("retrieval") or {}
    rel = er.get("relevant_passages") or {}
    if not ir or not rel:
        return None
    search_ids = [s["span_id"] for s in ev["retrieval"]["searches"]]
    stage_ids = [s["span_id"] for s in ev["retrieval"]["stages"]][:4]
    if (ir.get("recall@10") or 0) == 0:
        return Finding(
            category=C.RETRIEVAL_MISS, title="Retrieval missed all relevant passages", rule_id="R20_retrieval_miss",
            method="deterministic", severity="high", confidence=0.9,
            observed=f"None of the {len(rel)} judged-relevant passages ({', '.join(list(rel)[:4])}) appear in "
                     f"the top 10 retrieved passages; recall@10 = 0.",
            hypothesis="The answer failed because the evidence never reached the model: the search queries "
                       "or the index did not surface the relevant documents.",
            evidence_span_ids=search_ids + stage_ids,
            evidence=[f"retrieved: {', '.join(ev['retrieval']['retrieved_passage_ids'][:6])}"],
            alternatives=["The relevant document is missing from the index used at run time.",
                          "The planner's queries drifted from the question's key terms."],
            verification="Run a retrieval-only evaluation for this case with each strategy and compare recall@10.",
            remediation="Try hybrid retrieval with reranking, add the original question as a query, or re-index.",
        )
    if (ir.get("recall@10") or 0) > 0 and (ir.get("mrr@5") or 0) == 0:
        return Finding(
            category=C.INCORRECT_RANKING, title="Relevant evidence ranked too low", rule_id="R21_ranking",
            method="deterministic", severity="medium", confidence=0.75,
            observed=f"Relevant passages were retrieved in the top 10 (recall@10 = {ir.get('recall@10'):.2f}) "
                     "but none ranked in the top 5 (MRR@5 = 0).",
            hypothesis="Ranking, not recall, limited the evidence given to the model.",
            evidence_span_ids=search_ids + stage_ids,
            verification="Compare this strategy against hybrid_rerank in a retrieval experiment.",
            remediation="Enable cross-encoder reranking or increase max_passages.",
        )
    return None


_BRACKETED = re.compile(r"^\[\s*([^\[\]\s]+)\s*\]$")


def invalid_citation_rule(ev: Evidence) -> Finding | None:
    hits = _spans_with(ev, C.INVALID_CITATION)
    if not hits:
        return None
    first = _origin(ev, hits)
    cites = ((ev["trace"].get("execution_output") or {}).get("citations")) or []
    bad = [c for c in cites if not c.get("exists") or not c.get("retrieved_in_run")]
    used = set(ev["retrieval"].get("passages_used") or []) | set(ev["retrieval"].get("retrieved_passage_ids") or [])
    malformed = []
    for c in bad:
        m = _BRACKETED.match(str(c.get("passage_id", "")))
        if m and m.group(1) in used:
            malformed.append((c["passage_id"], m.group(1)))
    common = dict(category=C.INVALID_CITATION, method="deterministic", severity="high",
                  evidence_span_ids=[h["span_id"] for h in hits][:6],
                  evidence=[f"{h['name']}: {h['error_message']}" for h in hits][:4])
    if malformed and len(malformed) == len(bad):
        raw = ", ".join(r for r, _ in malformed)
        return Finding(
            **common, title="Malformed citation ID", rule_id="R13b_malformed_citation_id", confidence=0.95,
            observed=f"The answer cited {raw}. With the brackets removed, each ID names a passage that exists and "
                     "was given to the synthesizer in this run, but verification compares IDs exactly, so the "
                     "citation was rejected.",
            hypothesis="The model copied the [passage_id] display format from the prompt into its citation. This "
                       "is an output-format error, not a fabricated source.",
            alternatives=["The verifier's exact-match rule is stricter than the prompt's display format "
                          "(agent v1.1.0 canonicalises a single enclosing bracket pair and flags it)."],
            verification="Re-run the case on agent v1.1.0 and confirm the citation is accepted with format_issue=true "
                         "while all grounding checks still apply.",
            remediation="Canonicalise the bracketed ID format in the verifier (done in v1.1.0) and state the "
                        "citation format explicitly in the synthesis prompt.",
        )
    return Finding(
        **common, title="Invalid citation", rule_id="R13_invalid_citation", confidence=0.95,
        observed=f"Span '{first['name']}' failed with 'invalid_citation': {first['error_message']}",
        hypothesis="The answer cites a passage that does not exist or was never retrieved in this run, so it "
                   "cannot be verified against evidence.",
        verification="Check the verify_citation outputs (exists / retrieved_in_run) in the grounding check.",
        remediation="Reject or strip citations that fail verification and re-prompt; never present them as verified.",
    )


def synthesis_omission_rule(ev: Evidence) -> Finding | None:
    """Wrong/partial answer although every directly relevant passage reached the synthesizer."""
    er = ev.get("evaluation") or {}
    if not er.get("evaluated") or er.get("passed") or not er.get("answerable"):
        return None
    if er.get("correctness") not in ("partial", "incorrect"):
        return None
    rel2 = [p for p, g in (er.get("relevant_passages") or {}).items() if g >= 2]
    used = set(ev["retrieval"].get("passages_used") or [])
    if not rel2 or not set(rel2) <= used:
        return None
    missing = (er.get("correctness_detail") or {}).get("missing_groups") or []
    synth = [c["span_id"] for c in ev["model"]["llm_calls"] if c["name"].startswith("llm.synthesize")]
    ir = er.get("retrieval") or {}
    return Finding(
        category=C.INCORRECT_ANSWER, title="Answer omitted facts present in its context", rule_id="R22_synthesis_omission",
        method="deterministic", severity="high", confidence=0.85,
        observed=f"All directly relevant passages ({', '.join(rel2)}) were in the synthesizer's context "
                 f"(MRR@5 = {ir.get('mrr@5')}, recall@10 = {ir.get('recall@10')}), yet the answer is "
                 f"'{er.get('correctness')}': the required facts {missing} are missing.",
        hypothesis="The failure arose in answer synthesis, not retrieval: the model had the evidence but did not "
                   "state the required fact.",
        evidence_span_ids=synth[-1:],
        alternatives=["The acceptance criteria (phrase matching) are stricter than the question requires.",
                      "Competing passages in the context distracted the model."],
        verification="Replay the synthesize_answer prompt from the trace with prompt v2 or fewer passages and check "
                     "whether the missing fact appears.",
        remediation="Ask the synthesizer to answer every part of multi-part questions explicitly; reduce distractor "
                    "passages in the context.",
    )


ALL_RULES: list[Callable[[Evidence], Finding | None]] = [
    *RECORDED_RULES, invalid_citation_rule, malformed_tool_rule, generic_tool_rule, retrieval_rule,
    synthesis_omission_rule,
]


def apply_rules(ev: Evidence) -> list[Finding]:
    findings = [f for f in (r(ev) for r in ALL_RULES) if f is not None]
    earliest = (ev["failed"].get("earliest_error") or {}).get("span_id")
    # The rule matching the earliest recorded error is the primary finding.
    findings.sort(key=lambda f: (earliest not in f.evidence_span_ids, {"critical": 0, "high": 1, "medium": 2,
                                                                      "low": 3}[f.severity]))
    return findings
