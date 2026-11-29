"""Stopping an experiment when AgentTrace says so (I4).

AgentTrace can cancel an experiment (or the loop it belongs to) while a runner executes it, or fail it when its
lease expires. The runner learns this from its heartbeat: the server answers 409 ``not_running`` (with the status) or
404 once the experiment may no longer run. The runner then stops through **the same path as an operator's
SIGINT/SIGTERM**, which already:

* kills the in-flight case's process group (SIGKILL) or removes its container, and closes its trace;
* revokes the case's relay token, closes the relay, deletes the work directory;
* finalizes the E3 evaluation as ``cancelled``: every run already uploaded stays recorded; the server marks the
  evaluation incomplete, and no verdict is requested (the experiment is never concluded, so nothing becomes a PASS);
* writes the partial local outputs.

Bounds, for the process isolation the runner provides (not stronger):

* **detection, AgentTrace reachable:** at most one heartbeat interval (``HEARTBEAT_S``, 15 s) plus one request
  timeout (``REQUEST_TIMEOUT_S``, 10 s) after the cancellation, so about 25 s;
* **detection, AgentTrace unreachable** (network down, server down, every request timing out or answering 5xx): the
  runner cannot learn of a cancellation, so it stops on its own once no heartbeat has been accepted for
  ``MAX_UNRENEWED_S`` (60 s, ``AGENTTRACE_RUNNER_MAX_UNRENEWED_S``), and in any case when its last known lease ends
  (900 s). Worst case after the last accepted heartbeat: ``MAX_UNRENEWED_S`` plus one interval plus one request
  timeout, about 85 s with the defaults. One or two lost heartbeats do not stop a run;
* **termination:** an in-flight case is interrupted as soon as the signal is handled (normally well under a second);
  its process group gets SIGKILL immediately. A process that left its process group, or native code that ignores
  signals, is not covered (see the isolation notes; container isolation removes the container);
* **no new case** starts after the cancellation is known: the run loop checks before every case.
"""

from __future__ import annotations

import _thread
import os
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


def _default_interrupt() -> None:
    """Deliver a real SIGTERM to this process, so a blocking wait or socket read in the main thread is interrupted and
    the CLI's handler (``_cancel``) runs; without a Python handler, interrupt the main thread instead."""
    handler = signal.getsignal(signal.SIGTERM)
    if callable(handler) and threading.current_thread() is not threading.main_thread():
        os.kill(os.getpid(), signal.SIGTERM)
    else:  # pragma: no cover - no CLI handler installed (library use)
        _thread.interrupt_main()


class CancelToken:
    """Set once by the heartbeat thread; read by the run loop. Thread-safe and idempotent."""

    def __init__(self, interrupt: Callable[[], None] = _default_interrupt) -> None:
        self._lock = threading.Lock()
        self._interrupt = interrupt
        self.reason: str | None = None
        self._in_case = False
        self._closed = False
        self.interrupts = 0

    def trigger(self, reason: str) -> bool:
        """Record the reason (first one wins). Interrupts the in-flight case, if any, exactly once. Returns whether
        this call changed anything."""
        with self._lock:
            if self._closed or self.reason is not None:
                return False
            self.reason = reason
            if self._in_case:
                self.interrupts += 1
                self._interrupt()
            return True

    def check(self) -> None:
        """Before a case starts: stop if a cancellation is known (raises like an operator's SIGINT)."""
        if self.reason is not None:
            raise KeyboardInterrupt

    @contextmanager
    def case(self) -> Iterator[None]:
        with self._lock:
            if self.reason is not None:
                raise KeyboardInterrupt
            self._in_case = True
        try:
            yield
        finally:
            with self._lock:
                self._in_case = False

    def close(self) -> None:
        """Every case has run: a late cancellation can no longer interrupt the finalization."""
        with self._lock:
            self._closed = True
