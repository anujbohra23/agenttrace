"""Paired baseline-vs-candidate comparison of runner results (single run per case; see ``repeats`` for repeats).

Pairs are matched by case id. A pair is inconclusive when either side is not scorable (``passed=None``: refused,
failed, or missing evidence); inconclusive pairs are reported and excluded from the statistics.

The statistics mirror AgentTrace's experiment machinery (``backend/app/evaluation/stats.py``): a seeded
percentile bootstrap CI of the mean paired difference and a two-sided exact sign test. They are reimplemented
here because a runner is customer-side code that must not import the AgentTrace backend. A test checks that
both implementations give identical results. With n = 8 these numbers show direction, not significance.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from typing import Any

from agenttrace_runner.contract import RunResult


def paired_bootstrap_ci(deltas: Sequence[float], *, iterations: int = 2000, alpha: float = 0.05,
                        seed: int = 13) -> tuple[float, float] | None:
    """Percentile bootstrap CI for the mean of paired differences (fixed seed, so reproducible)."""
    if len(deltas) < 2:
        return None
    rng = random.Random(seed)
    n = len(deltas)
    means = sorted(sum(rng.choice(deltas) for _ in range(n)) / n for _ in range(iterations))
    lo = means[int(iterations * alpha / 2)]
    hi = means[min(iterations - 1, int(iterations * (1 - alpha / 2)))]
    return lo, hi


def sign_test_p(wins: int, losses: int) -> float | None:
    """Two-sided exact sign test p-value (ties excluded)."""
    n = wins + losses
    if n == 0:
        return None
    k = min(wins, losses)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * p)


def paired(baseline: list[RunResult], candidate: list[RunResult]) -> dict[str, Any]:
    base = {r.case_id: r for r in baseline}
    cand = {r.case_id: r for r in candidate}
    if set(base) != set(cand):
        raise ValueError(f"baseline and candidate cover different cases: {sorted(set(base) ^ set(cand))}")
    rows, deltas = [], []
    counts = {"improved": 0, "regressed": 0, "unchanged": 0, "inconclusive": 0}
    for cid in sorted(base):
        b, c = base[cid], cand[cid]
        if b.passed is None or c.passed is None:
            change = "inconclusive"
        else:
            d = int(c.passed) - int(b.passed)
            deltas.append(float(d))
            change = "improved" if d > 0 else "regressed" if d < 0 else "unchanged"
        counts[change] += 1
        rows.append({"case_id": cid, "baseline": b.passed, "baseline_outcome": b.outcome,
                     "candidate": c.passed, "candidate_outcome": c.outcome, "change": change,
                     "baseline_trace_id": b.trace_id, "candidate_trace_id": c.trace_id})
    scorable_b = [r.passed for r in baseline if r.passed is not None]
    scorable_c = [r.passed for r in candidate if r.passed is not None]
    ci = paired_bootstrap_ci(deltas)
    return {
        "n_cases": len(rows), "n_pairs_scored": len(deltas), **counts,
        "baseline_success": {"passed": sum(scorable_b), "scored": len(scorable_b)},
        "candidate_success": {"passed": sum(scorable_c), "scored": len(scorable_c)},
        "mean_paired_delta": (sum(deltas) / len(deltas)) if deltas else None,
        "bootstrap_ci_95": list(ci) if ci else None,
        "sign_test_p": sign_test_p(counts["improved"], counts["regressed"]),
        "rows": rows,
    }
