"""M1 PR 2: worker separation. Ownership-checked completion, database-clock leases, heartbeats, graceful shutdown,
cooperative cancellation, hung jobs, the worker registry, migration-aware readiness, and real worker processes."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text, update

from app.core import migrations
from app.db.models import AutopilotCaseResult, Execution, Job, Trace, WorkerInstance
from app.db.session import session_scope
from app.execution import jobs, worker_registry
from app.execution.ownership import (
    MAX_RUNTIME,
    OWNERSHIP_LOST,
    SHUTDOWN,
    JobAbandoned,
    JobLease,
    check_cancelled,
    current_lease,
    ensure_owner,
)
from app.execution.service import create_execution, run_execution
from app.execution.worker import Worker
from app.main import build_worker, create_app

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent


def _wait(pred, timeout: float = 10.0, every: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(every)
    return pred()


def _enqueue(factory, ref: str, kind: str = "execution") -> int:
    with session_scope(factory) as s:
        jobs.enqueue(s, kind, ref)
        return s.scalar(select(Job.id).where(Job.kind == kind, Job.ref_id == ref))  # type: ignore[return-value]


def _job(factory, job_id: int) -> Job:
    with session_scope(factory) as s:
        j = s.get(Job, job_id)
        assert j is not None
        s.expunge(j)
        return j


def _lease_in_future(factory, job_id: int) -> bool:
    with session_scope(factory) as s:
        return bool(s.scalar(select(Job.lease_expires_at > func.now()).where(Job.id == job_id)))


def _expire(factory, job_id: int) -> None:
    with session_scope(factory) as s:
        s.execute(update(Job).where(Job.id == job_id).values(lease_expires_at=func.now() - text("interval '1 second'")))


class Recorder:
    """Fake interrupt handler: records the refs it was called for (like the real ones, it is idempotent)."""

    def __init__(self) -> None:
        self.refs: list[str] = []

    def __call__(self, factory, ref: str) -> None:
        self.refs.append(ref)


def _worker(factory, handler, interrupt=None, **kw) -> Worker:
    return Worker(factory, handlers={"execution": handler}, interrupt_handlers={"execution": interrupt or Recorder()},
                  **kw)


def _run_in_thread(worker: Worker) -> threading.Thread:
    t = threading.Thread(target=worker.run_once, args=(jobs.INTERACTIVE_KINDS,), daemon=True)
    t.start()
    assert _wait(lambda: bool(worker.in_flight_ids()))
    return t


# ---- queue primitives ----------------------------------------------------------------------------------------------

def test_claim_returns_the_attempt_and_only_the_owner_can_complete(factory) -> None:
    jid = _enqueue(factory, "a" * 32)
    with session_scope(factory) as s:
        c = jobs.claim_next(s, "w-a", jobs.INTERACTIVE_KINDS, 30)
    assert c is not None and c.id == jid and c.attempt == 1
    with session_scope(factory) as s:
        assert jobs.complete(s, jid, owner=("w-b", 1)) is False      # another worker
        assert jobs.complete(s, jid, owner=("w-a", 2)) is False      # a different attempt
    assert _job(factory, jid).status == "RUNNING"
    with session_scope(factory) as s:
        assert jobs.complete(s, jid, owner=("w-a", 1)) is True
        assert jobs.complete(s, jid, owner=("w-a", 1)) is False      # already completed
    assert _job(factory, jid).status == "DONE"


def test_leases_use_the_database_clock_and_renew_only_running_jobs(factory) -> None:
    j1, j2 = _enqueue(factory, "b" * 32), _enqueue(factory, "c" * 32)
    w = _worker(factory, lambda f, r: None)
    with session_scope(factory) as s:
        c1 = jobs.claim_next(s, w.worker_id, jobs.INTERACTIVE_KINDS, 30)
        c2 = jobs.claim_next(s, w.worker_id, jobs.INTERACTIVE_KINDS, 30)
    assert c1 and c2 and {c1.id, c2.id} == {j1, j2}
    _expire(factory, j1)
    _expire(factory, j2)
    w._in_flight[j1] = JobLease(job_id=j1, kind="execution", ref_id="b" * 32, worker_id=w.worker_id, attempt=1)
    assert w.heartbeat_once() == {j1}  # j2 belongs to this worker id but is not running in this process
    assert _lease_in_future(factory, j1) and not _lease_in_future(factory, j2)
    with session_scope(factory) as s:  # the legacy form still renews every RUNNING job of the worker id
        assert jobs.heartbeat(s, w.worker_id, 30) == {j1, j2}


def test_heartbeat_flags_a_lost_lease_for_cooperative_cancellation(factory) -> None:
    jid = _enqueue(factory, "d" * 32)
    w = _worker(factory, lambda f, r: None)
    with session_scope(factory) as s:
        jobs.claim_next(s, "someone-else", jobs.INTERACTIVE_KINDS, 30)
    lease = JobLease(job_id=jid, kind="execution", ref_id="d" * 32, worker_id=w.worker_id, attempt=1)
    w._in_flight[jid] = lease
    assert w.heartbeat_once() == set()
    assert lease.cancel.is_set() and lease.reason == OWNERSHIP_LOST


# ---- ownership -----------------------------------------------------------------------------------------------------

def test_job_abandoned_cannot_be_swallowed_by_handler_error_paths() -> None:
    assert not issubclass(JobAbandoned, Exception)
    lease = JobLease(job_id=1, kind="execution", ref_id="x", worker_id="w", attempt=1)
    lease.request_stop(SHUTDOWN)
    token = current_lease.set(lease)
    try:
        with pytest.raises(JobAbandoned):
            try:
                check_cancelled()
            except Exception:  # what handlers do for their own failures
                pytest.fail("JobAbandoned must not be caught by `except Exception`")
    finally:
        current_lease.reset(token)
    check_cancelled()  # outside a claimed job: a no-op


def test_a_real_handler_writes_nothing_without_ownership(factory) -> None:
    with session_scope(factory) as s:
        ex, _ = create_execution(s, "retrieval_probe", {"question": "Where is Kestrel Island?"},
                                 {"retrieval_strategy": "bm25"})
        ex_id = ex.id
        jid = s.scalar(select(Job.id).where(Job.ref_id == ex_id))
    with session_scope(factory) as s:
        jobs.claim_next(s, "current-owner", jobs.INTERACTIVE_KINDS, 30)
    stale = JobLease(job_id=jid, kind="execution", ref_id=ex_id, worker_id="stale-worker", attempt=1)
    token = current_lease.set(stale)
    try:
        with pytest.raises(JobAbandoned):
            run_execution(factory, ex_id)
    finally:
        current_lease.reset(token)
    with session_scope(factory) as s:
        assert s.get(Execution, ex_id).status == "PENDING"  # type: ignore[union-attr]
        assert s.scalar(select(func.count()).select_from(Trace).where(Trace.execution_id == ex_id)) == 0
    assert stale.reason == OWNERSHIP_LOST


def test_stale_worker_cannot_overwrite_the_new_owners_result(factory) -> None:
    """Worker A stalls past its lease; B recovers the job, re-queues it (as V3 resume does), runs and completes it.
    When A wakes up, its guarded commit and its queue completion are both refused."""
    go = threading.Event()
    committed: list[tuple[str, int]] = []

    def handler(f, ref: str) -> None:
        lease = current_lease.get()
        assert lease is not None
        if lease.worker_id == a.worker_id:
            go.wait(10)
        with session_scope(f) as s:
            ensure_owner(s)
            committed.append((lease.worker_id, lease.attempt))

    def requeue(f, ref: str) -> None:
        with session_scope(f) as s:
            s.execute(update(Job).where(Job.ref_id == ref).values(status="PENDING", worker_id=None,
                                                                  lease_expires_at=None))

    jid = _enqueue(factory, "e" * 32)
    a = _worker(factory, handler)
    b = _worker(factory, handler, interrupt=requeue)
    t = _run_in_thread(a)
    _expire(factory, jid)                      # A missed its heartbeats
    assert b.recover_expired() == 1
    assert b.run_once(jobs.INTERACTIVE_KINDS)  # attempt 2, completes
    go.set()
    t.join(10)
    j = _job(factory, jid)
    assert committed == [(b.worker_id, 2)]
    assert j.status == "DONE" and j.worker_id == b.worker_id and j.attempts == 2


def test_stale_completion_after_recovery_does_not_mark_the_job_done(factory) -> None:
    go = threading.Event()
    jid = _enqueue(factory, "f" * 32)
    interrupted = Recorder()
    a = _worker(factory, lambda f, r: go.wait(10), interrupt=interrupted)
    t = _run_in_thread(a)
    _expire(factory, jid)
    assert _worker(factory, lambda f, r: None, interrupt=interrupted).recover_expired() == 1
    go.set()
    t.join(10)
    j = _job(factory, jid)
    assert j.status == "FAILED" and "lease expired" in (j.error_message or "")  # recovery's outcome stands
    assert interrupted.refs == ["f" * 32]


# ---- graceful shutdown -----------------------------------------------------------------------------------------------

def test_shutdown_stops_claiming_and_lets_running_jobs_finish(factory) -> None:
    started = threading.Event()

    def handler(f, ref: str) -> None:
        started.set()
        time.sleep(0.4)

    j1, j2 = _enqueue(factory, "1" * 32), _enqueue(factory, "2" * 32)
    w = _worker(factory, handler, lanes=("interactive",), concurrency=1)
    w.start()
    assert started.wait(10)
    report = w.stop(grace_s=10, cancel_grace_s=1)
    assert report.clean and report.finished == [j1] and report.released == []
    assert _job(factory, j1).status == "DONE"
    assert _job(factory, j2).status == "PENDING"  # never claimed once shutdown began
    with session_scope(factory) as s:
        row = s.get(WorkerInstance, w.worker_id)
        assert row is not None and row.mode == "in_process" and row.stopping_at and row.stopped_at
    assert w.run_once(jobs.INTERACTIVE_KINDS) is False


def test_shutdown_cancels_a_cooperative_job_and_recovers_it_without_waiting_for_the_lease(factory) -> None:
    def handler(f, ref: str) -> None:
        for _ in range(600):
            check_cancelled()
            time.sleep(0.05)

    interrupted = Recorder()
    jid = _enqueue(factory, "3" * 32)
    w = _worker(factory, handler, interrupt=interrupted, lanes=("interactive",))
    t = _run_in_thread(w)
    t0 = time.monotonic()
    report = w.stop(grace_s=0.2, cancel_grace_s=5)
    t.join(5)
    assert report.clean and report.released == [jid]
    assert time.monotonic() - t0 < 5  # far below the 60 s lease
    j = _job(factory, jid)
    assert j.status == "FAILED" and interrupted.refs == ["3" * 32]


def test_a_hung_job_keeps_its_lease_and_is_never_handed_to_another_worker(factory) -> None:
    go = threading.Event()
    interrupted = Recorder()
    jid = _enqueue(factory, "4" * 32)
    w = _worker(factory, lambda f, r: go.wait(30), interrupt=interrupted, lanes=("interactive",))
    w._register()  # as start() does, without the claiming loops
    t = _run_in_thread(w)
    report = w.stop(grace_s=0.1, cancel_grace_s=0.2)
    try:
        assert report.hung == [jid] and not report.clean and report.released == []
        assert _job(factory, jid).status == "RUNNING" and _lease_in_future(factory, jid)
        assert _worker(factory, lambda f, r: None, interrupt=interrupted).recover_expired() == 0
        assert interrupted.refs == []
        assert w.heartbeat_once() == {jid}  # still renewed while this process lives
        with session_scope(factory) as s:
            assert s.get(WorkerInstance, w.worker_id).details["hung"] == [jid]  # type: ignore[union-attr]
    finally:
        go.set()
        t.join(10)
        w._hb_stop.set()
    assert _job(factory, jid).status == "DONE"  # it did finish, and it was still the owner


def test_maximum_runtime_requests_cooperative_cancellation(factory, monkeypatch) -> None:
    def handler(f, ref: str) -> None:
        for _ in range(600):
            check_cancelled()
            time.sleep(0.02)

    interrupted = Recorder()
    jid = _enqueue(factory, "5" * 32)
    w = _worker(factory, handler, interrupt=interrupted)
    monkeypatch.setattr(w.settings, "worker_max_job_runtime_s", 0.1)
    t = _run_in_thread(w)
    time.sleep(0.2)
    w.heartbeat_once()
    t.join(5)
    assert not t.is_alive()
    assert _job(factory, jid).status == "FAILED" and interrupted.refs == ["5" * 32]


def test_an_uncooperative_job_past_its_maximum_runtime_asks_the_process_to_exit(factory, monkeypatch) -> None:
    go = threading.Event()
    asked: list[list[int]] = []
    jid = _enqueue(factory, "6" * 32)
    w = _worker(factory, lambda f, r: go.wait(30), on_hung=asked.append)
    monkeypatch.setattr(w.settings, "worker_max_job_runtime_s", 0.05)
    monkeypatch.setattr(w.settings, "worker_cancel_grace_s", 0.05)
    t = _run_in_thread(w)
    try:
        time.sleep(0.1)
        assert w.heartbeat_once() == {jid}       # cancellation requested; the lease is still renewed
        assert w._leases()[0].reason == MAX_RUNTIME
        time.sleep(0.1)
        w.heartbeat_once()
        assert asked == [[jid]] and _lease_in_future(factory, jid)
    finally:
        go.set()
        t.join(10)


def test_v3_optimization_stopped_at_shutdown_resumes_without_duplicates(factory, monkeypatch) -> None:
    from finance_workflow.config import FinanceWorkflowConfig
    from finance_workflow.runner import case_by_key, run_case
    from tests.test_v3_durable_jobs import counting_spec, submit
    from tests.test_v3_durable_jobs import job as v3_job

    src = run_case(factory, case_by_key("fw-kestrel"), FinanceWorkflowConfig())["trace_id"]
    ref = submit(factory, src)
    assert build_worker(factory).run_once(jobs.BATCH_KINDS)
    ref_job = v3_job(factory, ref)

    jid = submit(factory, src)

    def stop_at_10(n: int, job_id: str | None) -> None:
        if n == 10:
            lease = current_lease.get()
            assert lease is not None
            lease.request_stop(SHUTDOWN)  # what Worker.stop() does once the grace period is over

    counting_spec(monkeypatch, on_call=stop_at_10)
    worker = build_worker(factory)
    assert worker.run_once(jobs.BATCH_KINDS)
    with session_scope(factory) as s:
        persisted = s.scalar(select(func.count()).select_from(AutopilotCaseResult)
                             .where(AutopilotCaseResult.job_id == jid))
        q = s.scalar(select(Job).where(Job.ref_id == jid))
        assert q is not None and q.status == "PENDING" and q.attempts == 1  # released, recovered, re-queued
    assert persisted == 10  # the case measured when the stop came is kept (still the owner)
    assert v3_job(factory, jid).status == "PENDING"

    calls = counting_spec(monkeypatch)
    assert worker.run_once(jobs.BATCH_KINDS)
    done = v3_job(factory, jid)
    assert done.status == ref_job.status and done.decision == ref_job.decision
    assert done.recommendation["diff"] == ref_job.recommendation["diff"]
    total = done.budget_used["case_runs"]
    assert len(calls) == total - 10
    with session_scope(factory) as s:
        rows = s.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == jid)).all()
        assert len(rows) == total == len({(r.candidate_id, r.case_key, r.partition) for r in rows})
        assert s.scalar(select(Job.attempts).where(Job.ref_id == jid)) == 2


# ---- registry and readiness ---------------------------------------------------------------------------------------

@pytest.fixture
def client(factory, migrated):
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        yield c


def _register(factory, wid: str, lanes: list[str]) -> None:
    with session_scope(factory) as s:
        worker_registry.register(s, worker_id=wid, hostname="h", pid=1, mode="separate", lanes=lanes, concurrency=1,
                                 app_version="0.1.0", schema_revision=None)


def test_readiness_reports_workers_lanes_migrations_and_queue(client, factory) -> None:
    r = client.get("/api/ready")
    body = r.json()
    assert r.status_code == 200 and body["ready"] is True
    assert body["checks"]["migrations"]["state"] == "current"
    assert body["checks"]["migrations"]["current"] == migrations.head_revisions()[0]
    assert body["checks"]["worker"]["ok"] is False and body["can_process_jobs"] is False
    assert body["checks"]["worker"]["in_process"] is False
    _enqueue(factory, "7" * 32)
    q = client.get("/api/ready").json()["checks"]["queue"]
    assert q["interactive"]["pending"] == 1 and q["interactive"]["oldest_pending_age_s"] is not None
    assert q["batch"]["pending"] == 0

    _register(factory, "batch-only", ["batch"])
    w = client.get("/api/ready").json()["checks"]["worker"]
    assert w["ok"] is False and w["lanes"] == {"interactive": 0, "batch": 1}
    _register(factory, "both", ["interactive", "batch"])
    body = client.get("/api/ready").json()
    assert body["checks"]["worker"]["ok"] is True and body["can_process_jobs"] is True
    with session_scope(factory) as s:  # stale heartbeats do not count
        s.execute(update(WorkerInstance).values(last_heartbeat_at=func.now() - text("interval '1 hour'")))
    w = client.get("/api/ready").json()["checks"]["worker"]
    assert w["ok"] is False and all(not x["alive"] for x in w["workers"])
    with session_scope(factory) as s:  # a stopping worker is alive but does not accept work
        s.execute(update(WorkerInstance).values(last_heartbeat_at=func.now(), stopping_at=func.now()))
    w = client.get("/api/ready").json()["checks"]["worker"]
    assert w["ok"] is False and all(x["alive"] and not x["accepting"] for x in w["workers"])


def test_readiness_is_503_when_the_schema_is_behind_or_unknown(client, monkeypatch) -> None:
    monkeypatch.setattr(migrations, "head_revisions", lambda: ("ffffffffffff",))
    r = client.get("/api/ready")
    assert r.status_code == 503 and r.json()["ready"] is False
    assert r.json()["checks"]["migrations"]["state"] == "behind" and r.json()["can_process_jobs"] is False
    monkeypatch.undo()
    monkeypatch.setattr(migrations, "current_revision", lambda engine: "0000deadbeef")
    r = client.get("/api/ready")
    assert r.status_code == 503 and r.json()["checks"]["migrations"]["state"] == "unknown_revision"
    assert client.get("/api/health").json() == {"status": "ok"}  # liveness stays independent


def test_schema_status_states_and_readiness_for_each(client, monkeypatch) -> None:
    head = migrations.head_revisions()
    assert len(head) == 1 and migrations.known_revision(head[0]) and not migrations.known_revision("0000deadbeef")
    cases = {
        "unversioned": ("current_revision", lambda engine: None),
        "multiple_heads": ("head_revisions", lambda: ("aaaaaaaaaaaa", "bbbbbbbbbbbb")),
        "error": ("current_revision", lambda engine: (_ for _ in ()).throw(RuntimeError("boom"))),
    }
    for state, (name, fake) in cases.items():
        monkeypatch.setattr(migrations, name, fake)
        r = client.get("/api/ready")
        assert r.status_code == 503 and r.json()["checks"]["migrations"]["state"] == state, state
        assert r.json()["checks"]["migrations"]["ok"] is False and r.json()["can_process_jobs"] is False
        monkeypatch.undo()
    assert client.get("/api/ready").status_code == 200


def test_the_in_process_worker_registers_and_deregisters(factory, migrated) -> None:
    app = create_app(start_worker=True, warm=False, database_url=migrated)
    with TestClient(app) as c:
        w = c.get("/api/ready").json()["checks"]["worker"]
        assert w["ok"] is True and w["in_process"] is True
        assert [x["mode"] for x in w["workers"]] == ["in_process"] and w["workers"][0]["worker_id"] == w["worker_id"]
        wid = w["worker_id"]
    with session_scope(factory) as s:
        assert s.get(WorkerInstance, wid).stopped_at is not None  # type: ignore[union-attr]


# ---- real worker processes ------------------------------------------------------------------------------------------

def _env(db_url: str, **extra: str) -> dict[str, str]:
    path = os.pathsep.join([str(BACKEND), str(ROOT / "examples"), os.environ.get("PYTHONPATH", "")])
    return {**os.environ, "AGENTTRACE_DATABASE_URL": db_url, "AGENTTRACE_WORKER_POLL_INTERVAL_S": "0.2",
            "PYTHONPATH": path, **extra}


def _start_worker(db_url: str, *args: str) -> subprocess.Popen[str]:
    p = subprocess.Popen([sys.executable, "-m", "app.worker_main", *args], cwd=BACKEND, env=_env(db_url),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.monotonic() + 60
    assert p.stdout is not None
    while time.monotonic() < deadline:
        line = p.stdout.readline()
        if "agenttrace worker ready" in line:
            threading.Thread(target=p.stdout.read, daemon=True).start()  # keep draining the pipe
            return p
        if not line and p.poll() is not None:
            break
    p.kill()
    pytest.fail(f"worker process did not become ready (exit {p.poll()})")


def test_two_worker_processes_process_each_job_once_and_drain_on_sigterm(factory, migrated) -> None:
    procs = [_start_worker(migrated), _start_worker(migrated, "--lanes", "interactive")]
    try:
        ids = []
        with session_scope(factory) as s:
            for i in range(6):
                ex, _ = create_execution(s, "retrieval_probe", {"question": f"Kestrel Island harbour {i}?"},
                                         {"retrieval_strategy": "bm25"})
                ids.append(ex.id)

        def all_done() -> bool:
            with session_scope(factory) as s:
                return s.scalar(select(func.count()).select_from(Execution).where(
                    Execution.id.in_(ids), Execution.status.in_(["COMPLETED", "FAILED"]))) == len(ids)

        assert _wait(all_done, timeout=180, every=0.5)
        with session_scope(factory) as s:
            assert {e.status for e in s.scalars(select(Execution).where(Execution.id.in_(ids)))} == {"COMPLETED"}
            qs = s.scalars(select(Job).where(Job.ref_id.in_(ids))).all()
            assert len(qs) == 6 and all(q.status == "DONE" and q.attempts == 1 for q in qs)
            for ex_id in ids:  # each execution ran exactly once: one trace
                assert s.scalar(select(func.count()).select_from(Trace).where(Trace.execution_id == ex_id)) == 1
            alive = worker_registry.workers(s, stale_after_s=60)
            assert sorted(len(w["lanes"]) for w in alive if w["alive"] and w["mode"] == "separate") == [1, 2]
    finally:
        for p in procs:
            p.send_signal(signal.SIGTERM)
        codes = [p.wait(60) for p in procs]
    assert codes == [0, 0]
    with session_scope(factory) as s:
        rows = s.scalars(select(WorkerInstance).where(WorkerInstance.mode == "separate")).all()
        assert len(rows) == 2 and all(r.stopped_at is not None for r in rows)


def test_worker_process_refuses_an_outdated_schema_and_an_unreachable_database(migrated) -> None:
    name = f"agenttrace_pr2_guard_{uuid.uuid4().hex[:8]}"
    admin = create_engine(migrated, isolation_level="AUTOCOMMIT")
    url = migrated.rsplit("/", 1)[0] + "/" + name
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        fresh = create_engine(url)
        try:
            assert migrations.schema_status(fresh)["state"] == "unversioned"  # no alembic_version table at all
        finally:
            fresh.dispose()
        r = subprocess.run([sys.executable, "-m", "app.worker_main"], cwd=BACKEND, env=_env(url),
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 2, r.stdout + r.stderr  # an unmigrated database is refused too
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "c7d2a16e4b90"], cwd=BACKEND, check=True,
                       capture_output=True, timeout=120, env={**_env(url), "AGENTTRACE_MIGRATION_URL": url})
        r = subprocess.run([sys.executable, "-m", "app.worker_main"], cwd=BACKEND, env=_env(url),
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 2, r.stdout + r.stderr
        assert "not at this code's migration head" in (r.stdout + r.stderr)
        assert '"state": "behind"' in (r.stdout + r.stderr) and "c7d2a16e4b90" in (r.stdout + r.stderr)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
    bad = "postgresql+psycopg://agenttrace:x@127.0.0.1:1/none"
    r = subprocess.run([sys.executable, "-m", "app.worker_main"], cwd=BACKEND, env=_env(bad), capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 3, r.stdout + r.stderr
