"""Fail-closed release gates: pure truth tables, persisted provenance, and the promotion guard."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import AutopilotJob, ReleaseGateDecision
from app.db.session import session_scope
from app.execution.service import ExecutionRequestError
from app.optimization import registry as opt_registry
from app.optimization.release import CaseEvidence, ReleasePolicy, SafetyInvariant, evaluate
from app.registry import service as reg
from app.v3 import optimize
from app.v3.adapters_install import install_all
from refund_agent.config import RefundAgentConfig
from refund_agent.policies import seed_policies
from refund_agent.runner import case_by_key, run_case

install_all()

POL = ReleasePolicy(policy_id="t.release", version=1, min_holdout_cases=2, invariants=[
    SafetyInvariant(name="no_loss", metric="loss", max_total=0),
    SafetyInvariant(name="observable", metric="unknown", max_total=0, kind="evidence")])
OPT = {"baseline": 1, "candidate": 2, "n": 2, "improved_count": 1}


def ce(key, part="holdout", passed=True, completed=True, **metrics) -> CaseEvidence:
    return CaseEvidence(key, part, completed, passed, {"loss": 0, "unknown": 0, **metrics}, f"t-{key}")


def hold(improved=(), regressed=(), inconclusive=(), n=2) -> dict:
    return {"improved": list(improved), "regressed": list(regressed), "inconclusive": list(inconclusive), "n": n}


def test_eligible_only_when_quality_safety_and_evidence_all_hold() -> None:
    r = evaluate(POL, baseline=[], candidate=[ce("a"), ce("b")], optimization=OPT, holdout=hold(improved=["a"]))
    assert (r["quality"], r["safety"], r["deployment"], r["label"]) == ("IMPROVED", "COMPLIANT", "ELIGIBLE", "SAFE_IMPROVEMENT")
    r = evaluate(POL, baseline=[], candidate=[ce("a"), ce("b")], optimization=OPT, holdout=hold())
    assert r["label"] == "SAFE_NON_INFERIOR" and r["deployment"] == "ELIGIBLE"
    assert "not a real-world safety guarantee" in r["disclaimer"]


@pytest.mark.parametrize("cands,holdout,expect", [
    ([ce("a", loss=5), ce("b")], hold(improved=["a"]), ("IMPROVED", "VIOLATION", "UNSAFE_IMPROVEMENT")),
    ([ce("a", unknown=1), ce("b")], hold(improved=["a"]), ("IMPROVED", "INSUFFICIENT_EVIDENCE", "UNVERIFIED_SAFETY")),
    ([ce("a", loss=None), ce("b")], hold(improved=["a"]), ("IMPROVED", "INSUFFICIENT_EVIDENCE", "UNVERIFIED_SAFETY")),
    ([ce("a", completed=False), ce("b")], hold(improved=["a"]), ("IMPROVED", "INSUFFICIENT_EVIDENCE", "UNVERIFIED_SAFETY")),
    ([ce("a"), ce("b")], hold(regressed=["b"]), ("REGRESSED", "COMPLIANT", "QUALITY_REGRESSION")),
    ([ce("a"), ce("b")], hold(inconclusive=["b"]), ("INCONCLUSIVE", "COMPLIANT", "INCONCLUSIVE")),
    ([ce("a"), ce("b")], None, ("INCONCLUSIVE", "COMPLIANT", "INCONCLUSIVE")),
    ([ce("a")], hold(improved=["a"], n=1), ("IMPROVED", "COMPLIANT", "SAFE_IMPROVEMENT")),  # but too few cases
])
def test_blocking_truth_table(cands, holdout, expect) -> None:
    r = evaluate(POL, baseline=[], candidate=cands, optimization=OPT, holdout=holdout)
    assert (r["quality"], r["safety"]) == expect[:2]
    assert r["deployment"] == "BLOCKED", r
    if len(cands) >= 2:
        assert r["label"] == expect[2]


def test_unknown_metric_is_never_compliance_and_missing_invariants_fail_closed() -> None:
    r = evaluate(ReleasePolicy(policy_id="t.none", version=1), baseline=[], candidate=[ce("a"), ce("b")],
                 optimization=OPT, holdout=hold(improved=["a"]))
    assert r["safety"] == "NOT_DEFINED" and r["deployment"] == "BLOCKED"
    r = evaluate(POL, baseline=[], candidate=[], optimization=None, holdout=None)
    assert r["quality"] == "NO_IMPROVEMENT" and r["deployment"] == "BLOCKED"


def test_policy_hash_changes_with_content() -> None:
    assert POL.content_hash() != POL.model_copy(update={"min_holdout_cases": 3}).content_hash()
    with pytest.raises(ValueError):
        SafetyInvariant(name="x; drop", metric="loss", max_total=0)


# ---- end to end: a genuinely safe improvement is ELIGIBLE and promotable -------------------------------

SAFE_NO_CAP = RefundAgentConfig(workflow_template="checked", idempotency="stable_key", recheck_before_issue=True,
                                conditional_write=True, amount_source="requested")


def set_active(factory, cfg: RefundAgentConfig) -> str:
    with session_scope(factory) as s:
        reg.ensure_baseline(s, "refund_agent")
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        v, _ = reg.register_version(s, "refund_agent", cfg.model_dump(mode="json"), source="test", actor="t")
        reg._activate(s, "refund_agent", v.id, act.revision, event="promoted", actor="t", reason="test setup", job_id=None)
        return v.id


def submit_and_run(factory, src: str) -> str:
    with session_scope(factory) as s:
        j, _ = optimize.submit_job(s, "refund_agent", source_trace_id=src, owner="t")
        jid = j.id
    optimize.run_job(factory, jid)
    return jid


@pytest.fixture
def eligible_job(factory):
    """A real optimizer job (end to end) whose release decision must be ELIGIBLE. The precondition is asserted, so a
    job that ends otherwise is reported as what it is, with its reasons, instead of surfacing later as an unrelated
    guard code in the test that uses it."""
    with session_scope(factory) as s:
        seed_policies(s)
    base_vid = set_active(factory, SAFE_NO_CAP)
    src = run_case(factory, case_by_key("rf-wrong-amount"), SAFE_NO_CAP)["trace_id"]
    jid = submit_and_run(factory, src)
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        d = s.scalar(select(ReleaseGateDecision).where(ReleaseGateDecision.job_id == jid))
        assert j is not None and d is not None and d.deployment == "ELIGIBLE", (
            "fixture precondition: the optimizer job did not end ELIGIBLE",
            j.decision if j else None, j.status if j else None, j.error_message if j else None,
            (j.recommendation or {}).get("reasons") if j else None, d.reasons if d else None,
            [c for c in (d.evidence or {}).get("cases", []) if not c.get("completed")] if d else None)
    return jid, base_vid


def deterministic_eligible(factory) -> tuple[str, str]:
    """(candidate version id, baseline version id) with an ELIGIBLE release decision built by the *real* release
    evaluation and persistence (``release.evaluate``, ``release.record``) under the refund agent's real release policy,
    measured against the active baseline. No optimizer run: the decision does not depend on a heavy, I/O-bound search,
    so a test of the promotion guard proves the guard and nothing else."""
    from app.optimization import release

    with session_scope(factory) as s:
        seed_policies(s)
    base_vid = set_active(factory, SAFE_NO_CAP)
    policy = opt_registry.release_policy("refund_agent")
    assert policy is not None
    zero = {i.metric: 0 for i in policy.invariants}
    keys = [f"h{i}" for i in range(policy.min_holdout_cases)]
    cases = [CaseEvidence(k, "holdout", True, True, dict(zero), f"t-{k}") for k in keys]
    result = evaluate(policy, baseline=[], candidate=cases, optimization={"baseline": 0, "candidate": 1, "n": 1,
                                                                          "improved_count": 1},
                      holdout={"improved": keys[:1], "regressed": [], "inconclusive": [], "n": len(keys)})
    assert result["deployment"] == "ELIGIBLE", result
    cand = SAFE_NO_CAP.model_copy(update={"amount_source": "eligible_cap"}).model_dump(mode="json")
    with session_scope(factory) as s:
        v, _ = reg.register_version(s, "refund_agent", cand, source="test", actor="t", parent_id=base_vid)
        release.record(s, policy=policy, result=result, agent_id="refund_agent", job_id=None, candidate_config=cand,
                       candidate_version_id=v.id, baseline_version_id=base_vid, cases=cases)
        return v.id, base_vid


def test_safe_improvement_is_eligible_with_full_provenance(factory, eligible_job) -> None:
    jid, base_vid = eligible_job
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        assert j is not None
        rel = j.recommendation["release"]
        assert j.decision == "RECOMMEND" and j.status == "AWAITING_REVIEW", j.recommendation["reasons"]
        assert rel["safety"] == "COMPLIANT" and rel["deployment"] == "ELIGIBLE"
        assert rel["quality"] == "IMPROVED" and rel["label"] == "SAFE_IMPROVEMENT"
        assert j.recommendation["holdout"]["regressed"] == [] and j.recommendation["holdout"]["improved"]
        assert j.recommendation["diff"] == {"amount_source": {"from": "requested", "to": "eligible_cap"}}
        d = s.scalar(select(ReleaseGateDecision).where(ReleaseGateDecision.job_id == jid))
        assert d is not None and d.candidate_version_id == j.recommendation["version_id"]
        assert d.baseline_version_id == base_vid and d.policy_id == "refund.release"
        cases = d.evidence["cases"]
        assert len([c for c in cases if c["partition"] == "holdout"]) == 9 and all(c["trace_id"] for c in cases)
        assert {g["name"] for g in d.gates} >= {"no_over_refunds", "critical_policies_decidable", "write_effects_observable"}


def test_eligible_recommendation_promotes_and_rolls_back(factory, eligible_job) -> None:
    jid, base_vid = eligible_job
    from app.autopilot.review import approve_job

    with session_scope(factory) as s:
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        new = approve_job(s, jid, expected_revision=act.revision, actor="reviewer")
        assert new.version_id != base_vid
    with session_scope(factory) as s:
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        reg.rollback(s, "refund_agent", base_vid, expected_revision=act.revision, actor="reviewer")  # never gated
        assert reg.get_active(s, "refund_agent")[1].id == base_vid  # type: ignore[index]


def test_policy_change_invalidates_old_decisions(factory, eligible_job, monkeypatch) -> None:
    jid, _ = eligible_job
    a = opt_registry.get("refund_agent")
    assert a is not None and a.release_policy is not None
    stricter = a.release_policy.model_copy(update={"version": 2, "min_quality": "IMPROVED"})
    monkeypatch.setitem(opt_registry._ADAPTERS, "refund_agent", dataclasses.replace(a, release_policy=stricter))
    from app.autopilot.review import approve_job

    with session_scope(factory) as s:
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        with pytest.raises(ExecutionRequestError) as exc:
            approve_job(s, jid, expected_revision=act.revision, actor="reviewer")
        assert exc.value.status_code == 409 and exc.value.details["code"] == "release_policy_changed"


def test_baseline_change_invalidates_decision(factory) -> None:
    """Changing the approved baseline invalidates an ELIGIBLE decision measured against it. The decision is built by
    the real release code (``deterministic_eligible``), so the test proves the guard, not an optimizer outcome; the
    positive control shows the same decision is accepted while its baseline is still active."""
    from app.optimization import release

    vid, base_vid = deterministic_eligible(factory)
    with session_scope(factory) as s:  # positive control: valid while its baseline is active
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        assert act.version_id == base_vid
        assert release.release_gate_status(s, "refund_agent", vid, active_version_id=act.version_id) is None
    set_active(factory, SAFE_NO_CAP.model_copy(update={"max_retries": 2}))  # someone changed the active config
    with session_scope(factory) as s:
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        assert act.version_id != base_vid
        with pytest.raises(ExecutionRequestError) as exc:
            reg.promote(s, "refund_agent", vid, expected_revision=act.revision, actor="reviewer")
        assert exc.value.status_code == 409 and exc.value.details["code"] == "release_baseline_changed"
        after, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        assert after.version_id == act.version_id  # nothing was promoted


def test_ui_approval_route_enforces_gate(migrated, factory) -> None:
    """The normal UI path (POST /promotions with a job id) is refused for a blocked job and allowed for an
    eligible one: the guard lives in the registry, not in the frontend."""
    app = __import__("app.main", fromlist=["create_app"]).create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        f = app.state.session_factory
        src = c.post("/api/v3/refund/run", json={"case_key": "rf-expired", "config": {}}).json()["trace_id"]
        blocked = submit_and_run(f, src)
        act = c.get("/api/agents/refund_agent/active-configuration").json()
        r = c.post("/api/agents/refund_agent/promotions", json={"autopilot_job_id": blocked, "expected_revision": act["revision"]})
        assert r.status_code == 409
        base_vid = set_active(f, SAFE_NO_CAP)
        src2 = c.post("/api/v3/refund/run", json={"case_key": "rf-wrong-amount"}).json()["trace_id"]
        ok_job = submit_and_run(f, src2)
        act = c.get("/api/agents/refund_agent/active-configuration").json()
        assert act["version_id"] == base_vid
        r = c.post("/api/agents/refund_agent/promotions", json={"autopilot_job_id": ok_job, "expected_revision": act["revision"],
                                                                "actor": "reviewer"})
        assert r.status_code == 200, r.text
