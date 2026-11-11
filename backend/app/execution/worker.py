"""In-process background worker draining the durable job queue.

Two lanes so that interactive work (playground runs, diagnoses) is never stuck behind a long
evaluation batch. Leases are renewed by a heartbeat; jobs whose lease expires (worker crash
or restart) are recovered: their target is marked FAILED/interrupted with partial data kept.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
from collections.abc import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.session import session_scope
from app.execution import jobs

log = logging.getLogger(__name__)

Handler = Callable[[sessionmaker[Session], str], object]


class Worker:
    def __init__(self, factory: sessionmaker[Session], handlers: dict[str, Handler],
                 interrupt_handlers: dict[str, Handler]) -> None:
        self.factory = factory
        self.handlers = handlers
        self.interrupt_handlers = interrupt_handlers
        self.settings = get_settings()
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{id(self):x}"
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self.recover_expired()
        lanes = [("interactive", jobs.INTERACTIVE_KINDS), ("batch", jobs.BATCH_KINDS)]
        for lane, kinds in lanes:
            for i in range(self.settings.worker_concurrency):
                t = threading.Thread(target=self._loop, args=(kinds,), name=f"worker-{lane}-{i}", daemon=True)
                t.start()
                self._threads.append(t)
        hb = threading.Thread(target=self._heartbeat_loop, name="worker-heartbeat", daemon=True)
        hb.start()
        self._threads.append(hb)
        log.info("worker started", extra={"worker_id": self.worker_id})

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=timeout)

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
        with session_scope(self.factory) as s:
            job = jobs.claim_next(s, self.worker_id, kinds, self.settings.job_lease_s)
        if job is None:
            return False
        handler = self.handlers.get(job.kind)
        log.info("job claimed", extra={"job_id": job.id, "kind": job.kind, "ref_id": job.ref_id})
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job kind {job.kind!r}")
            handler(self.factory, job.ref_id)
        except Exception as exc:
            log.exception("job failed", extra={"job_id": job.id, "kind": job.kind})
            with session_scope(self.factory) as s:
                jobs.complete(s, job.id, failed=True, error=f"{type(exc).__name__}: {exc}"[:2000])
            return True
        with session_scope(self.factory) as s:
            jobs.complete(s, job.id)
        return True

    def _heartbeat_loop(self) -> None:
        interval = max(1.0, self.settings.job_lease_s / 3)
        while not self._stop.wait(interval):
            try:
                with session_scope(self.factory) as s:
                    jobs.heartbeat(s, self.worker_id, self.settings.job_lease_s)
                self.recover_expired()
            except Exception:
                log.exception("heartbeat failed")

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
