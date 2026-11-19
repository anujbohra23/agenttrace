"""M1 PR 4: one read-only promotability check shared by the UI and approval enforcement; stale recommendations;
missing release gates; concurrent approvals. Release-gated jobs are real refund optimizations (the release-gate suite's
fixtures); the V2 (non-gated) path uses a minimal research-agent job."""

from __future__ import annotations

import dataclasses
import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.autopilot.review import MSG_BASELINE, approve_job, job_promotability
from app.core.ids import new_id, stable_hash
from app.db.models import (
    AutopilotCandidate,
    AutopilotJob,
    ConfigAuditEvent,
    ReleaseGateDecision,
    Trace,
)
from app.db.session import session_scope
from app.execution.service import ExecutionRequestError
from app.main import create_app
from app.optimization import registry as opt_registry
from app.registry import service as reg
from refund_agent.policies import seed_policies
from refund_agent.runner import case_by_key, run_case
from tests.test_release_gates import SAFE_NO_CAP, set_active, submit_and_run


def _eligible(factory, base_vid: str | None = None) -> tuple[str, str]:
    """A real refund optimization that ends RECOMMEND / AWAITING_REVIEW with an ELIGIBLE release decision."""
    with session_scope(factory) as s:
        seed_policies(s)
    if base_vid is None:
        base_vid = set_active(factory, SAFE_NO_CAP)
    src = run_case(factory, case_by_key("rf-wrong-amount"), SAFE_NO_CAP)["trace_id"]
    return submit_and_run(factory, src), base_vid


def _job(factory, jid: str) -> dict[str, Any]:
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        assert j is not None
        return {"status": j.status, "decision": j.decision, "recommendation": j.recommendation, "review": j.review}


def _promotability(factory, jid: str):
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        assert j is not None
        return job_promotability(s, j)


def _approve(factory, jid: str, actor: str = "reviewer"):
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        assert j is not None
        act, _ = reg.get_active(s, j.agent_id)  # type: ignore[misc]
        return approve_job(s, jid, expected_revision=act.revision, actor=actor)


def _approve_outcome(factory, jid: str) -> tuple[bool, int | None, str | None, str | None]:
    try:
        _approve(factory, jid)
        return True, None, None, None
    except ExecutionRequestError as exc:
        details = exc.details if isinstance(exc.details, dict) else {}  # validation errors carry a list
        return False, exc.status_code, details.get("code"), str(exc)


# ---- release-gated jobs ---------------------------------------------------------------------------------------------

def test_eligible_recommendation_is_promotable_and_approval_agrees(factory) -> None:
    jid, _ = _eligible(factory)
    p = _promotability(factory, jid)
    assert p.promotable and not p.stale and p.code is None
    assert p.candidate_version_id == _job(factory, jid)["recommendation"]["version_id"]
    assert _approve_outcome(factory, jid)[0] is True
    # once approved it is no longer awaiting review: not promotable, and not "stale" either
    after = _promotability(factory, jid)
    assert (after.promotable, after.code, after.stale) == (False, "not_awaiting_review", False)


def test_missing_release_gate_is_not_promotable_and_history_is_not_rewritten(factory) -> None:
    jid, _ = _eligible(factory)
    with session_scope(factory) as s:  # the shape of the legacy jobs: RECOMMEND/AWAITING_REVIEW, no release decision
        s.execute(delete(ReleaseGateDecision).where(ReleaseGateDecision.job_id == jid))
    before = _job(factory, jid)
    p = _promotability(factory, jid)
    assert (p.promotable, p.code, p.stale) == (False, "release_gate_missing", True)
    ok, status, code, message = _approve_outcome(factory, jid)
    assert (ok, status, code) == (False, 409, "release_gate_missing") and message == p.message
    assert _job(factory, jid) == before  # status, decision, recommendation and review are untouched
    with session_scope(factory) as s:  # the refusal is still audited, as before
        assert s.scalar(select(func.count()).select_from(ConfigAuditEvent).where(
            ConfigAuditEvent.job_id == jid, ConfigAuditEvent.event == "promotion_blocked")) == 1


def test_changed_release_policy_makes_the_recommendation_stale(factory, monkeypatch) -> None:
    jid, _ = _eligible(factory)
    a = opt_registry.get("refund_agent")
    assert a is not None and a.release_policy is not None
    stricter = a.release_policy.model_copy(update={"version": 2, "min_quality": "IMPROVED"})
    monkeypatch.setitem(opt_registry._ADAPTERS, "refund_agent", dataclasses.replace(a, release_policy=stricter))
    p = _promotability(factory, jid)
    assert (p.promotable, p.code, p.stale) == (False, "release_policy_changed", True)
    ok, status, code, message = _approve_outcome(factory, jid)
    assert (ok, status, code, message) == (False, 409, "release_policy_changed", p.message)


def test_second_recommendation_from_the_same_baseline_becomes_stale_after_the_first_is_approved(factory) -> None:
    first, base = _eligible(factory)
    second, _ = _eligible(factory, base_vid=base)
    assert _promotability(factory, first).promotable and _promotability(factory, second).promotable
    assert _approve_outcome(factory, first)[0] is True
    p = _promotability(factory, second)
    assert (p.promotable, p.code, p.stale) == (False, "baseline_not_active", True)
    ok, status, _code, message = _approve_outcome(factory, second)
    assert (ok, status, message) == (False, 409, MSG_BASELINE) and message == p.message
    assert _job(factory, second)["status"] == "AWAITING_REVIEW"  # derived on read; not rewritten


def test_ui_payloads_carry_the_backend_promotability(factory, migrated) -> None:
    jid, _ = _eligible(factory)
    with session_scope(factory) as s:
        s.execute(delete(ReleaseGateDecision).where(ReleaseGateDecision.job_id == jid))
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        detail = c.get(f"/api/v3/optimizations/{jid}").json()
        listed = next(j for j in c.get("/api/v3/optimizations").json()["items"] if j["job_id"] == jid)
        for payload in (detail, listed):
            assert payload["status"] == "AWAITING_REVIEW"  # as recorded
            assert payload["promotability"]["promotable"] is False
            assert payload["promotability"]["code"] == "release_gate_missing" and payload["promotability"]["stale"]
        act = c.get("/api/agents/refund_agent/active-configuration").json()
        r = c.post("/api/agents/refund_agent/promotions", json={"autopilot_job_id": jid,
                                                                "expected_revision": act["revision"]})
        assert r.status_code == 409 and r.json()["error"]["message"] == detail["promotability"]["message"]


def test_concurrent_approvals_promote_exactly_once(factory) -> None:
    first, base = _eligible(factory)
    second, _ = _eligible(factory, base_vid=base)
    with session_scope(factory) as s:
        act, _ = reg.get_active(s, "refund_agent")  # type: ignore[misc]
        rev = act.revision
    results: list[Any] = []
    barrier = threading.Barrier(3)

    def approve(jid: str) -> None:
        barrier.wait()
        try:
            with session_scope(factory) as s:
                approve_job(s, jid, expected_revision=rev, actor="reviewer")
            results.append(("ok", jid))
        except ExecutionRequestError as exc:
            results.append((exc.status_code, jid))

    threads = [threading.Thread(target=approve, args=(j,)) for j in (first, second, first)]  # first is approved twice
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    wins = [r for r in results if r[0] == "ok"]
    assert len(wins) == 1 and sorted(r[0] for r in results if r[0] != "ok") == [409, 409], results
    with session_scope(factory) as s:
        promoted = s.scalar(select(func.count()).select_from(ConfigAuditEvent).where(
            ConfigAuditEvent.agent_id == "refund_agent", ConfigAuditEvent.event == "promoted",
            ConfigAuditEvent.job_id.in_([first, second])))
        approved = s.scalar(select(func.count()).select_from(AutopilotJob).where(
            AutopilotJob.id.in_([first, second]), AutopilotJob.status == "COMPLETED"))
        act, cur = reg.get_active(s, "refund_agent")  # type: ignore[misc]
    assert promoted == 1 and approved == 1 and act.revision == rev + 1 and cur.id != base


# ---- V2 (not release-gated) -----------------------------------------------------------------------------------------

def _v2_job(factory) -> str:
    with session_scope(factory) as s:
        _act, cur = reg.get_active(s, "research_agent")  # type: ignore[misc]
        tid = new_id()
        s.add(Trace(id=tid, agent_id="research_agent", agent_version="1", name="source", status="COMPLETED",
                    started_at=datetime.now(UTC), config={}))
        s.flush()
        jid = new_id()
        s.add(AutopilotJob(id=jid, agent_id="research_agent", source_trace_id=tid, goal="fix_failure",
                           allowed_dimensions=["retrieval"], budget={}, policy={}, baseline_config=dict(cur.config),
                           baseline_version_id=cur.id, status="AWAITING_REVIEW", decision="RECOMMEND"))
        s.flush()
        cfg = {**cur.config, "top_k": 7}
        s.add(AutopilotCandidate(id=new_id(), job_id=jid, name="top_k=7", role="candidate", config=cfg,
                                 config_hash=stable_hash(cfg), status="recommended"))
        return jid


def test_v2_recommendation_becomes_stale_when_the_active_config_changes(factory) -> None:
    jid = _v2_job(factory)
    p = _promotability(factory, jid)
    assert p.promotable and p.candidate_version_id is None  # approval would register a new version
    with session_scope(factory) as s:  # someone activates a different research-agent configuration
        act, cur = reg.get_active(s, "research_agent")  # type: ignore[misc]
        v, _ = reg.register_version(s, "research_agent", {**cur.config, "top_k": 9}, source="manual", actor="t")
        reg.promote(s, "research_agent", v.id, expected_revision=act.revision, actor="t")
    p = _promotability(factory, jid)
    assert (p.promotable, p.code, p.stale) == (False, "baseline_not_active", True)
    ok, status, _c, message = _approve_outcome(factory, jid)
    assert (ok, status, message) == (False, 409, MSG_BASELINE)


@pytest.mark.parametrize("status,decision", [("COMPLETED", "RECOMMEND"), ("AWAITING_REVIEW", "REJECT"),
                                             ("FAILED", None)])
def test_jobs_not_awaiting_review_are_not_promotable_and_not_stale(factory, status, decision) -> None:
    jid = _v2_job(factory)
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        assert j is not None
        j.status, j.decision = status, decision
    p = _promotability(factory, jid)
    assert (p.promotable, p.code, p.stale) == (False, "not_awaiting_review", False)
    ok, status_code, _c, message = _approve_outcome(factory, jid)
    assert (ok, status_code, message) == (False, 409, p.message)


def test_invalid_candidate_config_is_reported_exactly_as_approval_fails(factory) -> None:
    jid = _v2_job(factory)
    with session_scope(factory) as s:  # e.g. a config that predates a stricter config schema
        c = s.scalar(select(AutopilotCandidate).where(AutopilotCandidate.job_id == jid))
        assert c is not None
        c.config = {**c.config, "not_a_knob": 1}
    p = _promotability(factory, jid)
    assert (p.promotable, p.code, p.stale) == (False, "candidate_invalid", True)
    ok, _status, _c, message = _approve_outcome(factory, jid)
    assert ok is False and message == p.message == "invalid configuration"

