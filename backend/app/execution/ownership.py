"""Job ownership for the durable queue: cooperative cancellation and guarded commits (M1 PR 2).

Execution semantics are **at least once, with guarded completion**, not exactly once:

* A claim increments ``jobs.attempts``. The tuple (job id, worker id, attempt) is the ownership token (a fencing
  token). The queue entry is completed only by its current owner (``jobs.complete(..., owner=...)``).
* Handlers call :func:`ensure_owner` inside the transaction that commits an important result (a final status, an
  evaluation case score, an optimizer case result, a release decision). It share-locks the job row and checks the
  token, so the result commits only while this worker still owns the job; lease recovery cannot interleave because
  it locks the same row.
* :func:`check_cancelled` is a cheap in-memory check for long loops. The worker sets the cancel flag when it loses
  ownership (lease renewal failed), on shutdown after the grace period, or past the optional maximum runtime.
* Both raise :class:`JobAbandoned`, a ``BaseException`` so that the handlers' broad ``except Exception`` blocks
  (which record *their own* failures on the job's target) do not swallow it and write a stale failure.

Outside a worker-claimed job (direct calls, tests, synchronous API paths) there is no current lease and both
functions are no-ops. Writes between guarded points (trace spans, progress, events) are not fenced: a stale
execution can still add such rows until it reaches its next guard or its process exits. See
``docs/architecture/m1-pr2-worker-separation.md``.
"""

from __future__ import annotations

import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

OWNERSHIP_LOST = "ownership_lost"
SHUTDOWN = "shutdown"
MAX_RUNTIME = "max_runtime"


class JobAbandoned(BaseException):
    """The running job must stop without writing further results. ``reason`` is one of the constants above."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class JobLease:
    job_id: int
    kind: str
    ref_id: str
    worker_id: str
    attempt: int
    started: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    reason: str | None = None
    cancel_requested_at: float | None = None

    def request_stop(self, reason: str) -> None:
        if not self.cancel.is_set():
            self.reason, self.cancel_requested_at = reason, time.monotonic()
            self.cancel.set()


current_lease: ContextVar[JobLease | None] = ContextVar("agenttrace_current_lease", default=None)


def check_cancelled() -> None:
    lease = current_lease.get()
    if lease is not None and lease.cancel.is_set():
        raise JobAbandoned(lease.reason or SHUTDOWN)


def owns(session: Session, lease: JobLease) -> bool:
    return session.execute(
        text("SELECT 1 FROM jobs WHERE id = :id AND worker_id = :w AND attempts = :a AND status = 'RUNNING' "
             "FOR SHARE"),
        {"id": lease.job_id, "w": lease.worker_id, "a": lease.attempt},
    ).first() is not None


def ensure_owner(session: Session, *, honour_cancel: bool = True) -> None:
    """Call inside the transaction that writes a result. Raises :class:`JobAbandoned` if this execution was
    cancelled or no longer owns its job; the caller's transaction is then rolled back by ``session_scope``.

    ``honour_cancel=False`` checks ownership only: for storing a result that is already measured (keeping it saves
    re-running it on resume), as long as this worker still owns the job."""
    lease = current_lease.get()
    if lease is None:
        return
    if honour_cancel:
        check_cancelled()
    if not owns(session, lease):
        lease.request_stop(OWNERSHIP_LOST)
        raise JobAbandoned(OWNERSHIP_LOST)
