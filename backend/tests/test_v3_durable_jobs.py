"""Durable generalized optimization: queue execution, crash recovery and resume, cancellation, budgets,
idempotent and concurrent submission. Uses the finance workflow (fast, read-only) unless stated."""

from __future__ import annotations

import dataclasses
import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.db.models import AutopilotCaseResult, AutopilotEvent, AutopilotJob, Job, Trace
from app.db.session import session_scope
from app.execution import jobs as queue
from app.main import build_worker
from app.v3 import optimize
from app.v3.adapters_install import install_all
from finance_workflow.config import FinanceWorkflowConfig
from finance_workflow.runner import case_by_key, run_case

install_all()
AGENT = "finance_report_workflow"
_REAL_RUN = optimize._SPECS[AGENT].run  # the adapter's real sandbox run, before any test wrapping


class Crash(BaseException):
    """Stands in for the process dying: not an Exception, so nothing inside the job can catch it."""


@pytest.fixture
def src(factory) -> str:
    return run_case(factory, case_by_key("fw-kestrel"), FinanceWorkflowConfig())["trace_id"]


def submit(factory, src: str, **kw) -> str:
    with session_scope(factory) as s:
        j, _ = optimize.submit_job(s, AGENT, source_trace_id=src, owner=kw.pop("owner", "alice"), **kw)
        return j.id


def job(factory, jid: str) -> AutopilotJob:
    with session_scope(factory) as s:
        j = s.get(AutopilotJob, jid)
        assert j is not None
        s.expunge(j)
        return j


def counting_spec(monkeypatch, *, crash_after: int | None = None, on_call=None) -> list[str]:
    """Wrap the adapter's sandbox run to count real case executions (and optionally crash)."""
    spec = optimize.get_spec(AGENT)
    assert spec is not None
    calls: list[str] = []
    real = _REAL_RUN

    def run(factory, case_key, cfg, *, job_id=None):
        if crash_after is not None and len(calls) >= crash_after:
            raise Crash()
        calls.append(case_key)
        if on_call:
            on_call(len(calls), job_id)
        return real(factory, case_key, cfg, job_id=job_id)

    monkeypatch.setitem(optimize._SPECS, AGENT, dataclasses.replace(spec, run=run))
    return calls


def test_submission_is_async_and_executed_by_the_worker(factory, src) -> None:
    jid = submit(factory, src)
    assert job(factory, jid).status == "PENDING"
    with session_scope(factory) as s:
        q = s.scalar(select(Job).where(Job.kind == optimize.QUEUE_KIND, Job.ref_id == jid))
        assert q is not None and q.status == "PENDING"
    worker = build_worker(factory)
    assert worker.run_once(queue.BATCH_KINDS)  # the batch lane picks it up
    j = job(factory, jid)
    assert j.status == "COMPLETED" and j.decision is not None and j.progress.get("done")
    with session_scope(factory) as s:
        assert s.scalar(select(Job.status).where(Job.kind == optimize.QUEUE_KIND, Job.ref_id == jid)) == "DONE"
        kinds = [e.stage for e in s.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == jid))]
    assert {"queued", "baseline", "rung1", "combine", "holdout", "decision"} <= set(kinds)


def test_idempotent_and_single_active_job(factory, src) -> None:
    a = submit(factory, src, idempotency_key="k-1")
    assert submit(factory, src, idempotency_key="k-1") == a  # same key: same job
    with pytest.raises(optimize.ActiveJobExists):
        submit(factory, src, idempotency_key="k-2")
    with pytest.raises(ValueError, match="different request"):
        other = run_case(factory, case_by_key("fw-vela"), FinanceWorkflowConfig())["trace_id"]
        submit(factory, other, idempotency_key="k-1")


def test_concurrent_submissions_create_one_job(factory, src) -> None:
    results: list[object] = []
    barrier = threading.Barrier(6)

    def go(i: int) -> None:
        barrier.wait()
        try:
            results.append(submit(factory, src, idempotency_key=f"race-{i}"))
        except Exception as exc:  # every outcome is asserted below
            results.append(exc)

    ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    created = [r for r in results if isinstance(r, str)]
    others = [r for r in results if not isinstance(r, str | optimize.ActiveJobExists)]
    assert others == [] and len(created) == 1 and len(results) == 6
    with session_scope(factory) as s:
        n = s.scalar(select(func.count()).select_from(AutopilotJob).where(
            AutopilotJob.agent_id == AGENT, AutopilotJob.status.in_(["PENDING", "RUNNING"])))
    assert n == 1


def _crash_while_claimed(factory, jid: str, monkeypatch, crash_after: int) -> None:
    with session_scope(factory) as s:
        claimed = queue.claim_next(s, "dead-worker", queue.BATCH_KINDS, lease_s=60)
        assert claimed is not None and claimed.ref_id == jid
    counting_spec(monkeypatch, crash_after=crash_after)
    with pytest.raises(Crash):
        optimize.run_job(factory, jid)
    with session_scope(factory) as s:  # the dead worker never renews its lease
        s.execute(update(Job).where(Job.ref_id == jid).values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        # a sandbox case run that was cut off mid-way leaves a RUNNING trace behind
        s.add(Trace(id=f"{jid[:16]}{crash_after:04d}{datetime.now(UTC).microsecond:06d}dddddd", agent_id=AGENT, agent_version="1", name="cut off", status="RUNNING",
                    started_at=datetime.now(UTC), attributes={"v3_optimizer_job": jid}, config={}))


def test_crash_recovery_resumes_without_redoing_work(factory, src, monkeypatch) -> None:
    # reference: an uninterrupted job
    ref = submit(factory, src)
    assert build_worker(factory).run_once(queue.BATCH_KINDS)  # through the queue, so its entry is DONE
    ref_job = job(factory, ref)

    jid = submit(factory, run_case(factory, case_by_key("fw-kestrel"), FinanceWorkflowConfig())["trace_id"])
    _crash_while_claimed(factory, jid, monkeypatch, crash_after=20)
    with session_scope(factory) as s:
        persisted = s.scalar(select(func.count()).select_from(AutopilotCaseResult).where(AutopilotCaseResult.job_id == jid))
    assert persisted == 20 and job(factory, jid).status == "RUNNING"

    worker = build_worker(factory)
    assert worker.recover_expired() == 1
    assert job(factory, jid).status == "PENDING"  # auto-resume: sandbox-only adapter
    with session_scope(factory) as s:
        cut = s.scalars(select(Trace).where(Trace.name == "cut off")).all()
        assert cut and all(t.status == "FAILED" for t in cut)  # type: ignore[union-attr]  # never reported as completed

    calls = counting_spec(monkeypatch)
    assert worker.run_once(queue.BATCH_KINDS)
    done = job(factory, jid)
    assert done.status == ref_job.status and done.decision == ref_job.decision
    assert done.recommendation["diff"] == ref_job.recommendation["diff"]  # deterministic: same result as uninterrupted
    total = done.budget_used["case_runs"]
    assert len(calls) == total - 20  # only the missing case runs executed after the resume
    with session_scope(factory) as s:
        rows = s.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == jid)).all()
        assert len(rows) == total == len({(r.candidate_id, r.case_key, r.partition) for r in rows})  # no duplicates
        assert len({r.trace_id for r in rows}) == total  # every case run is its own sandbox trace
        msgs = [e.message for e in s.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == jid))]
    assert any("re-queued to resume" in m for m in msgs) and any("resumed: reusing 20" in m for m in msgs)


def test_attempt_limit_stops_automatic_resume(factory, src, monkeypatch) -> None:
    jid = submit(factory, src)
    worker = build_worker(factory)
    for _ in range(3):
        _crash_while_claimed(factory, jid, monkeypatch, crash_after=0)
        worker.recover_expired()
    j = job(factory, jid)
    assert j.status == "FAILED" and "not resumed automatically" in (j.error_message or "")


def test_cancel_running_job_stops_before_next_case(factory, src, monkeypatch) -> None:
    jid = submit(factory, src)

    def cancel_at_10(n: int, job_id: str | None) -> None:
        if n == 10:
            with session_scope(factory) as s:
                optimize.request_cancel(s, jid, actor="alice", may_override_owner=False)

    calls = counting_spec(monkeypatch, on_call=cancel_at_10)
    assert optimize.run_job(factory, jid) == "CANCELLED"
    j = job(factory, jid)
    assert j.status == "CANCELLED" and j.decision is None and len(calls) == 10
    assert j.recommendation["reasons"] == ["cancelled"]
    from app.db.models import ReleaseGateDecision

    with session_scope(factory) as s:
        assert s.scalar(select(func.count()).select_from(ReleaseGateDecision).where(ReleaseGateDecision.job_id == jid)) == 0
    # a cancelled job frees the agent for a new submission
    submit(factory, src)


def test_cancel_queued_job_and_ownership(factory, src) -> None:
    jid = submit(factory, src, owner="alice")
    with session_scope(factory) as s, pytest.raises(PermissionError):
        optimize.request_cancel(s, jid, actor="mallory", may_override_owner=False)
    with session_scope(factory) as s:
        optimize.request_cancel(s, jid, actor="alice", may_override_owner=False)
    assert job(factory, jid).status == "CANCELLED"
    with session_scope(factory) as s:
        assert s.scalar(select(Job.status).where(Job.ref_id == jid)) == "DONE"
    assert build_worker(factory).run_once(queue.BATCH_KINDS) is False  # nothing left to run
    with session_scope(factory) as s, pytest.raises(ValueError):
        optimize.request_cancel(s, jid, actor="alice", may_override_owner=False)


def test_budget_bounds_execution_and_blocks_release(factory, src, monkeypatch) -> None:
    calls = counting_spec(monkeypatch)
    jid = submit(factory, src, budget={"max_case_runs": 12})
    optimize.run_job(factory, jid)
    j = job(factory, jid)
    assert len(calls) <= 12 and j.budget_used["case_runs"] <= 12
    assert j.decision == "NEEDS_MORE_EVIDENCE" and j.recommendation["release"]["deployment"] == "BLOCKED"
    assert "budget" in (j.recommendation["budget_note"] or "")


def test_api_async_submit_cancel_and_events(migrated) -> None:
    from app.main import create_app

    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        src = c.post("/api/v3/workflow/run", json={"case_key": "fw-kestrel", "use_active": False}).json()["trace_id"]
        r = c.post(f"/api/v3/agents/{AGENT}/optimize", json={"source_trace_id": src}, headers={"Idempotency-Key": "ui-1"})
        assert r.status_code == 202 and r.json()["created"]
        jid = r.json()["job_id"]
        again = c.post(f"/api/v3/agents/{AGENT}/optimize", json={"source_trace_id": src}, headers={"Idempotency-Key": "ui-1"})
        assert again.status_code == 202 and again.json() == {**r.json(), "created": False}
        dup = c.post(f"/api/v3/agents/{AGENT}/optimize", json={"source_trace_id": src})
        assert dup.status_code == 409 and dup.json()["error"]["code"] == "job_already_active"
        ev = c.get(f"/api/v3/optimizations/{jid}/events").json()
        assert ev["status"] == "PENDING" and ev["events"]
        last = ev["events"][-1]["id"]
        optimize.run_job(app.state.session_factory, jid)
        ev2 = c.get(f"/api/v3/optimizations/{jid}/events?after={last}").json()
        assert ev2["status"] == "COMPLETED" and all(e["id"] > last for e in ev2["events"]) and ev2["progress"]["done"]
        assert c.post(f"/api/v3/optimizations/{jid}/cancel").status_code == 409  # already finished
        r2 = c.post(f"/api/v3/agents/{AGENT}/optimize", json={"source_trace_id": src}).json()["job_id"]
        cx = c.post(f"/api/v3/optimizations/{r2}/cancel")
        assert cx.status_code == 200 and cx.json()["status"] == "CANCELLED"
