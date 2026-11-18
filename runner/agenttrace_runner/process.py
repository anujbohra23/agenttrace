"""Run one case in its own subprocess with an enforced wall-clock deadline and process-group cleanup (POSIX).

* the child starts a new session (``start_new_session=True``), so it leads its own process group;
* on deadline: SIGTERM to the whole group, then SIGKILL after a grace period;
* after the child exits for any reason, any process left in its group is killed (e.g. tools it spawned);
* no shell is involved; arguments are passed as a list; stdin is closed;
* stdout/stderr go to files, and only a capped, redacted tail is ever kept in results.

Limits (documented, not hidden): a process that calls ``setsid()`` leaves the group and escapes cleanup; there
are no memory/CPU limits; Windows is not supported. A container boundary is the real fix.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agenttrace_sdk.redact import redact

TAIL_BYTES = 8192


@dataclass
class ProcessOutcome:
    pid: int
    exit_code: int | None
    signal: str | None  # signal that ended the child, if any
    timed_out: bool
    killed_with: str | None  # SIGTERM / SIGKILL if the runner had to stop it
    duration_s: float
    stdout_tail: str
    stderr_tail: str


def _signal_group(pgid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass  # nothing left in the group (or it already belongs to someone else after pid reuse: never signal it)


def tail(path: Path, limit: int = TAIL_BYTES) -> str:
    """Last ``limit`` bytes of a log file, decoded leniently and redacted with the SDK's redaction rules."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            data = f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    text = str(redact(data))
    return ("…" + text) if size > limit else text


def run_case_process(argv: Sequence[str], *, env: Mapping[str, str], cwd: Path, deadline_s: float, grace_s: float,
                     stdout_path: Path, stderr_path: Path) -> ProcessOutcome:
    if os.name != "posix":
        raise RuntimeError("the runner's process isolation requires a POSIX system")
    started = time.monotonic()
    with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
        proc = subprocess.Popen(list(argv), env=dict(env), cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                start_new_session=True, close_fds=True)
    pgid = proc.pid  # session leader: its process group id is its pid
    timed_out, killed_with = False, None
    try:
        proc.wait(timeout=deadline_s)
    except subprocess.TimeoutExpired:
        timed_out, killed_with = True, "SIGTERM"
        _signal_group(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            killed_with = "SIGKILL"
            _signal_group(pgid, signal.SIGKILL)
            proc.wait()
    finally:
        if proc.returncode is None:  # an exception interrupted us (e.g. KeyboardInterrupt): never leave it running
            _signal_group(pgid, signal.SIGKILL)
            proc.wait()
        _signal_group(pgid, signal.SIGKILL)  # anything the child left behind in its group
    rc = proc.returncode
    sig = signal.Signals(-rc).name if rc is not None and rc < 0 else None
    return ProcessOutcome(pid=proc.pid, exit_code=rc, signal=sig, timed_out=timed_out, killed_with=killed_with,
                          duration_s=round(time.monotonic() - started, 3), stdout_tail=tail(stdout_path),
                          stderr_tail=tail(stderr_path))
