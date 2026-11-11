"""Candidate scoring, successive halving and Pareto-front selection (pure functions)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.evaluation.stats import mean, paired_bootstrap_ci, percentile, sign_test_p


@dataclass
class CaseOutcome:
    case_key: str
    completed: bool
    passed: bool | None
    citation_validity: float | None
    latency_ms: float | None
    tokens: int | None
    ndcg5: float | None = None
    synthesis_ms: float | None = None
    synthesis_tokens: int | None = None
    trace_id: str | None = None


def paired_summary(base: dict[str, CaseOutcome], cand: dict[str, CaseOutcome], metric: str = "passed",
                   tolerance: float = 1e-9) -> dict[str, Any]:
    """Paired comparison on shared cases. Pairs where either side did not complete are inconclusive."""
    keys = sorted(set(base) & set(cand))
    improved: list[str] = []
    regressed: list[str] = []
    unchanged: list[str] = []
    inconclusive: list[str] = []
    deltas: list[float] = []
    for k in keys:
        b, c = base[k], cand[k]
        if not (b.completed and c.completed):
            inconclusive.append(k)
            continue
        if metric == "passed":
            if b.passed is None or c.passed is None:
                inconclusive.append(k)
                continue
            d = float(c.passed) - float(b.passed)
        else:
            if b.ndcg5 is None or c.ndcg5 is None:
                inconclusive.append(k)
                continue
            d = c.ndcg5 - b.ndcg5
        deltas.append(d)
        (improved if d > tolerance else regressed if d < -tolerance else unchanged).append(k)
    ci = paired_bootstrap_ci(deltas)
    return {"metric": metric, "n": len(deltas), "improved": improved, "regressed": regressed,
            "unchanged": unchanged, "inconclusive": inconclusive, "mean_delta": mean(deltas),
            "ci95": list(ci) if ci else None, "sign_test_p": sign_test_p(len(improved), len(regressed))}


def side_metrics(outcomes: list[CaseOutcome]) -> dict[str, Any]:
    done = [o for o in outcomes if o.completed]
    scored = [o for o in done if o.passed is not None]
    lat = [o.latency_ms for o in done if o.latency_ms is not None]
    toks = [o.tokens for o in done]
    return {
        "cases": len(outcomes), "completed": len(done),
        "success_rate": (sum(1 for o in scored if o.passed) / len(scored)) if scored else None,
        "citation_validity": mean([o.citation_validity for o in done]),
        "latency_p50_ms": percentile(lat, 50), "latency_p95_ms": percentile(lat, 95),
        # unknown token counts stay unknown: one missing value makes the mean unknown
        "tokens_mean": (sum(toks) / len(toks)) if toks and None not in toks else None,  # type: ignore[arg-type]
        "ndcg5": mean([o.ndcg5 for o in done]),
    }


def rank_key(summary: dict[str, Any], metrics: dict[str, Any]) -> tuple[float, ...]:
    """Lexicographic ranking (higher is better): fewer regressions, then mean delta, then citation
    validity, then lower latency. Shown to users as the explicit ranking rule."""
    return (-len(summary["regressed"]), summary["mean_delta"] if summary["mean_delta"] is not None else -math.inf,
            metrics.get("citation_validity") or 0.0, -(metrics.get("latency_p50_ms") or math.inf))


RANKING_RULE = ("1) fewest regressions vs baseline, 2) highest mean paired delta, 3) highest citation validity, "
                "4) lowest median latency")


def halving_keep(n: int) -> int:
    return max(1, math.ceil(n / 2))


# ---- Pareto -------------------------------------------------------------------------------------

OBJECTIVES = [("success_rate", "max"), ("citation_validity", "max"), ("latency_p95_ms", "min"), ("tokens_mean", "min")]


def dominates(a: dict[str, Any], b: dict[str, Any], objectives: list[tuple[str, str]] = OBJECTIVES) -> bool:
    """a dominates b on the objectives both have values for (missing metrics are never treated as 0)."""
    shared = [(k, d) for k, d in objectives if a.get(k) is not None and b.get(k) is not None]
    if not shared:
        return False
    better_any = False
    for k, d in shared:
        av, bv = a[k], b[k]
        if (d == "max" and av < bv) or (d == "min" and av > bv):
            return False
        if (d == "max" and av > bv) or (d == "min" and av < bv):
            better_any = True
    return better_any


def pareto_front(points: dict[str, dict[str, Any]]) -> dict[str, Any]:
    nondominated = [k for k in points if not any(dominates(points[o], points[k]) for o in points if o != k)]
    missing = {k: [m for m, _ in OBJECTIVES if points[k].get(m) is None] for k in points}
    return {"objectives": [{"metric": m, "direction": d} for m, d in OBJECTIVES], "nondominated": nondominated,
            "missing_metrics": {k: v for k, v in missing.items() if v}, "points": points}
