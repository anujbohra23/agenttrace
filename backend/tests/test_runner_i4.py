"""I4 runner cancellation: AgentTrace cancels an experiment and the runner really stops the agent.

Unit level: the cancel token, one heartbeat against every server answer (renewed, cancelled, refused, unreachable
before and after the lease, timeouts, 5xx), and the heartbeat thread. End to end: the real ``agenttrace-runner
experiment`` CLI against a token-mode API over TLS, cancelled through the API while a baseline case, then a candidate
case, is executing. The test agent records its pid, so the tests check that the *process* is gone within the bound,
not only that the server says CANCELLED. Loop mode is tested with a scripted API and a scripted child process."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from agenttrace_runner import experiment as xmod
from agenttrace_runner import loopmode
from agenttrace_runner.cancel import CancelToken
from app.db.models import AgentEvalRun, ImprovementLoop, ProposalGeneration
from app.db.session import session_scope
from app.improve import loops
from tests import test_runner_i3 as i3
from tests.runner_helpers import EXTRA_PATH, pid_gone
from tests.test_diagnosis_i1 import Scripted, use
from tests.test_proposals_i2 import cand
from tests.test_runner_e1 import E1, key_file

api = i3.api
lab = i3.lab
ok = i3.ok

HEARTBEAT_S = 0.5
# The documented bound while AgentTrace is reachable: one heartbeat interval + one request, then the SIGTERM path
# (process group SIGKILL, trace and relay closed, evaluation finalized). The margin covers interpreter and TLS overhead
# on a loaded CI machine; it is far below the 15 s default interval and the 900 s lease.
STOP_BOUND_S = HEARTBEAT_S + xmod.REQUEST_TIMEOUT_S + 10.0


# ---- the cancel token ------------------------------------------------------------------------------------------------

def test_the_token_interrupts_only_an_in_flight_case_and_only_once() -> None:
    hits: list[int] = []
    t = CancelToken(interrupt=lambda: hits.append(1))
    t.check()  # nothing known yet
    with t.case():
        assert t.trigger("cancelled") is True
        assert t.trigger("again") is False  # repeated cancellation: first reason wins, no second interrupt
    assert hits == [1] and t.interrupts == 1 and t.reason == "cancelled"
    with pytest.raises(KeyboardInterrupt):
        t.check()  # no new case starts
    with pytest.raises(KeyboardInterrupt), t.case():
        pass

    idle = CancelToken(interrupt=lambda: hits.append(2))
    assert idle.trigger("between cases") is True and hits == [1]  # nothing in flight: no signal, the loop checks
    with pytest.raises(KeyboardInterrupt):
        idle.check()

    done = CancelToken(interrupt=lambda: hits.append(3))
    done.close()  # every case ran: finalization is never interrupted
    assert done.trigger("late") is False and done.reason is None and hits == [1]


# ---- one heartbeat ---------------------------------------------------------------------------------------------------

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _exp(handler: Any, lease: datetime | None = NOW + timedelta(seconds=900)) -> xmod.Experiment:
    http = httpx.Client(transport=httpx.MockTransport(handler))
    body = {"id": "x" * 32, "runner": {"lease_expires_at": lease.isoformat() if lease else None}}
    return xmod.Experiment(http=http, endpoint="https://at.test", body=body)


def _json(code: int, body: dict[str, Any]) -> Any:
    return lambda req: httpx.Response(code, json=body)


def test_a_renewed_lease_continues_and_extends_the_lease() -> None:
    later = NOW + timedelta(seconds=1800)
    e = _exp(_json(200, {"id": "x", "status": "RUNNING", "lease_expires_at": later.isoformat()}))
    e.failures = 2
    assert e.beat(NOW) is None and e.lease_until == later and e.failures == 0


@pytest.mark.parametrize("status", ["CANCELLED", "FAILED"])
def test_a_cancelled_or_failed_experiment_stops_the_runner(status: str) -> None:
    e = _exp(_json(409, {"error": {"code": "not_running", "message": "not running",
                                   "details": {"status": status, "status_reason": "cancelled by key:ops"}}}))
    reason = e.beat(NOW)
    assert reason is not None and status in reason and "cancelled by key:ops" in reason


@pytest.mark.parametrize("code", [401, 403, 404])
def test_a_refused_key_stops_the_runner(code: int) -> None:
    reason = _exp(_json(code, {"error": {"code": "x", "message": "x"}})).beat(NOW)
    assert reason is not None and f"HTTP {code}" in reason


def _raise(exc: Exception) -> Any:
    def h(req: httpx.Request) -> httpx.Response:
        raise exc
    return h


@pytest.mark.parametrize("handler", [_raise(httpx.ConnectError("down")), _raise(httpx.ReadTimeout("slow")),
                                     _json(503, {"error": {"code": "unavailable", "message": "x"}})],
                         ids=["network", "delayed", "5xx"])
def test_an_outage_stops_the_runner_after_the_bounded_unrenewed_time(handler: Any) -> None:
    """Not after the 900 s lease: after MAX_UNRENEWED_S without one accepted heartbeat."""
    e = _exp(handler)
    e.max_unrenewed_s = 60.0
    assert e.beat(NOW) is None and e.beat(NOW + timedelta(seconds=30)) is None and e.failures == 2
    reason = e.beat(NOW + timedelta(seconds=60))
    assert reason is not None and "has not confirmed for 60 s" in reason and e.failures == 3


def test_a_short_blip_does_not_stop_and_a_renewal_resets_the_clock() -> None:
    lease = (NOW + timedelta(seconds=900)).isoformat()
    answers = iter(["down", "ok", "down", "down", "down"])

    def h(req: httpx.Request) -> httpx.Response:
        if next(answers) == "down":
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"lease_expires_at": lease})
    e = _exp(h)
    e.max_unrenewed_s = 60.0
    assert e.beat(NOW) is None                              # lost; 0 s unrenewed
    assert e.beat(NOW + timedelta(seconds=45)) is None      # accepted: the clock restarts here
    assert e.beat(NOW + timedelta(seconds=90)) is None      # 45 s unrenewed
    assert e.beat(NOW + timedelta(seconds=100)) is None     # 55 s
    assert e.beat(NOW + timedelta(seconds=105)) is not None  # 60 s: stop


def test_the_lease_still_bounds_a_runner_with_a_long_unrenewed_limit() -> None:
    e = _exp(_raise(httpx.ConnectError("down")), lease=NOW + timedelta(seconds=120))
    e.max_unrenewed_s = 900.0
    assert e.beat(NOW + timedelta(seconds=60)) is None
    reason = e.beat(NOW + timedelta(seconds=120))
    assert reason is not None and "before the lease ended" in reason


def test_the_unrenewed_limit_is_bounded(monkeypatch) -> None:
    monkeypatch.delenv("AGENTTRACE_RUNNER_HEARTBEAT_S", raising=False)
    assert xmod.max_unrenewed() == xmod.MAX_UNRENEWED_S == 60.0
    for raw, want in [("0", 30.0), ("45", 45.0), ("99999", 900.0), ("x", 60.0)]:  # never below two 15 s heartbeats
        monkeypatch.setenv("AGENTTRACE_RUNNER_MAX_UNRENEWED_S", raw)
        assert xmod.max_unrenewed() == want


def test_a_heartbeat_has_a_request_timeout() -> None:
    seen: list[Any] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req.extensions.get("timeout"))
        return httpx.Response(200, json={"lease_expires_at": NOW.isoformat()})
    _exp(h).beat(NOW)
    assert seen and seen[0]["read"] == xmod.REQUEST_TIMEOUT_S


def test_the_heartbeat_interval_is_bounded(monkeypatch) -> None:
    for raw, want in [("0.01", 0.2), ("5", 5.0), ("3600", 60.0), ("nope", xmod.HEARTBEAT_S)]:
        monkeypatch.setenv("AGENTTRACE_RUNNER_HEARTBEAT_S", raw)
        assert xmod.heartbeat_interval() == want


def test_the_heartbeat_thread_triggers_the_token_and_stops() -> None:
    calls = {"n": 0}

    def h(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(200, json={"lease_expires_at": (NOW + timedelta(seconds=900)).isoformat()})
        return httpx.Response(409, json={"error": {"code": "not_running", "message": "m",
                                                   "details": {"status": "CANCELLED", "status_reason": "r"}}})
    hit = threading.Event()
    token = CancelToken(interrupt=hit.set)
    e = _exp(h)
    with token.case():
        t0 = time.monotonic()
        e.start_heartbeat(every_s=0.05, cancel=token)
        assert hit.wait(5)
        assert time.monotonic() - t0 < 2
    assert "CANCELLED" in (token.reason or "")
    time.sleep(0.3)
    assert calls["n"] == 3  # the thread ended after the stop; no further requests
    e.stop_heartbeat()


# ---- end to end: the real CLI, cancelled through the API ------------------------------------------------------------

def _start(e: dict[str, Any], x: dict[str, Any], pid_dir: Path, name: str,
           extra_env: dict[str, str] | None = None) -> tuple[subprocess.Popen[str], Path]:
    pid_dir.mkdir()
    log = e["tmp"] / f"{name}.log"
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(e["tmp"]), "TMPDIR": str(e["tmp"]), "PYTHONUNBUFFERED": "1",
           "PYTHONPATH": os.pathsep.join(EXTRA_PATH), "E1_PID_DIR": str(pid_dir),
           "AGENTTRACE_RUNNER_HEARTBEAT_S": str(HEARTBEAT_S), **(extra_env or {})}
    argv = [sys.executable, "-m", "agenttrace_runner", "experiment", "--experiment", x["id"], "--registry", E1,
            "--baseline-config", str(e["baseline"]), "--surface", str(e["tmp"] / "surface.json"), "--endpoint",
            e["api"]["https"], "--ca-file", str(e["api"]["ca"]), "--api-key-file", str(key_file(e["tmp"], e["secret"])),
            "--out", str(e["tmp"] / name), "--pass-env", "E1_PID_DIR"]
    fh = log.open("w")
    return subprocess.Popen(argv, env=env, stdout=fh, stderr=subprocess.STDOUT, text=True), log


def _wait_pid(pid_dir: Path, arm: str, timeout: float = 120) -> int:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        hits = sorted(pid_dir.glob(f"{arm}-*"))
        if hits:
            return int(hits[-1].read_text())
        time.sleep(0.05)
    raise AssertionError(f"no {arm} case started")


def _slow(e: dict[str, Any], sleep_s: float) -> int:
    d = ok(e["op"].post(f"/api/v3/datasets/{e['dataset']}/versions",
                        json={"cases": [{**c, "input": {"sleep_s": sleep_s, "q": c["input"]["q"]}} for c in i3.CASES]}))
    return int(d["version"])


def _cancel_and_measure(e: dict[str, Any], x: dict[str, Any], proc: subprocess.Popen[str], agent_pid: int,
                        log: Path) -> float:
    t0 = time.monotonic()
    ok(e["op"].post(f"/api/v3/improvement-experiments/{x['id']}/cancel", json={}))
    rc = proc.wait(timeout=120)
    elapsed = time.monotonic() - t0
    text = log.read_text()
    assert rc == 130, text[-3000:]
    assert pid_gone(agent_pid, wait_s=1.0), "the agent process survived the cancellation"
    assert elapsed < STOP_BOUND_S, (elapsed, text[-2000:])
    assert "stopped by AgentTrace" in text and "CANCELLED" in text and "has no verdict" in text
    print(f"cancellation -> runner exit and agent gone in {elapsed:.2f}s (bound {STOP_BOUND_S:.1f}s)")
    return elapsed


def _after(e: dict[str, Any], x: dict[str, Any], out: str) -> dict[str, Any]:
    y = ok(e["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))
    assert y["status"] == "CANCELLED"
    r = y["results"]
    assert r["gate_verdict"]["verdict"] is None  # no verdict, so never a PASS, from a cancellation
    assert not (r.get("release_eligibility") or {}).get("eligible")
    manifest = json.loads((e["tmp"] / out / "manifest.json").read_text())
    assert manifest["status"] == "cancelled" and any("stopped because" in n for n in manifest["notes"])
    assert y["evaluation"]["status"] != "completed"
    return y


def test_cancelling_during_a_baseline_case_kills_the_agent_and_starts_nothing_else(lab) -> None:
    x = i3.experiment(lab, dataset_version=_slow(lab, 60.0))
    pid_dir = lab["tmp"] / "pids-base"
    proc, log = _start(lab, x, pid_dir, "base-cancel")
    try:
        agent = _wait_pid(pid_dir, "base")
        time.sleep(1.0)  # a few accepted heartbeats first
        _cancel_and_measure(lab, x, proc, agent, log)
    finally:
        if proc.poll() is None:
            proc.kill()
    time.sleep(2 * HEARTBEAT_S)
    assert [p.name for p in pid_dir.iterdir()] == [f"base-{agent}"]  # no further case ever started
    y = _after(lab, x, "base-cancel")
    with session_scope(lab["factory"]) as s:
        assert s.query(AgentEvalRun).filter_by(evaluation_id=y["evaluation"]["id"]).count() == 0
    # repeated cancellation is refused without effect, and the runner cannot resume a cancelled experiment
    again = lab["op"].post(f"/api/v3/improvement-experiments/{x['id']}/cancel", json={})
    assert again.status_code in (200, 409), again.text
    assert ok(lab["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))["status"] == "CANCELLED"
    p = i3.exp_cli(lab, x, out="resume")
    assert p.returncode == 2 and "CANCELLED" in p.stderr


def test_cancelling_during_a_candidate_case_keeps_the_uploaded_runs(lab) -> None:
    x = i3.experiment(lab, dataset_version=_slow(lab, 4.0))
    pid_dir = lab["tmp"] / "pids-cand"
    proc, log = _start(lab, x, pid_dir, "cand-cancel")
    try:
        agent = _wait_pid(pid_dir, "cand")  # interleaved: base r0 finished and was uploaded, candidate r0 executing
        _cancel_and_measure(lab, x, proc, agent, log)
    finally:
        if proc.poll() is None:
            proc.kill()
    started = sorted(p.name.split("-")[0] for p in pid_dir.iterdir())
    assert started == ["base", "cand"], started  # nothing started after the cancellation
    y = _after(lab, x, "cand-cancel")
    with session_scope(lab["factory"]) as s:
        runs = s.query(AgentEvalRun).filter_by(evaluation_id=y["evaluation"]["id"]).all()
        assert [r.config_name for r in runs] == ["base"]  # the completed baseline run stays recorded (labelled partial)
    assert y["evaluation"]["summary"]["recorded"] == 1


class Cuttable:
    """A TCP relay to the API (TLS passes through untouched) that can be cut: then every request fails to connect.

    Linux: closing a listening socket does not wake a thread blocked in accept(), and that accept() keeps accepting.
    So cut() shuts the listener down first (which does wake it), and a connection accepted concurrently with the cut
    is closed instead of relayed. Without both, the runner's next connection reached the API after the "outage" and
    the outage was never observed (the test then timed out on Linux CI only)."""

    def __init__(self, port: int) -> None:
        self.target = port
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.conns: list[socket.socket] = []
        self.cut_done = False
        self.lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with self.lock:
                if self.cut_done:
                    c.close()
                    return
                u = socket.create_connection(("127.0.0.1", self.target))
                self.conns += [c, u]
            for a, b in ((c, u), (u, c)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(a: socket.socket, b: socket.socket) -> None:
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for x in (a, b):
                try:
                    x.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def cut(self) -> None:
        with self.lock:
            self.cut_done = True
            conns = list(self.conns)
        try:
            self.srv.shutdown(socket.SHUT_RDWR)  # wakes a blocked accept() on Linux; close() alone does not
        except OSError:
            pass
        self.srv.close()
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass


def test_the_outage_relay_refuses_new_and_closes_existing_connections_once_cut() -> None:
    """The harness itself (no API needed): after cut(), nothing reaches the target, on every platform."""
    target = socket.create_server(("127.0.0.1", 0))
    relay = Cuttable(target.getsockname()[1])
    before = socket.create_connection(("127.0.0.1", relay.port), timeout=2)
    upstream, _ = target.accept()
    before.sendall(b"ping")
    assert upstream.recv(4) == b"ping"
    relay.cut()
    time.sleep(0.2)
    refused = False
    try:
        socket.create_connection(("127.0.0.1", relay.port), timeout=2).close()
    except OSError:
        refused = True
    assert refused, "the relay still accepts connections after cut()"
    before.settimeout(2.0)
    assert before.recv(1) == b""  # the existing connection was closed
    for s in (before, upstream, target):
        s.close()


def test_an_outage_stops_the_agent_within_the_unrenewed_bound(lab) -> None:
    """AgentTrace becomes unreachable mid-case: the runner cannot hear of any cancellation, so it stops by itself once
    no heartbeat has been accepted for MAX_UNRENEWED_S, long before the 900 s lease ends."""
    x = i3.experiment(lab, dataset_version=_slow(lab, 120.0))
    relay = Cuttable(int(lab["api"]["https"].rsplit(":", 1)[1]))
    pid_dir = lab["tmp"] / "pids-outage"
    unrenewed = 3.0
    proc, log = _start({**lab, "api": {**lab["api"], "https": f"https://localhost:{relay.port}"}}, x, pid_dir,
                       "outage", extra_env={"AGENTTRACE_RUNNER_MAX_UNRENEWED_S": str(unrenewed)})
    try:
        agent = _wait_pid(pid_dir, "base")
        time.sleep(1.0)
        t0 = time.monotonic()
        relay.cut()
        rc = proc.wait(timeout=120)
        elapsed = time.monotonic() - t0
    finally:
        if proc.poll() is None:
            proc.kill()
    text = log.read_text()
    assert pid_gone(agent, wait_s=1.0), "the agent process survived the outage"
    bound = unrenewed + HEARTBEAT_S + xmod.REQUEST_TIMEOUT_S + 10.0
    print(f"outage -> agent gone in {elapsed:.2f}s (unrenewed limit {unrenewed}s, bound {bound:.1f}s)")
    assert elapsed < bound, (elapsed, text[-2000:])
    assert rc == 130, text[-3000:]
    assert "has not confirmed" in text, text[-3000:]
    assert [p.name for p in pid_dir.iterdir()] == [f"base-{agent}"]  # nothing else started
    # AgentTrace never heard of it: the experiment is still RUNNING there, with no verdict, until its lease expires
    # (the server then fails it) or a person cancels it.
    y = ok(lab["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))
    assert y["status"] == "RUNNING" and y["results"]["gate_verdict"]["verdict"] is None


# ---- loop mode: only approved experiments, stops when the loop ends -------------------------------------------------

def _loop_api(views: list[dict[str, Any]], seen: list[str]) -> httpx.Client:
    state = {"i": 0}

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        v = views[min(state["i"], len(views) - 1)]
        state["i"] += 1
        return httpx.Response(200, json=v)
    return httpx.Client(transport=httpx.MockTransport(h))


def _x(i: str, status: str) -> dict[str, Any]:
    return {"id": i * 32, "status": status}


def test_loop_mode_runs_only_approved_experiments_and_exits_when_the_loop_ends(monkeypatch, tmp_path) -> None:
    from agenttrace_runner import credentials as cred

    views = [
        {"status": "ACTIVE", "experiments": [_x("a", "CREATED"), _x("b", "APPROVED"), _x("c", "COMPLETED")]},
        {"status": "ACTIVE", "experiments": [_x("a", "CREATED"), _x("b", "COMPLETED"), _x("c", "COMPLETED")]},
        {"status": "CANCELLED", "stop_reason": "cancelled",
         "experiments": [_x("a", "CANCELLED"), _x("b", "COMPLETED"), _x("c", "COMPLETED")]},
    ]
    seen: list[str] = []
    monkeypatch.setattr(cred, "supervisor_client", lambda *a, **k: _loop_api(views, seen))
    ran: list[list[str]] = []

    class Child:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            ran.append(argv)

        def wait(self) -> int:
            return 3  # concluded with FAIL

        def poll(self) -> int:
            return 3
    monkeypatch.setattr(loopmode.subprocess, "Popen", Child)
    monkeypatch.setattr(loopmode.time, "sleep", lambda s: None)
    keyf = key_file(tmp_path, "at_runner_" + "s" * 40)
    rc = loopmode.main(["--loop", "f" * 32, "--registry", E1, "--baseline-config", "b.json", "--surface", "s.json",
                        "--endpoint", "https://127.0.0.1:9", "--api-key-file", str(keyf), "--wait", "--poll-s", "0.2"])
    assert rc == 0
    assert [a[a.index("--experiment") + 1] for a in ran] == ["b" * 32]  # never the CREATED one, never a finished one
    assert all("experiment" in a and "--api-key-file" in a for a in ran)
    assert len(seen) == 3  # stopped polling once the loop was no longer ACTIVE


def test_loop_mode_never_runs_unapproved_experiments() -> None:
    v = {"experiments": [_x("a", "CREATED"), _x("b", "APPROVED"), _x("c", "RUNNING"), _x("d", "CANCELLED"),
                         _x("e", "FAILED"), _x("f", "COMPLETED")]}
    assert loopmode.runnable(v, set()) == ["b" * 32, "c" * 32]
    assert loopmode.runnable(v, {"b" * 32}) == ["c" * 32]


def test_loop_mode_forwards_a_cancellation_to_the_running_child(monkeypatch, tmp_path) -> None:
    from agenttrace_runner import credentials as cred

    views = [{"status": "ACTIVE", "experiments": [_x("b", "APPROVED")]}]
    monkeypatch.setattr(cred, "supervisor_client", lambda *a, **k: _loop_api(views, []))
    signals: list[int] = []

    class Child:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            self.rc: int | None = None

        def wait(self) -> int:
            if self.rc is None:
                os.kill(os.getpid(), signal.SIGTERM)  # the operator stops `loop` while the child runs
            return self.rc or 130

        def poll(self) -> int | None:
            return self.rc

        def send_signal(self, sig: int) -> None:
            signals.append(sig)
            self.rc = 130
    monkeypatch.setattr(loopmode.subprocess, "Popen", Child)
    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        rc = loopmode.main(["--loop", "f" * 32, "--registry", E1, "--baseline-config", "b.json", "--surface",
                            "s.json", "--endpoint", "https://127.0.0.1:9", "--api-key-file",
                            str(key_file(tmp_path, "at_runner_" + "s" * 40))])
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
    assert rc == 130 and signals == [signal.SIGTERM]


def test_loop_mode_refuses_without_a_safe_key_file(tmp_path) -> None:
    keyf = key_file(tmp_path, "at_runner_" + "s" * 40, mode=0o644)
    rc = loopmode.main(["--loop", "f" * 32, "--registry", E1, "--baseline-config", "b.json", "--surface", "s.json",
                        "--endpoint", "https://127.0.0.1:9", "--api-key-file", str(keyf)])
    assert rc == 2
    with pytest.raises(SystemExit):
        loopmode.main(["--loop", "not-hex", "--registry", E1, "--baseline-config", "b", "--surface", "s",
                       "--api-key-file", str(keyf)])


# ---- loop mode against real persisted state: I4 loop, I2 generation records, I3 experiments, the real CLI ----------

def _loop_cli(e: dict[str, Any], lid: str, *extra: str, popen: bool = False, out: str = "loop") -> Any:
    return i3.run(["loop", "--loop", lid, "--registry", E1, "--baseline-config", str(e["baseline"]), "--surface",
                   str(e["tmp"] / "surface.json"), "--endpoint", e["api"]["https"], "--ca-file", str(e["api"]["ca"]),
                   "--api-key-file", str(key_file(e["tmp"], e["secret"])), "--out", str(e["tmp"] / out), *extra],
                  e["tmp"], popen=popen)


def _loop_at_checkpoint(e: dict[str, Any], monkeypatch) -> tuple[str, dict[str, Any]]:
    """A completed seed experiment run by the real runner; a loop started through the API; one I2 generation with a
    scripted model reply (the only scripted part); the selected candidate approved by a person, so the loop created
    its experiment in CREATED state. Returns the loop id and the loop view."""
    seed = i3.experiment(e)
    p = i3.exp_cli(e, seed, out="seed")
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    lp = ok(e["op"].post("/api/v3/improvement-loops", json={
        "seed_experiment_id": seed["id"], "idempotency_key": f"loop-it-{seed['id'][:12]}",
        "budget": {"max_iterations": 2, "max_candidates_per_iteration": 1, "max_experiments": 2}}))
    gid = lp["iterations"][0]["generation"]["id"]
    sp = use(monkeypatch, Scripted({"candidates": [
        cand("Four results", [{"op": "set_setting", "path": "top_k", "value": 4}]),
        cand("Three again", [{"op": "set_setting", "path": "top_k", "value": 3}])]}))  # = the tested seed candidate
    loops.run_generation_job(e["factory"], gid)
    assert len(sp.calls) == 1
    v = ok(e["op"].get(f"/api/v3/improvement-loops/{lp['id']}"))
    props = v["iterations"][0]["proposals"]
    assert {p["title"]: p["screen_status"] for p in props} == {"Four results": "VALID", "Three again": "REDUNDANT"}
    chosen = [p for p in props if p["selected"]]
    assert [p["title"] for p in chosen] == ["Four results"] and v["iterations"][0]["experiments"] == []
    with session_scope(e["factory"]) as s:
        g = s.get(ProposalGeneration, gid)
        assert g is not None and g.status == "COMPLETED" and g.loop_iteration_id == v["iterations"][0]["id"]
    # the runner, before any approval: nothing to run
    r = _loop_cli(e, lp["id"], out="loop0")
    assert r.returncode == 0 and "ran 0 experiment" in r.stdout, r.stdout + r.stderr
    ok(e["ap"].post(f"/api/v3/proposals/{chosen[0]['id']}/approve", json={}))  # approval 1 (a person)
    v = ok(e["op"].get(f"/api/v3/improvement-loops/{lp['id']}"))
    xs = v["iterations"][0]["experiments"]
    assert [x["status"] for x in xs] == ["CREATED"] and xs[0]["approved_by"] is None
    return lp["id"], v


def test_loop_mode_runs_a_loop_experiment_only_after_both_approvals(lab, monkeypatch) -> None:
    lid, v = _loop_at_checkpoint(lab, monkeypatch)
    xid = v["iterations"][0]["experiments"][0]["id"]
    r = _loop_cli(lab, lid, out="loop1")  # CREATED (approval 2 missing): never run
    assert r.returncode == 0 and "ran 0 experiment" in r.stdout, r.stdout + r.stderr
    assert ok(lab["op"].get(f"/api/v3/improvement-experiments/{xid}"))["status"] == "CREATED"

    ok(lab["ap"].post(f"/api/v3/improvement-experiments/{xid}/approve", json={}))  # approval 2 (a person)
    r = _loop_cli(lab, lid, "--wait", "--poll-s", "0.5", out="loop2")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert f"running approved experiment {xid}" in r.stdout and "ran 1 experiment" in r.stdout
    x = ok(lab["op"].get(f"/api/v3/improvement-experiments/{xid}"))
    assert x["status"] == "COMPLETED" and x["loop"] == {"id": lid, "iteration": 1}
    assert x["candidate_config"]["settings"] == {"top_k": 4}  # applied to the ORIGINAL baseline
    assert x["baseline_config"]["config_hash"] == v["baseline_hash"]
    after = ok(lab["op"].get(f"/api/v3/improvement-loops/{lid}"))
    # this lab's gate only forbids regressions, so an unchanged candidate passes it: the loop stops for I5. The
    # verdict, the measured change and the (absent) release eligibility stay separate.
    assert x["results"]["gate_verdict"]["verdict"] == "PASS" and x["results"]["measured_outcome"] == "NO_SIGNIFICANT_CHANGE"
    assert x["results"]["release_eligibility"]["eligible"] is False
    assert after["status"] == "STOPPED" and after["stop_reason"] == "gate_pass"
    assert "held-out validation (I5)" in after["stop_detail"]["note"] and after["stop_detail"]["experiments"] == [xid]
    assert after["used"]["experiments"] == 1 and after["used"]["runs"] == after["runs_per_experiment"]
    assert after["used"]["iterations"] == 1 and after["used"]["model_calls"] == 1


def test_loop_mode_exits_when_the_loop_is_cancelled_between_iterations(lab, monkeypatch) -> None:
    lid, v = _loop_at_checkpoint(lab, monkeypatch)
    xid = v["iterations"][0]["experiments"][0]["id"]
    proc = _loop_cli(lab, lid, "--wait", "--poll-s", "0.5", popen=True, out="loopw")
    try:
        time.sleep(3)
        assert proc.poll() is None  # waiting for a person, running nothing
        t0 = time.monotonic()
        ok(lab["op"].post(f"/api/v3/improvement-loops/{lid}/cancel", json={}))
        out, err = proc.communicate(timeout=60)
        elapsed = time.monotonic() - t0
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, out + err
    assert "is CANCELLED (cancelled); ran 0 experiment" in out and elapsed < 10
    assert ok(lab["op"].get(f"/api/v3/improvement-experiments/{xid}"))["status"] == "CANCELLED"
    with session_scope(lab["factory"]) as s:
        lp = s.get(ImprovementLoop, lid)
        assert lp is not None and lp.status == "CANCELLED" and lp.used["experiments"] == 1


@pytest.mark.parametrize("bad", [
    {"id": "../../etc/x" + "a" * 22, "status": "APPROVED"},             # path traversal into --out
    {"id": "--registry=evil:EP" + "a" * 14, "status": "APPROVED"},      # an option for the child
    {"id": "A" * 32, "status": "APPROVED"},                              # not lowercase hex
    {"id": "a" * 31, "status": "APPROVED"},
    {"id": "a" * 32 + "\n", "status": "APPROVED"},
    {"id": 123, "status": "APPROVED"},
    {"id": "a" * 32, "status": "APPROVED; rm"},
    "not-an-object",
], ids=["traversal", "option", "upper", "short", "newline", "number", "status", "string"])
def test_loop_mode_refuses_a_malformed_server_response_and_runs_nothing(monkeypatch, tmp_path, bad: Any) -> None:
    from agenttrace_runner import credentials as cred

    view = {"status": "ACTIVE", "experiments": [_x("b", "APPROVED"), bad]}
    monkeypatch.setattr(cred, "supervisor_client", lambda *a, **k: _loop_api([view], []))
    ran: list[Any] = []
    monkeypatch.setattr(loopmode.subprocess, "Popen", lambda argv, **kw: ran.append(argv))
    rc = loopmode.main(["--loop", "f" * 32, "--registry", E1, "--baseline-config", "b.json", "--surface", "s.json",
                        "--endpoint", "https://127.0.0.1:9", "--api-key-file",
                        str(key_file(tmp_path, "at_runner_" + "s" * 40)), "--out", str(tmp_path / "out")])
    assert rc == 2 and ran == []  # fail closed: not even the valid entry runs
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("view", [["a list"], {"experiments": []}, {"status": "BOGUS", "experiments": []},
                                  {"status": "ACTIVE"}])
def test_loop_mode_refuses_a_response_without_a_known_shape(monkeypatch, tmp_path, view: Any) -> None:
    from agenttrace_runner import credentials as cred

    monkeypatch.setattr(cred, "supervisor_client", lambda *a, **k: _loop_api([view], []))
    rc = loopmode.main(["--loop", "f" * 32, "--registry", E1, "--baseline-config", "b.json", "--surface", "s.json",
                        "--endpoint", "https://127.0.0.1:9", "--api-key-file",
                        str(key_file(tmp_path, "at_runner_" + "s" * 40))])
    assert rc == 2
