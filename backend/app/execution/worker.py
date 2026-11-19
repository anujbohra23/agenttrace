"""Background worker draining the durable job queue, in the API process or as a separate process (M1 PR 2).

Two lanes so that interactive work (playground runs, diagnoses) is never stuck behind a long evaluation batch.

Ownership and recovery (see ``app.execution.ownership`` and ``docs/architecture/m1-pr2-worker-separation.md``):

* A claim increments ``jobs.attempts``; (worker id, attempt) is the ownership token. Leases are on the database
  clock and are renewed only for the jobs this process is actually running.
* A failed renewal means the lease was lost (recovered by another worker): the job's cancel flag is set, its guarded
  commits refuse, and its queue entry is never completed by this worker.
* Jobs whose lease expires (crash, kill, lost heartbeat) are recovered by any worker: the queue entry is marked
  FAILED and the kind's interrupt handler records the interruption (V3 optimizations re-queue and resume).
* Shutdown stops claiming at once, lets running jobs finish within ``worker_shutdown_grace_s``, then requests
  cooperative cancellation. A lease is released for immediate recovery **only after its handler has stopped**.
  Jobs still running after ``worker_cancel_grace_s`` are reported as hung and keep their leases until the process
  exits; the separate worker process then exits, and recovery follows normal lease expiry.

Processing is at least once with guarded completion, not exactly once.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.session import session_scope
from app.execution import jobs, worker_registry
from app.execution.ownership import MAX_RUNTIME, OWNERSHIP_LOST, SHUTDOWN, JobAbandoned, JobLease, current_lease

log = logging.getLogger(__name__)

Handler = Callable[[sessionmaker[Session], str], object]
LANES: dict[str, tuple[str, ...]] = {"interactive": jobs.INTERACTIVE_KINDS, "batch": jobs.BATCH_KINDS}
APP_VERSION = "0.1.0"


@dataclass
class StopReport:
    finished: list[int] = field(default_factory=list)   # completed (or failed) normally during the drain
    released: list[int] = field(default_factory=list)   # stopped cooperatively; lease released and recovered
    hung: list[int] = field(default_factory=list)       # still running: leases kept until the process exits

    @property
    def clean(self) -> bool:
        return not self.hung


class Worker:
    def __init__(self, factory: sessionmaker[Session], handlers: dict[str, Handler],
                 interrupt_handlers: dict[str, Handler], *, lanes: tuple[str, ...] = ("interactive", "batch"),
                 concurrency: int | None = None, mode: str = "in_process",
                 on_hung: Callable[[list[int]], None] | None = None) -> None:
        unknown = set(lanes) - set(LANES)
        if unknown or not lanes:
            raise ValueError(f"unknown or empty lanes: {sorted(unknown) or lanes}")
        self.factory = factory
        self.handlers = handlers
        self.interrupt_handlers = interrupt_handlers
        self.settings = get_settings()
        self.lanes = tuple(lanes)
        self.concurrency = concurrency or self.settings.worker_concurrency
        self.mode = mode
        self.on_hung = on_hung
        self.worker_id = f"{socket.gethostname()[:36]}:{os.getpid()}:{id(self):x}"[:64]
        self._stop = threading.Event()      # set: no new claims
        self._hb_stop = threading.Event()   # set: heartbeat ends (after the drain)
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._in_flight: dict[int, JobLease] = {}
        self._hung: set[int] = set()
        self._hung_reported = False
        self._registered = False
        self._finished_during_drain: list[int] = []
        self._released: list[int] = []

    # ---- lifecycle -------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._register()
        self._touch_heartbeat_file()
        self.recover_expired()
        for lane in self.lanes:
            for i in range(self.concurrency):
                t = threading.Thread(target=self._loop, args=(LANES[lane],), name=f"worker-{lane}-{i}", daemon=True)
                t.start()
                self._threads.append(t)
        hb = threading.Thread(target=self._heartbeat_loop, name="worker-heartbeat", daemon=True)
        hb.start()
        self._threads.append(hb)
        log.info("worker started", extra={"worker_id": self.worker_id, "mode": self.mode, "lanes": list(self.lanes),
                                          "concurrency": self.concurrency})

    def stop(self, grace_s: float | None = None, cancel_grace_s: float | None = None) -> StopReport:
        """Drain: stop claiming, wait for running jobs, then cancel cooperatively. Never releases the lease of a job
        whose handler is still running."""
        grace = self.settings.worker_shutdown_grace_s if grace_s is None else grace_s
        cancel_grace = self.settings.worker_cancel_grace_s if cancel_grace_s is None else cancel_grace_s
        self._stop.set()
        self._registry_call(worker_registry.mark_stopping, self.worker_id)
        log.info("worker stopping", extra={"worker_id": self.worker_id, "in_flight": self.in_flight_ids()})
        self._wait_idle(grace)
        if self.in_flight_ids():
            for lease in self._leases():
                lease.request_stop(SHUTDOWN)
            log.warning("grace period over; cooperative cancellation requested",
                        extra={"worker_id": self.worker_id, "jobs": self.in_flight_ids()})
            self._wait_idle(cancel_grace)
        hung = self.in_flight_ids()
        with self._lock:
            self._hung.update(hung)
        report = StopReport(finished=list(self._finished_during_drain), released=list(self._released), hung=hung)
        if not hung:
            self._hb_stop.set()
            for t in self._threads:
                t.join(timeout=2.0)
        # With hung jobs the heartbeat keeps renewing their leases for as long as this process lives, so no other
        # worker can take them over while they may still write. The caller is expected to end the process.
        self._registry_call(worker_registry.mark_stopped, self.worker_id, self._details())
        if hung:
            log.error("worker stopped with hung jobs; their leases are kept and expire only after this process exits",
                      extra={"worker_id": self.worker_id, "jobs": hung})
        else:
            log.info("worker stopped", extra={"worker_id": self.worker_id, "released": report.released})
        return report

    # ---- claiming and running --------------------------------------------------------------------------------
    def _loop(self, kinds: tuple[str, ...]) -> None:
        errors = 0
        while not self._stop.is_set():
            try:
                did_work = self.run_once(kinds)
                errors = 0
            except Exception:
                errors += 1
                # Back off (max 30 s) when e.g. the database is down; log the first error in full only.
                if errors == 1:
                    log.exception("worker loop error; backing off")
                else:
                    log.warning("worker loop still failing", extra={"consecutive_errors": errors})
                self._stop.wait(min(30.0, self.settings.worker_poll_interval_s * 2**errors))
                continue
            if not did_work:
                self._stop.wait(self.settings.worker_poll_interval_s)

    def run_once(self, kinds: tuple[str, ...]) -> bool:
        if self._stop.is_set():
            return False  # shutting down: never claim
        with session_scope(self.factory) as s:
            job = jobs.claim_next(s, self.worker_id, kinds, self.settings.job_lease_s)
        if job is None:
            return False
        lease = JobLease(job_id=job.id, kind=job.kind, ref_id=job.ref_id, worker_id=self.worker_id,
                         attempt=job.attempt)
        with self._lock:
            self._in_flight[job.id] = lease
        token = current_lease.set(lease)
        owner = (self.worker_id, job.attempt)
        log.info("job claimed", extra={"job_id": job.id, "kind": job.kind, "ref_id": job.ref_id,
                                       "attempt": job.attempt})
        abandoned: JobAbandoned | None = None
        try:
            handler = self.handlers.get(job.kind)
            try:
                if handler is None:
                    raise RuntimeError(f"no handler for job kind {job.kind!r}")
                handler(self.factory, job.ref_id)
            except JobAbandoned as exc:
                abandoned = exc
            except Exception as exc:
                log.exception("job failed", extra={"job_id": job.id, "kind": job.kind})
                self._complete(job.id, owner, failed=True, error=f"{type(exc).__name__}: {exc}"[:2000])
            else:
                self._complete(job.id, owner)
        finally:
            current_lease.reset(token)
            try:
                if abandoned is not None:
                    # Still counted as in flight until the release and recovery are done, so a drain that is
                    # waiting for this job reports it accurately.
                    self._after_abandoned(lease, abandoned.reason)
            finally:
                with self._lock:
                    self._in_flight.pop(job.id, None)
                    self._hung.discard(job.id)
        return True

    def _complete(self, job_id: int, owner: tuple[str, int], *, failed: bool = False, error: str | None = None) -> None:
        with session_scope(self.factory) as s:
            ok = jobs.complete(s, job_id, failed=failed, error=error, owner=owner)
        if not ok:
            log.warning("stale completion discarded: this worker no longer owns the job",
                        extra={"job_id": job_id, "worker_id": owner[0], "attempt": owner[1]})
        elif self._stop.is_set():
            self._finished_during_drain.append(job_id)

    def _after_abandoned(self, lease: JobLease, reason: str) -> None:
        if reason == OWNERSHIP_LOST:
            log.warning("job abandoned: ownership lost; the current owner's result stands",
                        extra={"job_id": lease.job_id, "attempt": lease.attempt})
            return
        # The handler has returned, so it can no longer write: releasing the lease for recovery is safe now.
        with session_scope(self.factory) as s:
            released = jobs.release(s, lease.job_id, self.worker_id, lease.attempt)
        log.warning("job stopped cooperatively; lease released for recovery",
                    extra={"job_id": lease.job_id, "reason": reason, "released": released})
        if released:
            self._released.append(lease.job_id)
            self.recover_expired()

    # ---- heartbeat, ownership checks, limits ------------------------------------------------------------------
    def _heartbeat_loop(self) -> None:
        interval = max(1.0, self.settings.job_lease_s / 3)
        while not self._hb_stop.wait(interval):
            try:
                self.heartbeat_once()
                if not self._stop.is_set():
                    self.recover_expired()
            except Exception:
                log.exception("heartbeat failed")

    def heartbeat_once(self) -> set[int]:
        """Renew the leases of running jobs; flag lost leases; enforce the optional maximum runtime; report hung jobs.
        Returns the ids renewed."""
        leases = self._leases()
        with session_scope(self.factory) as s:
            renewed = jobs.heartbeat(s, self.worker_id, self.settings.job_lease_s,
                                     owned=[(lease.job_id, lease.attempt) for lease in leases])
        now = time.monotonic()
        max_rt = self.settings.worker_max_job_runtime_s
        for lease in leases:
            if lease.job_id not in renewed:
                if not lease.cancel.is_set() or lease.reason != OWNERSHIP_LOST:
                    log.error("lease lost: another worker may own this job now; stopping it",
                              extra={"job_id": lease.job_id, "attempt": lease.attempt})
                lease.reason = OWNERSHIP_LOST  # overrides an earlier shutdown/max-runtime reason: it is not ours
                lease.cancel_requested_at = lease.cancel_requested_at or now
                lease.cancel.set()
            elif max_rt is not None and now - lease.started > max_rt and not lease.cancel.is_set():
                log.warning("job exceeded the maximum runtime; cooperative cancellation requested",
                            extra={"job_id": lease.job_id, "max_runtime_s": max_rt})
                lease.request_stop(MAX_RUNTIME)
            if (lease.reason == MAX_RUNTIME and lease.cancel_requested_at is not None
                    and now - lease.cancel_requested_at > self.settings.worker_cancel_grace_s):
                with self._lock:
                    self._hung.add(lease.job_id)
        hung = sorted(self._hung)
        if hung and self.on_hung is not None and not self._hung_reported:
            self._hung_reported = True
            log.error("jobs ignore cancellation; asking the process to exit", extra={"jobs": hung})
            self.on_hung(hung)
        self._registry_call(worker_registry.heartbeat, self.worker_id, self._details())
        self._touch_heartbeat_file()
        return renewed

    def _touch_heartbeat_file(self) -> None:
        """M1 PR 3: container health signal. Touched only by a heartbeat that ran, so a wedged or stopped worker's
        file goes stale. Failures are logged, never fatal."""
        path = self.settings.worker_heartbeat_file
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        except OSError:
            log.exception("could not touch the worker heartbeat file", extra={"path": str(path)})

    def recover_expired(self) -> int:
        recovered = 0
        with session_scope(self.factory) as s:
            expired = jobs.expired_jobs(s)
            for job in expired:
                job.status = "FAILED"
                job.error_message = "lease expired: worker stopped while the job was running"
            pairs = [(j.kind, j.ref_id) for j in expired]
        for kind, ref_id in pairs:
            handler = self.interrupt_handlers.get(kind)
            if handler is not None:
                try:
                    handler(self.factory, ref_id)
                except Exception:
                    log.exception("interrupt handler failed", extra={"kind": kind, "ref_id": ref_id})
            recovered += 1
        if recovered:
            log.warning("recovered interrupted jobs", extra={"count": recovered})
        return recovered

    # ---- helpers ------------------------------------------------------------------------------------------------
    def in_flight_ids(self) -> list[int]:
        with self._lock:
            return sorted(self._in_flight)

    def _leases(self) -> list[JobLease]:
        with self._lock:
            return list(self._in_flight.values())

    def _wait_idle(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while self.in_flight_ids() and time.monotonic() < deadline:
            time.sleep(0.05)

    def _details(self) -> dict[str, Any]:
        return {"in_flight": [{"job_id": lease.job_id, "kind": lease.kind, "attempt": lease.attempt,
                               "running_s": round(time.monotonic() - lease.started, 1),
                               "cancel_reason": lease.reason} for lease in self._leases()],
                "hung": sorted(self._hung)}

    def _register(self) -> None:
        from app.core.migrations import current_revision

        try:
            rev = current_revision(self.factory.kw["bind"])
        except Exception:
            rev = None
        self._registered = self._registry_call(
            worker_registry.register, worker_id=self.worker_id, hostname=socket.gethostname(), pid=os.getpid(),
            mode=self.mode, lanes=list(self.lanes), concurrency=self.concurrency, app_version=APP_VERSION,
            schema_revision=rev)

    def _registry_call(self, fn: Callable[..., None], *args: Any, **kwargs: Any) -> bool:
        """Registry writes are operational metadata: a failure is logged, never fatal for job processing."""
        try:
            with session_scope(self.factory) as s:
                fn(s, *args, **kwargs)
            return True
        except Exception:
            log.exception("worker registry update failed", extra={"worker_id": self.worker_id, "op": fn.__name__})
            return False
