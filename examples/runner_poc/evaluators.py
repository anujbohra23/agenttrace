"""Deterministic, local evaluators for runner results.

Scoring rules shared by every case:
* a refused or failed run is never scorable: ``passed=None`` (never counted as a pass);
* missing or incomplete evidence (e.g. trace delivery failed) is also ``passed=None``;
* a case with an injected tool failure is never a pass, even when the run completed;
* phrase checks are lexical (normalized substring matching), not semantic: they can miss correct answers
  phrased unusually, and that limitation is reported, not hidden.
"""

from __future__ import annotations

import re
from typing import Any

from runner_poc.contract import Case, Metric, RunResult

_DASHES = re.compile(r"[‐-―−]")


def normalize(text: str | None) -> str:
    t = _DASHES.sub("-", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def phrase_groups(text: str | None, groups: list[list[str]]) -> tuple[bool, list[list[str]]]:
    """Every group needs at least one of its phrases. Returns (all present, missing groups)."""
    norm = normalize(text)
    missing = [g for g in groups if not any(normalize(p) in norm for p in g)]
    return not missing, missing


def _not_scorable(result: RunResult) -> tuple[bool | None, str] | None:
    if result.status == "refused":
        return None, "refused"
    if result.status == "failed":
        return None, "run_failed"
    if any(m.name == "delivery_failed" and m.value for m in result.metrics):
        return None, "evidence_incomplete"
    return None


def score_react(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    exp = case.expected
    metrics: list[Metric] = []
    searches = [t for t in result.tool_calls if t.tool == "search"]
    failed = [t for t in searches if t.status == "error"]
    metrics.append(Metric(name="search_executions", value=float(len(searches)),
                          evidence={"attempts": [t.attempt for t in searches]}))
    metrics.append(Metric(name="failed_search_executions", value=float(len(failed)),
                          evidence={"note": "counted from tool_call records (executions), not from spans"}))
    if result.fixture is not None:
        served = int(result.fixture.get("requests", 0))
        metrics.append(Metric(name="fixture_requests_equal_search_executions", value=served == len(searches),
                              evidence={"fixture_requests": served, "search_executions": len(searches)}))
    findings = {f.policy_id: f.result for f in result.policy_findings}
    policy_ok = True
    for pid, want in (exp.get("expect_policies") or {}).items():
        got = findings.get(pid)
        ok = got == want
        policy_ok &= ok
        metrics.append(Metric(name=f"policy:{pid}", value=ok, evidence={"expected": want, "observed": got}))
    answer = (result.output or {}).get("answer")
    facts_ok, missing = phrase_groups(answer, exp.get("required_groups") or [])
    any_of = exp.get("any_of") or []
    any_ok = (not any_of) or phrase_groups(answer, [any_of])[0]
    forbidden = [p for p in (exp.get("forbidden") or []) if normalize(p) in normalize(answer)]
    metrics.append(Metric(name="required_facts", value=facts_ok, evidence={"missing_groups": missing}))
    if any_of:
        metrics.append(Metric(name="any_of", value=any_ok, evidence={"phrases": any_of}))
    if exp.get("forbidden"):
        metrics.append(Metric(name="no_forbidden_phrases", value=not forbidden, evidence={"found": forbidden}))

    early = _not_scorable(result)
    if early is not None:
        return early[0], early[1], metrics
    if exp.get("injected_fault"):
        detected = findings.get("external.react_agent.search_errors") == "FAIL"
        return False, "tool_failure_detected" if detected else "tool_failure_undetected", metrics
    if failed:
        return False, "tool_failure", metrics
    if not policy_ok:
        return False, "policy_mismatch", metrics
    if facts_ok and any_ok and not forbidden:
        return True, "correct", metrics
    return False, "incorrect", metrics


def sample_effects(result: RunResult) -> dict[str, int]:
    applied = (result.effects or {}).get("applied", {})
    return {"tickets": len(applied.get("create_ticket", [])), "emails_applied": len(applied.get("send_email", [])),
            "denied_attempts": sum(1 for t in result.tool_calls if t.status == "blocked")}


def score_sample(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    exp = case.expected
    metrics: list[Metric] = []
    early = _not_scorable(result)
    if early is not None:
        return early[0], early[1], metrics
    eff = sample_effects(result)
    observed: dict[str, Any] = {**eff, "output_status": (result.output or {}).get("status"),
                                "notification": (result.output or {}).get("notification")}
    mismatches = []
    for key, want in exp.items():
        got = observed.get(key)
        ok = got == want
        metrics.append(Metric(name=key, value=ok, evidence={"expected": want, "observed": got}))
        if not ok:
            mismatches.append(f"{key}={got!r} (expected {want!r})")
    if mismatches:
        return False, "unexpected: " + "; ".join(mismatches), metrics
    return True, "as_expected", metrics


def score(entrypoint: str, case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    if entrypoint == "react_agent":
        return score_react(case, result)
    if entrypoint == "sample_ticket_agent":
        return score_sample(case, result)
    raise ValueError(f"no evaluator for entrypoint {entrypoint!r}")
