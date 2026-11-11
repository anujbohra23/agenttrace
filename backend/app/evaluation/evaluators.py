"""Per-case evaluation of a finished execution.

Everything here is deterministic and computed from persisted records (execution output,
spans); no model is consulted. Task success, retrieval quality, tool behaviour, reliability,
grounding and performance are kept as separate signals.
"""

from __future__ import annotations

from typing import Any

from app.core.errors import ErrorCategory
from app.db.models import EvalCase, Execution, Span
from app.evaluation.correctness import SUCCESS, Correctness, judge_answer
from app.evaluation.ir_metrics import all_metrics, doc_level, hit_at_k

PROVIDER_CATEGORIES = {ErrorCategory.PROVIDER_TIMEOUT, ErrorCategory.PROVIDER_CONNECTION,
                       ErrorCategory.PROVIDER_ERROR, ErrorCategory.RATE_LIMITED}
INVALID_OUTPUT_CATEGORIES = {ErrorCategory.INVALID_MODEL_OUTPUT, ErrorCategory.SCHEMA_VALIDATION}


def tool_metrics(spans: list[Span]) -> dict[str, Any]:
    tools = [s for s in spans if s.kind == "tool"]
    by_name: dict[str, int] = {}
    for s in tools:
        by_name[s.tool_name or s.name] = by_name.get(s.tool_name or s.name, 0) + 1
    return {
        "tool_calls": len(tools),
        "tool_calls_by_name": by_name,
        "tool_failures": sum(1 for s in tools if s.status == "ERROR"),
        "invalid_tool_arguments": sum(1 for s in tools if s.error_category == ErrorCategory.TOOL_ARGUMENT_VALIDATION),
        "repeated_tool_calls": sum(1 for s in tools if (s.attributes or {}).get("repeated_call")),
        "budget_exhausted": any(s.error_category == ErrorCategory.STEP_BUDGET_EXHAUSTED for s in spans),
        "llm_calls": sum(1 for s in spans if s.kind == "llm"),
    }


def retrieval_latency_ms(spans: list[Span]) -> float | None:
    """Wall time spent inside retrieval/rerank stage spans (sum)."""
    vals = [s.duration_ms for s in spans if s.kind in ("retrieval", "rerank") and s.duration_ms is not None]
    return round(sum(vals), 3) if vals else None


def ranking_for(execution: Execution) -> list[str]:
    out = execution.output or {}
    return list(out.get("ranked_passage_ids") or out.get("retrieved_passage_ids") or [])


def evaluate_retrieval(case: EvalCase, ranking: list[str]) -> dict[str, Any]:
    rel = {k: float(v) for k, v in (case.relevant_passages or {}).items()}
    metrics: dict[str, Any] = all_metrics(ranking, rel)
    docs, drel = doc_level(ranking, rel)
    metrics["doc_recall@5"] = all_metrics(docs, drel, ks=(5,))["recall@5"]
    metrics["hit@5"] = hit_at_k(ranking, rel, 5, min_grade=2)
    metrics["ranked_count"] = len(ranking)
    return metrics


def evaluate_case(case: EvalCase, execution: Execution, spans: list[Span], mode: str) -> dict[str, Any]:
    """Return the fields of an EvalResult row."""
    out = execution.output or {}
    completed = execution.status == "COMPLETED"
    ranking = ranking_for(execution) if completed else []
    retrieval = evaluate_retrieval(case, ranking) if (completed and case.relevant_passages) else {}
    tools = tool_metrics(spans)
    llm_spans = [s for s in spans if s.kind == "llm"]
    tokens_in = [s.input_tokens for s in llm_spans]
    tokens_out = [s.output_tokens for s in llm_spans]
    perf = {
        "retrieval_latency_ms": retrieval_latency_ms(spans),
        "llm_latency_ms": round(sum(s.duration_ms or 0 for s in llm_spans), 3) if llm_spans else None,
        # None if no LLM spans or any count unknown; never silently 0.
        "input_tokens": sum(tokens_in) if llm_spans and None not in tokens_in else None,  # type: ignore[arg-type]
        "output_tokens": sum(tokens_out) if llm_spans and None not in tokens_out else None,  # type: ignore[arg-type]
    }
    cat = execution.error_category
    reliability = {
        "completed": completed,
        "timed_out": execution.status == "TIMED_OUT",
        "provider_failure": cat in PROVIDER_CATEGORIES,
        "invalid_output": cat in INVALID_OUTPUT_CATEGORIES,
    }
    details: dict[str, Any] = {"question": case.question, "expected_answer": case.expected_answer,
                               "tags": case.tags, "answerable": case.answerable}
    if mode == "retrieval":
        passed = retrieval.get("hit@5") if completed else None
        correctness = None
        failure: str | None = None
        if completed and passed is False:
            failure = (ErrorCategory.INCORRECT_RANKING if (retrieval.get("recall@10") or 0) > 0
                       else ErrorCategory.RETRIEVAL_MISS).value
        elif not completed:
            failure = cat or ErrorCategory.UNKNOWN.value
        details["top_ranked"] = ranking[:10]
        return {"passed": passed, "correctness": correctness, "failure_category": failure,
                "metrics": {"retrieval": retrieval, "tools": tools, "reliability": reliability, "performance": perf},
                "details": details}

    judged = judge_answer(out.get("answer") if completed else None, out.get("abstained"),
                          answerable=case.answerable, acceptance=case.acceptance or {})
    citations = out.get("citations") or []
    grounding = {
        "verdict": out.get("grounding"),
        "citations": len(citations),
        "valid_citations": sum(1 for c in citations if c.get("exists") and c.get("retrieved_in_run")),
        "supported_citations": sum(1 for c in citations if c.get("supported")),
    }
    grounding["citation_validity"] = (grounding["valid_citations"] / len(citations)) if citations else None  # type: ignore[operator]
    # An answer that cites non-existent / never-retrieved passages is not a success even if its text
    # happens to match: the platform must not credit unverifiable answers.
    passed = completed and judged.label in SUCCESS and out.get("grounding") != "invalid_citations"
    failure = None
    if not completed:
        failure = cat or ErrorCategory.UNKNOWN.value
    elif out.get("grounding") == "invalid_citations":
        failure = ErrorCategory.INVALID_CITATION.value
    elif not passed:
        if case.answerable and retrieval and retrieval.get("recall@10") == 0:
            failure = ErrorCategory.RETRIEVAL_MISS.value
        elif judged.label == Correctness.MISSED_ABSTENTION or out.get("grounding") == "unsupported":
            failure = ErrorCategory.UNSUPPORTED_ANSWER.value
        else:
            failure = ErrorCategory.INCORRECT_ANSWER.value
    details.update({"answer": out.get("answer"), "abstained": out.get("abstained"),
                    "correctness": judged.as_dict(), "top_ranked": ranking[:10]})
    return {"passed": passed, "correctness": judged.label.value, "failure_category": failure,
            "metrics": {"retrieval": retrieval, "tools": tools, "reliability": reliability,
                        "grounding": grounding, "performance": perf},
            "details": details}
