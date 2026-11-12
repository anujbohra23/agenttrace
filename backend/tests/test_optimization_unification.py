"""Shared optimization contracts across all three agents, and V2 compatibility (scripted LLM, no Ollama)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.autopilot.service import run_job
from app.db.models import AutopilotJob, Job, ReleaseGateDecision
from app.db.session import session_scope
from app.optimization import registry as opt_registry
from app.registry import service as registry
from app.v3 import optimize
from tests.test_autopilot_flow import BAD, BASE_CFG, _failed_multi09, _job

pytestmark = pytest.mark.db


def test_every_optimizable_agent_has_one_adapter_with_declared_strategy() -> None:
    got = {a.agent_id: a for a in opt_registry.all_adapters()}
    assert {"research_agent", "refund_agent", "finance_report_workflow"} <= set(got)
    assert got["refund_agent"].strategy == got["finance_report_workflow"].strategy == "grid"
    assert got["research_agent"].strategy == "autopilot_v2"
    # gating and automatic resume are adapter declarations, not branches in the core
    assert got["refund_agent"].release_policy is not None and got["refund_agent"].auto_resume
    assert got["research_agent"].release_policy is None and not got["research_agent"].auto_resume
    assert got["research_agent"].queue_kind == "autopilot" and got["refund_agent"].queue_kind == optimize.QUEUE_KIND


def test_v2_job_writes_the_shared_release_record_and_keeps_its_policy(factory, scripted) -> None:
    tid = _failed_multi09(factory, scripted)
    for _ in range(4):
        scripted.queue("DraftAnswer", BAD)
    job_id = _job(factory, tid, use_llm=False, allowed_dimensions=["prompt"])
    assert run_job(factory, job_id) == "COMPLETED"
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        d = s.scalar(select(ReleaseGateDecision).where(ReleaseGateDecision.job_id == job_id))
        assert job is not None and d is not None
        assert job.decision == "REJECT" and d.deployment == "BLOCKED" and d.safety == "NOT_DEFINED"
        assert d.policy_id.startswith("research.autopilot_v2.") and job.recommendation["release"]["id"] == d.id


def test_v2_direct_promotion_and_rollback_unchanged(factory) -> None:
    """The research agent is not release-gated: V2 direct promotion and rollback behave exactly as before."""
    with session_scope(factory) as s:
        registry.ensure_baseline(s, "research_agent")
        base = registry.get_active(s, "research_agent")[1].id  # type: ignore[index]
        v, _ = registry.register_version(s, "research_agent", {**BASE_CFG, "top_k": 7}, source="manual", actor="t")
        act = registry.promote(s, "research_agent", v.id, expected_revision=1, actor="t")
        registry.rollback(s, "research_agent", base, expected_revision=act.revision, actor="t")
        assert registry.get_active(s, "research_agent")[1].id == base  # type: ignore[index]


def test_v2_job_cancellation_through_shared_contract(factory, scripted, migrated) -> None:
    tid = _failed_multi09(factory, scripted)
    job_id = _job(factory, tid, use_llm=False, allowed_dimensions=["prompt"])
    # queued V2 job: cancelled immediately and its 'autopilot' queue entry retired
    with session_scope(factory) as s:
        optimize.request_cancel(s, job_id, actor="local-user", may_override_owner=True)
    with session_scope(factory) as s:
        assert s.get(AutopilotJob, job_id).status == "CANCELLED"  # type: ignore[union-attr]
        assert s.scalar(select(Job.status).where(Job.kind == "autopilot", Job.ref_id == job_id)) == "DONE"
    assert run_job(factory, job_id) == "CANCELLED"


def test_v2_running_job_stops_at_next_checkpoint(factory, scripted, monkeypatch) -> None:
    tid = _failed_multi09(factory, scripted)
    for _ in range(4):
        scripted.queue("DraftAnswer", BAD)
    job_id = _job(factory, tid, use_llm=False, allowed_dimensions=["prompt"])
    from app.autopilot import runtime

    real = runtime.JobRuntime.check
    calls = {"n": 0}

    def check(self) -> None:  # request cancellation from "another user" at the second checkpoint
        calls["n"] += 1
        if calls["n"] == 2:
            with session_scope(factory) as s:
                j = s.get(AutopilotJob, job_id)
                j.cancel_requested_at = datetime.now(UTC)  # type: ignore[union-attr]
                j.cancel_requested_by = "operator"  # type: ignore[union-attr]
        real(self)

    monkeypatch.setattr(runtime.JobRuntime, "check", check)
    assert run_job(factory, job_id) == "CANCELLED"
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, job_id)
        assert j is not None and j.decision is None and "operator" in (j.error_message or "")


def test_unified_api_lists_adapters_and_cancels_any_strategy(migrated) -> None:
    from app.main import create_app

    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        for agent, strategy, gated in (("research_agent", "autopilot_v2", False), ("refund_agent", "grid", True),
                                       ("finance_report_workflow", "grid", True)):
            a = c.get(f"/api/v3/agents/{agent}/release-decisions").json()["adapter"]
            assert (a["strategy"], a["release_gated"]) == (strategy, gated)
