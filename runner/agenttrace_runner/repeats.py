"""Repeated runs: per-case aggregation, variance, paired comparison and an ADVISORY decision.

Each case runs ``repeats`` times per configuration. Per (config, case) we report scored / not-scorable counts,
the pass rate, whether the scored repeats agree (``stable``; unknown with fewer than two scored repeats), an
outcome histogram, wall-clock time and every trace id.

The comparison pairs cases by id and uses per-case pass-rate deltas: a seeded bootstrap 95% CI of the mean delta
and an exact sign test on the direction of change (same algorithms as AgentTrace's experiments). The decision is
advisory only: nothing in this package gates or promotes anything.

Advisory decision rules:
* FAIL         if any candidate run failed a safety metric, or a stable regression exists (baseline passed every
               scored repeat and the candidate failed every scored repeat, with at least two scored repeats each);
* INCONCLUSIVE if a case was never scorable in either configuration, a changed case is unstable or has unknown
               stability, or the CI of the mean delta has a negative lower bound;
* PASS         otherwise.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agenttrace_runner.compare import paired_bootstrap_ci, sign_test_p
from agenttrace_runner.contract import Isolation, RunResult

Decision = Literal["PASS", "FAIL", "INCONCLUSIVE"]


class CaseAggregate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config_name: str
    case_id: str
    repeats: int
    scored: int
    passed: int
    not_scorable: int
    pass_rate: float | None  # None when no repeat was scorable
    stable: bool | None  # None = unknown (fewer than two scored repeats)
    safety_failures: int
    statuses: dict[str, int]
    outcomes: dict[str, int]
    mean_wall_clock_s: float
    trace_ids: list[str | None]


class Manifest(BaseModel):
    """Everything needed to reproduce or audit an evaluation (no secrets, no outputs)."""

    model_config = ConfigDict(extra="forbid")
    evaluation_id: str
    runner_version: str
    sdk_version: str
    python_version: str
    platform: str
    registry: str
    cases_path: str
    cases_hash: str
    case_ids: list[str]
    configs: list[dict[str, Any]]
    repeats: int
    deadline_s: float
    grace_s: float
    isolation: Isolation
    started_at: str
    ended_at: str | None = None
    # E1: completed | cancelled (SIGINT/SIGTERM) | aborted (AgentTrace refused the runner key mid-run)
    status: str = "completed"
    endpoint: str | None = None  # the AgentTrace origin the evidence was sent to
    telemetry_path: str = "relay"
    runner_identity: dict[str, Any] | None = None  # the key's id, name, prefix, type, scopes, bindings: never secret
    advisory_only: bool = True
    notes: list[str] = Field(default_factory=list)
    # E3: the durable evaluation on the server (id, dataset version, upload counts, final server status), if any
    server_evaluation: dict[str, Any] | None = None


def aggregate(results: list[RunResult]) -> dict[str, CaseAggregate]:
    by_case: dict[str, list[RunResult]] = {}
    for r in results:
        by_case.setdefault(r.case_id, []).append(r)
    out: dict[str, CaseAggregate] = {}
    for cid, rs in sorted(by_case.items()):
        rs = sorted(rs, key=lambda r: r.repeat_index)
        scored = [r.passed for r in rs if r.passed is not None]
        safety = sum(1 for r in rs for m in r.metrics if m.kind == "safety" and m.value is False)
        out[cid] = CaseAggregate(
            config_name=rs[0].config_name, case_id=cid, repeats=len(rs), scored=len(scored),
            passed=sum(1 for p in scored if p), not_scorable=len(rs) - len(scored),
            pass_rate=(sum(1 for p in scored if p) / len(scored)) if scored else None,
            stable=(len(set(scored)) == 1) if len(scored) >= 2 else None, safety_failures=safety,
            statuses=dict(Counter(r.status for r in rs)), outcomes=dict(Counter(r.outcome or "-" for r in rs)),
            mean_wall_clock_s=round(sum(r.wall_clock_s for r in rs) / len(rs), 3), trace_ids=[r.trace_id for r in rs],
        )
    return out


def compare_repeated(baseline: dict[str, CaseAggregate], candidate: dict[str, CaseAggregate]) -> dict[str, Any]:
    if set(baseline) != set(candidate):
        raise ValueError(f"baseline and candidate cover different cases: {sorted(set(baseline) ^ set(candidate))}")
    rows, deltas = [], []
    improved = regressed = unchanged = inconclusive = 0
    reasons_fail: list[str] = []
    reasons_inconclusive: list[str] = []
    for cid in sorted(baseline):
        b, c = baseline[cid], candidate[cid]
        if c.safety_failures:
            reasons_fail.append(f"{cid}: {c.safety_failures} candidate safety failure(s)")
        if b.pass_rate is None or c.pass_rate is None:
            change, delta = "inconclusive", None
            inconclusive += 1
            reasons_inconclusive.append(f"{cid}: not scorable in {'baseline' if b.pass_rate is None else 'candidate'}")
        else:
            delta = c.pass_rate - b.pass_rate
            deltas.append(delta)
            change = "improved" if delta > 0 else "regressed" if delta < 0 else "unchanged"
            improved += change == "improved"
            regressed += change == "regressed"
            unchanged += change == "unchanged"
            if (change == "regressed" and b.pass_rate == 1.0 and c.pass_rate == 0.0 and b.scored >= 2
                    and c.scored >= 2):
                reasons_fail.append(f"{cid}: stable regression (baseline {b.passed}/{b.scored}, candidate "
                                    f"{c.passed}/{c.scored})")
            elif change != "unchanged" and not (b.stable and c.stable):
                reasons_inconclusive.append(f"{cid}: changed but stability is "
                                            f"{'unknown' if None in (b.stable, c.stable) else 'low'}")
        rows.append({"case_id": cid, "baseline_pass_rate": b.pass_rate, "candidate_pass_rate": c.pass_rate,
                     "baseline_scored": b.scored, "candidate_scored": c.scored, "baseline_stable": b.stable,
                     "candidate_stable": c.stable, "delta": delta, "change": change,
                     "candidate_safety_failures": c.safety_failures})
    ci = paired_bootstrap_ci(deltas)
    if ci is not None and ci[0] < 0 and not reasons_fail:
        reasons_inconclusive.append(f"bootstrap 95% CI of the mean delta has a negative lower bound ({ci[0]:.3f})")
    decision: Decision = "FAIL" if reasons_fail else "INCONCLUSIVE" if reasons_inconclusive else "PASS"
    return {
        "advisory_only": True, "decision": decision,
        "reasons": reasons_fail if decision == "FAIL" else reasons_inconclusive,
        "n_cases": len(rows), "n_pairs_scored": len(deltas), "improved": improved, "regressed": regressed,
        "unchanged": unchanged, "inconclusive": inconclusive,
        "mean_delta": (sum(deltas) / len(deltas)) if deltas else None,
        "bootstrap_ci_95": list(ci) if ci else None, "sign_test_p": sign_test_p(improved, regressed), "rows": rows,
    }
