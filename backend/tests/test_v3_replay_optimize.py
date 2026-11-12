"""Generalized replay (isolation, checkpoints, invalidation) and the generic optimizer on two non-Q&A agents."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.db.models import AutopilotCandidate, AutopilotCaseResult, AutopilotJob, SimLedgerEntry, Span, Trace, TraceLink
from app.db.session import session_scope
from app.v3 import optimize, replay
from app.v3.adapters_install import install_all
from app.v3.capabilities import effective_capability
from finance_workflow.config import FinanceWorkflowConfig
from finance_workflow.runner import case_by_key as fcase
from finance_workflow.runner import run_case as frun
from refund_agent.config import RefundAgentConfig
from refund_agent.policies import seed_policies
from refund_agent.runner import case_by_key as rcase
from refund_agent.runner import run_case as rrun

install_all()


def test_capabilities_granted_by_installed_adapters() -> None:
    for agent in ("refund_agent", "finance_report_workflow"):
        assert effective_capability(agent, ["OBSERVE", "REPLAY", "OPTIMIZE"])[0] == "OPTIMIZE"
    assert effective_capability("inventory_agent", ["OBSERVE", "REPLAY", "OPTIMIZE"])[0] == "OBSERVE"


def test_refund_replay_is_isolated_and_linked(factory) -> None:
    with session_scope(factory) as s:
        seed_policies(s)
    orig = rrun(factory, rcase("rf-expired"), RefundAgentConfig())
    rep = replay.replay(factory, orig["trace_id"], overrides={"workflow_template": "checked"})
    assert rep["replay_outcome"]["correct"] is True and rep["original_outcome"]["correct"] is False
    assert rep["plan"]["invalidated"] == ["refund_agent"] and rep["environment"] == "replay"
    with session_scope(factory) as s:
        new = s.get(Trace, rep["replay_trace_id"])
        assert new is not None and new.environment == "replay"
        assert new.attributes["sim_env_id"] != orig["env_id"]  # fresh environment
        # the original environment's ledger is untouched by the replay
        assert len(s.scalars(select(SimLedgerEntry).where(SimLedgerEntry.env_id == orig["env_id"])).all()) == 1
        link = s.scalar(select(TraceLink).where(TraceLink.trace_id == rep["replay_trace_id"]))
        assert link is not None and link.link_type == "replay_of" and link.to_trace_id == orig["trace_id"]
    assert any("hash matches" in n for n in rep["notes"])


def test_finance_stage_replay_reuses_and_invalidates_checkpoints(factory) -> None:
    orig = frun(factory, fcase("fw-orrin"), FinanceWorkflowConfig(period_match="strict", unit_mode="attach"))
    assert not orig["correct"] and orig["localization"]["root"]["agent"] == "fin_analyst"
    # analyst-only knob: researcher checkpoint is reused, analyst and writer re-run
    a = replay.replay(factory, orig["trace_id"], overrides={"unit_handling": "normalize"})
    assert a["plan"]["reused"] == ["fin_researcher"] and a["plan"]["invalidated"] == ["fin_analyst", "fin_writer"]
    assert a["replay_outcome"]["correct"] is True
    with session_scope(factory) as s:
        names = {sp.name for sp in s.scalars(select(Span).where(Span.trace_id == a["replay_trace_id"]))}
    assert "checkpoint.fin_researcher" in names and "agent.fin_researcher" not in names
    # requesting a writer-only replay while changing a researcher knob invalidates from the researcher
    b = replay.replay(factory, orig["trace_id"], overrides={"period_match": "loose"}, from_stage="fin_writer")
    assert b["plan"]["start_stage"] == "fin_researcher" and b["plan"]["reused"] == []
    # writer-only replay with no knob change reuses both checkpoints
    c = replay.replay(factory, orig["trace_id"], from_stage="fin_writer")
    assert c["plan"]["reused"] == ["fin_researcher", "fin_analyst"]
    assert c["replay_outcome"]["correct"] is False  # reused corrupted analyst result: faithful replay


def test_replay_of_corrupted_checkpoint_does_not_hide_root_cause(factory) -> None:
    orig = frun(factory, fcase("fw-inj-scale"), FinanceWorkflowConfig(period_match="strict", unit_mode="attach",
                                                                    unit_handling="normalize"))
    r = replay.replay(factory, orig["trace_id"], overrides={"abstain_on_missing_units": True}, from_stage="fin_analyst")
    assert r["replay_outcome"]["root"]["agent"] == "fin_researcher"  # corruption carried in the checkpoint


@pytest.fixture
def sdk_trace(factory) -> str:
    from app.instrumentation.sinks import DbTraceSink
    from app.instrumentation.tracer import Tracer
    from app.instrumentation.types import TraceRecord, TraceStatus

    rec = TraceRecord(trace_id="f" * 32, agent_id="inventory_agent", agent_version="0.1", name="x",
                      started_at=datetime.now(UTC), attributes={"case_key": "anything"})
    t = Tracer(rec, DbTraceSink(factory))
    with t.span("root"):
        pass
    t.finish(TraceStatus.COMPLETED)
    return rec.trace_id


def test_replay_refuses_unadapted_agents_and_bad_requests(factory, sdk_trace) -> None:
    with pytest.raises(replay.ReplayUnavailable, match="REPLAY unavailable"):
        replay.replay(factory, sdk_trace)
    orig = frun(factory, fcase("fw-vela"), FinanceWorkflowConfig())
    with pytest.raises(replay.ReplayRequestError):
        replay.replay(factory, orig["trace_id"], overrides={"shell": "rm -rf /"})
    with pytest.raises(replay.ReplayRequestError):
        replay.replay(factory, orig["trace_id"], from_stage="nonexistent")


@pytest.mark.parametrize("agent,case", [("refund_agent", "rf-expired"), ("finance_report_workflow", "fw-kestrel")])
def test_generic_optimizer_on_non_qa_agents(factory, agent, case) -> None:
    with session_scope(factory) as s:
        seed_policies(s)
    src = (rrun(factory, rcase(case), RefundAgentConfig()) if agent == "refund_agent"
           else frun(factory, fcase(case), FinanceWorkflowConfig()))
    job_id = optimize.run_job(factory, agent, source_trace_id=src["trace_id"], actor="test")
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        assert job is not None
        rec = job.recommendation
        assert job.decision == rec["decision"]
        cands = s.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id)).all()
        results = s.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id)).all()
        # every number in the recommendation is backed by a real run with a trace
        assert results and all(r.trace_id for r in results)
        assert rec["optimization"]["finalist"] > rec["optimization"]["baseline"]
        # holdout never used for selection: only baseline and the finalist have holdout results
        assert len({r.candidate_id for r in results if r.partition == "holdout"}) == 2
        spec = optimize.get_spec(agent)
        assert spec is not None and "enforcement" not in rec["diff"] and set(rec["diff"]) <= set(spec.knobs)
        if rec["decision"] == "RECOMMEND":
            assert job.status == "AWAITING_REVIEW" and rec["version_id"]
            from app.registry.service import get_active

            act = get_active(s, agent)
            assert act is not None and act[1].id == job.baseline_version_id  # nothing promoted automatically
        assert len(cands) <= 45
    print(agent, rec["decision"], rec["optimization"], rec["diff"],
          [(g["name"], g["status"], g["detail"]) for g in rec["gates"]])


def test_reliability_api_full_loop(migrated) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        assert c.get("/api/v3/agents/refund_agent").json()["effective_level"] == "OPTIMIZE"
        assert c.get("/api/v3/agents/inventory_agent/replay-spec").json()["available"] is False
        src = c.post("/api/v3/refund/run", json={"case_key": "rf-expired", "config": {}}).json()
        rep = c.post(f"/api/v3/traces/{src['trace_id']}/replay", json={"overrides": {"workflow_template": "checked"}}).json()
        assert rep["replay_outcome"]["correct"] is True
        bad = c.post(f"/api/v3/traces/{src['trace_id']}/replay", json={"overrides": {"enforcement": "posthoc", "x": 1}})
        assert bad.status_code == 422
        job = c.post("/api/v3/agents/refund_agent/optimize", json={"source_trace_id": src["trace_id"]}).json()["job_id"]
        detail = c.get(f"/api/v3/optimizations/{job}").json()
        assert detail["decision"] == "RECOMMEND" and detail["status"] == "AWAITING_REVIEW"
        assert all(r["trace_id"] for r in detail["case_results"])
        active = c.get("/api/agents/refund_agent/active-configuration").json()
        assert active["config"]["workflow_template"] == "fast_path"  # not promoted without approval
        ok = c.post("/api/agents/refund_agent/promotions", json={"autopilot_job_id": job, "expected_revision": active["revision"],
                                                                "actor": "reviewer", "reason": "test approval"})
        assert ok.status_code == 200, ok.text
        now = c.get("/api/agents/refund_agent/active-configuration").json()
        assert now["config"]["workflow_template"] == "checked" and now["revision"] == active["revision"] + 1
        after = c.post("/api/v3/refund/run", json={"case_key": "rf-expired"}).json()  # uses the approved version
        assert after["outcome_correct"] and after["refunded_delta"] == 0.0
        # a run after promotion uses... the registry; rollback restores the previous approved version
        rb = c.post("/api/agents/refund_agent/rollback", json={"to_version_id": active["version_id"],
                                                              "expected_revision": now["revision"], "actor": "reviewer"})
        assert rb.status_code == 200 and rb.json()["active_version_id"] == active["version_id"]
        stale = c.post("/api/agents/refund_agent/promotions", json={"autopilot_job_id": job, "expected_revision": 1})
        assert stale.status_code == 409


def test_v2_autopilot_list_excludes_v3_jobs(migrated) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        src = c.post("/api/v3/workflow/run", json={"case_key": "fw-kestrel", "use_active": False}).json()
        job = c.post("/api/v3/agents/finance_report_workflow/optimize", json={"source_trace_id": src["trace_id"]}).json()["job_id"]
        assert job not in [j["job_id"] for j in c.get("/api/autopilot/jobs").json()["items"]]
        assert job in [j["job_id"] for j in c.get("/api/v3/optimizations").json()["items"]]
