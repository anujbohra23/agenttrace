"""Promotion policy: explicit gates evaluated against measured evidence.

Decisions: RECOMMEND | REJECT | INCONCLUSIVE | NEEDS_MORE_EVIDENCE. Each gate is reported
individually (pass / fail / not_applicable) so the reasoning behind a decision is visible.
"""

from __future__ import annotations

from typing import Any

PRESETS: dict[str, dict[str, Any]] = {
    "balanced": {
        "name": "balanced", "require_target_fixed": True, "max_optimization_regressions": 0,
        "min_optimization_mean_delta": 0.0, "require_ci_lower_above_zero": False, "require_holdout": True,
        "max_holdout_success_drop": 0.0, "max_latency_increase_pct": 50.0, "min_paired_cases": 4,
    },
    "strict": {
        "name": "strict", "require_target_fixed": True, "max_optimization_regressions": 0,
        "min_optimization_mean_delta": 0.0, "require_ci_lower_above_zero": True, "require_holdout": True,
        "max_holdout_success_drop": 0.0, "max_latency_increase_pct": 25.0, "min_paired_cases": 6,
    },
}

DECISIONS = ("RECOMMEND", "REJECT", "INCONCLUSIVE", "NEEDS_MORE_EVIDENCE")


def _gate(name: str, status: str, detail: str) -> dict[str, str]:
    return {"gate": name, "status": status, "detail": detail}


def decide(policy: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    """``ev`` keys: finalist (bool), target_fixed (bool|None), opt (paired summary), latency_change_pct,
    holdout (paired summary|None), holdout_base/holdout_cand success, inconclusive_pairs, budget_exhausted."""
    gates = []
    if not ev.get("finalist"):
        return {"decision": "REJECT", "gates": [_gate("valid_candidate", "fail", "no candidate survived evaluation")],
                "reason": ev.get("no_finalist_reason") or "no candidate survived evaluation"}
    tf = ev.get("target_fixed")
    gates.append(_gate("target_fixed", "pass" if tf else ("fail" if tf is False else "not_applicable"),
                       "target case now passes" if tf else "target case still fails" if tf is False else "target not scored"))
    opt = ev["opt"]
    n_reg = len(opt["regressed"])
    gates.append(_gate("regressions", "pass" if n_reg <= policy["max_optimization_regressions"] else "fail",
                       f"{n_reg} regression(s) on {opt['n']} paired optimization cases "
                       f"(max {policy['max_optimization_regressions']})"))
    md = opt["mean_delta"]
    gates.append(_gate("optimization_delta", "pass" if md is not None and md >= policy["min_optimization_mean_delta"]
                       else "fail", f"mean paired delta {md}"))
    enough = opt["n"] >= policy["min_paired_cases"]
    gates.append(_gate("sample_size", "pass" if enough else "fail",
                       f"{opt['n']} paired cases (min {policy['min_paired_cases']})"))
    if policy["require_ci_lower_above_zero"]:
        ci = opt.get("ci95")
        gates.append(_gate("ci_excludes_zero", "pass" if ci and ci[0] > 0 else "fail", f"95% CI {ci}"))
    lat = ev.get("latency_change_pct")
    gates.append(_gate("latency", "not_applicable" if lat is None else
                       ("pass" if lat <= policy["max_latency_increase_pct"] else "fail"),
                       "latency unknown" if lat is None else f"p50 latency change {lat:+.1f}% "
                       f"(max +{policy['max_latency_increase_pct']}%)"))
    ho = ev.get("holdout")
    if policy["require_holdout"]:
        if ho is None or ho["n"] == 0:
            gates.append(_gate("holdout", "fail", "no held-out evaluation available"))
        else:
            drop = (ev["holdout_base"] or 0) - (ev["holdout_cand"] or 0)
            gates.append(_gate("holdout", "pass" if drop <= policy["max_holdout_success_drop"] else "fail",
                               f"held-out success {ev['holdout_base']} -> {ev['holdout_cand']} on {ho['n']} cases"))
    failed = {g["gate"] for g in gates if g["status"] == "fail"}
    if failed & {"target_fixed", "regressions", "optimization_delta", "latency"} or (
            "holdout" in failed and ho is not None and ho["n"] > 0):
        decision, reason = "REJECT", f"failed gates: {', '.join(sorted(failed))}"
    elif ev.get("budget_exhausted") or "holdout" in failed or "sample_size" in failed:
        decision, reason = "NEEDS_MORE_EVIDENCE", f"insufficient evidence: {', '.join(sorted(failed)) or 'budget exhausted'}"
    elif "ci_excludes_zero" in failed or ev.get("inconclusive_pairs", 0) > opt["n"] / 2:
        decision, reason = "INCONCLUSIVE", "evidence does not separate the candidate from the baseline"
    else:
        decision, reason = "RECOMMEND", "all policy gates passed"
    return {"decision": decision, "gates": gates, "reason": reason}
