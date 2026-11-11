"""Paired comparison of two evaluation runs over the same frozen dataset.

Case classification
-------------------
* inconclusive   - either side did not complete (provider failure, timeout...) or is not
                   evaluable; such pairs are *excluded* from deltas, never counted as ties.
* not_applicable - retrieval mode, case has no relevance judgements (unanswerable questions).
* improved / regressed / unchanged:
    agent mode     - task success flips (fail->pass = improved); equal success = unchanged
    retrieval mode - NDCG@5 delta beyond +/- RETRIEVAL_DELTA_THRESHOLD
Uncertainty: paired bootstrap 95% CI of the mean per-case delta and an exact sign test.
"""

from __future__ import annotations

from typing import Any

from app.db.models import EvalResult
from app.evaluation.stats import mean, paired_bootstrap_ci, percentile, sign_test_p

RETRIEVAL_DELTA_THRESHOLD = 0.05
PRIMARY = {"retrieval": "ndcg@5", "agent": "task_success"}


def _ir(r: EvalResult, key: str) -> float | None:
    return ((r.metrics or {}).get("retrieval") or {}).get(key)


def _perf(r: EvalResult, key: str) -> Any:
    return ((r.metrics or {}).get("performance") or {}).get(key)


def _delta(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else b - a


def classify_pair(b: EvalResult, c: EvalResult, mode: str) -> tuple[str, float | None]:
    if b.execution_status != "COMPLETED" or c.execution_status != "COMPLETED":
        return "inconclusive", None
    if mode == "retrieval":
        bn, cn = _ir(b, "ndcg@5"), _ir(c, "ndcg@5")
        if bn is None or cn is None:
            return "not_applicable", None
        d = cn - bn
        if d > RETRIEVAL_DELTA_THRESHOLD:
            return "improved", d
        if d < -RETRIEVAL_DELTA_THRESHOLD:
            return "regressed", d
        return "unchanged", d
    if b.passed is None or c.passed is None:
        return "inconclusive", None
    d = float(c.passed) - float(b.passed)
    return ("improved" if d > 0 else "regressed" if d < 0 else "unchanged"), d


def compare_runs(baseline: list[EvalResult], candidate: list[EvalResult], mode: str,
                 baseline_complete: bool, candidate_complete: bool) -> dict[str, Any]:
    b_by, c_by = {r.case_key: r for r in baseline}, {r.case_key: r for r in candidate}
    keys = sorted(set(b_by) | set(c_by))
    cases: list[dict[str, Any]] = []
    counts = {"improved": 0, "regressed": 0, "unchanged": 0, "inconclusive": 0, "not_applicable": 0}
    primary_deltas: list[float] = []
    ndcg_deltas: list[float] = []
    for k in keys:
        b, c = b_by.get(k), c_by.get(k)
        if b is None or c is None:
            cls, d = "inconclusive", None
        else:
            cls, d = classify_pair(b, c, mode)
        counts[cls] += 1
        if d is not None:
            primary_deltas.append(d)
        nd = _delta(_ir(b, "ndcg@5") if b else None, _ir(c, "ndcg@5") if c else None)
        if nd is not None and cls not in ("inconclusive", "not_applicable"):
            ndcg_deltas.append(nd)
        cases.append({
            "case_key": k, "classification": cls, "primary_delta": d,
            "question": ((b or c).details or {}).get("question") if (b or c) else None,  # type: ignore[union-attr]
            "tags": ((b or c).details or {}).get("tags", []) if (b or c) else [],  # type: ignore[union-attr]
            "baseline": _side(b), "candidate": _side(c),
        })
    paired = [(b_by[k], c_by[k]) for k in keys if k in b_by and k in c_by
              and b_by[k].execution_status == "COMPLETED" and c_by[k].execution_status == "COMPLETED"]

    def side_metric(fn) -> dict[str, Any]:
        bv, cv = fn([p[0] for p in paired]), fn([p[1] for p in paired])
        return {"baseline": bv, "candidate": cv, "delta": _delta(bv, cv)}

    def ir_mean(key: str):
        return lambda rs: mean([_ir(r, key) for r in rs])

    def lat(q: float | None):
        def f(rs: list[EvalResult]) -> float | None:
            xs = [r.latency_ms for r in rs if r.latency_ms is not None]
            return (mean(xs) if q is None else percentile(xs, q)) if xs else None
        return f

    def perf_mean(key: str):
        def f(rs: list[EvalResult]) -> float | None:
            xs = [_perf(r, key) for r in rs]
            return None if not xs or any(x is None for x in xs) else mean(xs)
        return f

    def tool_mean(rs: list[EvalResult]) -> float | None:
        return mean([((r.metrics or {}).get("tools") or {}).get("tool_calls") for r in rs])

    def success(rs: list[EvalResult]) -> float | None:
        ev = [r for r in rs if r.passed is not None]
        return sum(1 for r in ev if r.passed) / len(ev) if ev else None

    metrics = {
        "task_success_rate": side_metric(success),
        "ndcg@5": side_metric(ir_mean("ndcg@5")),
        "ndcg@10": side_metric(ir_mean("ndcg@10")),
        "mrr@10": side_metric(ir_mean("mrr@10")),
        "recall@5": side_metric(ir_mean("recall@5")),
        "recall@10": side_metric(ir_mean("recall@10")),
        "precision@5": side_metric(ir_mean("precision@5")),
        "latency_mean_ms": side_metric(lat(None)),
        "latency_p50_ms": side_metric(lat(50)),
        "latency_p95_ms": side_metric(lat(95)),
        "retrieval_latency_mean_ms": side_metric(perf_mean("retrieval_latency_ms")),
        "input_tokens_mean": side_metric(perf_mean("input_tokens")),
        "output_tokens_mean": side_metric(perf_mean("output_tokens")),
        "tool_calls_mean": side_metric(tool_mean),
    }
    ci = paired_bootstrap_ci(primary_deltas)
    ndcg_ci = paired_bootstrap_ci(ndcg_deltas)
    p = sign_test_p(counts["improved"], counts["regressed"])
    complete = baseline_complete and candidate_complete
    if not complete:
        verdict = "incomplete"
    elif ci is None:
        verdict = "insufficient_data"
    elif ci[0] > 0:
        verdict = "candidate_better"
    elif ci[1] < 0:
        verdict = "baseline_better"
    else:
        verdict = "no_significant_difference"
    return {
        "mode": mode,
        "primary_metric": PRIMARY[mode],
        "threshold": RETRIEVAL_DELTA_THRESHOLD if mode == "retrieval" else None,
        "complete": complete,
        "paired_cases": len(paired),
        "counts": counts,
        "metrics": metrics,
        "primary_delta_mean": mean(primary_deltas),
        "primary_delta_ci95": list(ci) if ci else None,
        "ndcg5_delta_ci95": list(ndcg_ci) if ndcg_ci else None,
        "sign_test_p": p,
        "verdict": verdict,
        "cases": cases,
    }


def _side(r: EvalResult | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {"passed": r.passed, "correctness": r.correctness, "execution_status": r.execution_status,
            "failure_category": r.failure_category, "trace_id": r.trace_id, "latency_ms": r.latency_ms,
            "ndcg@5": _ir(r, "ndcg@5"), "mrr@10": _ir(r, "mrr@10"), "recall@5": _ir(r, "recall@5"),
            "top_ranked": ((r.details or {}).get("top_ranked") or [])[:5],
            "answer": (r.details or {}).get("answer")}
