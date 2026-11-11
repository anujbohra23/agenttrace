"""Aggregate metrics over an evaluation run's case results."""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.db.models import EvalResult
from app.evaluation.stats import mean, percentile

IR_KEYS = ["recall@1", "recall@3", "recall@5", "recall@10", "precision@1", "precision@3", "precision@5",
           "mrr@5", "mrr@10", "ndcg@3", "ndcg@5", "ndcg@10", "doc_recall@5"]


def _rate(flags: list[bool]) -> float | None:
    return sum(flags) / len(flags) if flags else None


def aggregate_results(results: list[EvalResult], mode: str) -> dict[str, Any]:
    n = len(results)
    completed = [r for r in results if r.execution_status == "COMPLETED"]
    evaluable = [r for r in results if r.passed is not None]
    lat = [r.latency_ms for r in completed if r.latency_ms is not None]
    rel = [(r.metrics or {}).get("reliability", {}) for r in results]
    ir_rows = [(r.metrics or {}).get("retrieval") or {} for r in completed]
    ir_rows = [m for m in ir_rows if m]
    perf = [(r.metrics or {}).get("performance", {}) for r in completed]
    tools = [(r.metrics or {}).get("tools", {}) for r in results]
    ret_lat = [p["retrieval_latency_ms"] for p in perf if p.get("retrieval_latency_ms") is not None]
    tin = [p.get("input_tokens") for p in perf]
    tout = [p.get("output_tokens") for p in perf]
    agg: dict[str, Any] = {
        "mode": mode,
        "cases": n,
        "completed": len(completed),
        "evaluable": len(evaluable),
        "passed": sum(1 for r in evaluable if r.passed),
        "task_success_rate": _rate([bool(r.passed) for r in evaluable]),
        "reliability": {
            "completion_rate": _rate([bool(x.get("completed")) for x in rel]),
            "timeout_rate": _rate([bool(x.get("timed_out")) for x in rel]),
            "provider_failure_rate": _rate([bool(x.get("provider_failure")) for x in rel]),
            "invalid_output_rate": _rate([bool(x.get("invalid_output")) for x in rel]),
        },
        "retrieval": {k: mean([m.get(k) for m in ir_rows]) for k in IR_KEYS} | {
            "cases_with_judgements": len(ir_rows),
            "hit@5_rate": _rate([bool(m.get("hit@5")) for m in ir_rows if m.get("hit@5") is not None]),
        },
        "latency_ms": {"mean": mean(lat), "p50": percentile(lat, 50), "p95": percentile(lat, 95),
                       "max": max(lat) if lat else None},
        "retrieval_latency_ms": {"mean": mean(ret_lat), "p50": percentile(ret_lat, 50),
                                 "p95": percentile(ret_lat, 95)},
        "tokens": {
            "input_total": sum(tin) if tin and None not in tin else None,
            "output_total": sum(tout) if tout and None not in tout else None,
            "known_for_all_cases": bool(tin) and None not in tin and None not in tout,
        },
        "tools": {
            "tool_calls": sum(t.get("tool_calls", 0) for t in tools),
            "tool_failures": sum(t.get("tool_failures", 0) for t in tools),
            "invalid_tool_arguments": sum(t.get("invalid_tool_arguments", 0) for t in tools),
            "repeated_tool_calls": sum(t.get("repeated_tool_calls", 0) for t in tools),
            "budget_exhausted_cases": sum(1 for t in tools if t.get("budget_exhausted")),
            "mean_tool_calls": mean([t.get("tool_calls", 0) for t in tools]),
            "llm_calls": sum(t.get("llm_calls", 0) for t in tools),
        },
        "failure_categories": dict(Counter(r.failure_category for r in results if r.failure_category)),
        "cost_usd": None,
        "cost_note": "No pricing metadata for local Ollama models; cost is not estimated.",
    }
    if mode == "agent":
        labels = Counter(r.correctness for r in results if r.correctness)
        g = [(r.metrics or {}).get("grounding", {}) for r in completed]
        agg["correctness"] = dict(labels)
        agg["grounding"] = {
            "verdicts": dict(Counter(x.get("verdict") for x in g if x.get("verdict"))),
            "citation_validity": mean([x.get("citation_validity") for x in g]),
            "supported_citation_rate": mean(
                [x["supported_citations"] / x["citations"] for x in g if x.get("citations")]),
        }
    tags: dict[str, list[EvalResult]] = {}
    for r in results:
        for t in (r.details or {}).get("tags", []):
            tags.setdefault(t, []).append(r)
    agg["by_tag"] = {
        t: {"cases": len(rs), "passed": sum(1 for r in rs if r.passed),
            "success_rate": _rate([bool(r.passed) for r in rs if r.passed is not None]),
            "ndcg@5": mean([((r.metrics or {}).get("retrieval") or {}).get("ndcg@5") for r in rs])}
        for t, rs in sorted(tags.items())
    }
    return agg
