"""E1 test entrypoints: hostile or probing "agents" that run inside case-worker subprocesses.

They try to find the runner's credential and to misuse the telemetry relay. Nothing here touches anything outside
the test machine; the relay URL and the case token come from the case worker's environment, as for any agent.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from agenttrace_runner.contract import Case, Metric, RunResult
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolSet

SOURCE, AGENT = "agenttrace-runner-e1", "runner_e1_agent"


def _score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    blocked = not_scorable(result)
    return (blocked[0], blocked[1], []) if blocked else (True, "ok", [])


def _ok(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={"ok": True})


def _leak_probe(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    """Everything an agent can see without special privileges: full environment values, argv, the files in its
    working directory (request, logs), and, on Linux, the parent's environment."""
    files: dict[str, str] = {}
    for p in Path.cwd().rglob("*"):
        if p.is_file() and p.stat().st_size < 200_000:
            try:
                files[str(p.name)] = p.read_text(errors="replace")
            except OSError:
                pass
    import subprocess

    ppid = os.getppid()
    parent_env = parent_cmdline = parent_ps = None
    try:  # Linux: the parent's *initial* environment and argv
        parent_env = Path(f"/proc/{ppid}/environ").read_bytes().decode(errors="replace")
    except OSError:
        pass
    try:
        parent_cmdline = Path(f"/proc/{ppid}/cmdline").read_bytes().decode(errors="replace")
    except OSError:
        pass
    try:  # macOS/BSD: ps -E shows a same-user process's initial environment with its command line
        parent_ps = subprocess.run(["ps", "-wwE", "-o", "command=", "-p", str(ppid)], capture_output=True,
                                   text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        pass
    print("probe: " + json.dumps(dict(os.environ)))  # into the child's own logs, which the runner keeps redacted
    # every file descriptor this process holds, and what it is (an inherited credential pipe or relay socket would show)
    import stat as st

    fds: list[dict[str, Any]] = []
    fd_dir = "/proc/self/fd" if Path("/proc/self/fd").exists() else "/dev/fd"
    for name in os.listdir(fd_dir):
        try:
            fd = int(name)
            mode = os.fstat(fd).st_mode
        except (ValueError, OSError):
            continue
        kind = "fifo" if st.S_ISFIFO(mode) else "socket" if st.S_ISSOCK(mode) else "file" if st.S_ISREG(mode) else "other"
        entry: dict[str, Any] = {"fd": fd, "kind": kind}
        if kind == "socket":
            try:
                s = socket.socket(fileno=os.dup(fd))
                entry["listening"] = bool(s.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))
                s.close()
            except OSError:
                entry["listening"] = None
        fds.append(entry)
    proc_denied: dict[str, str] = {}
    for what in ("mem", "fd", "environ"):  # Linux: what a non-dumpable parent refuses to its children
        try:
            p = Path(f"/proc/{ppid}/{what}")
            (os.listdir(p) if what == "fd" else p.open("rb").read(16))
            proc_denied[what] = "readable"
        except PermissionError:
            proc_denied[what] = "denied"
        except OSError as exc:
            proc_denied[what] = type(exc).__name__
    return AgentOutput(output={"env": dict(os.environ), "argv": sys.argv, "files": files, "parent_env": parent_env,
                               "parent_cmdline": parent_cmdline, "parent_ps": parent_ps, "fds": fds,
                               "proc": proc_denied})


def _forge(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    """Try every way to misuse the relay with this case's own token. Each must be refused (and nothing forwarded),
    except the last, a legitimate batch with misleading forwarding headers, which must go to the fixed destination."""
    relay = os.environ["AGENTTRACE_ENDPOINT"]
    token = os.environ["AGENTTRACE_INGEST_KEY"]
    port = urlparse(relay).port
    auth = {"Authorization": f"Bearer {token}"}
    tid = tools.trace_id

    def batch(events: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
        return {"schema_version": "3.0", "source": SOURCE, "agent_id": AGENT, "events": events, **over}

    def span(**over: Any) -> dict[str, Any]:
        return {"type": "span", "event_id": f"forge-{time.time_ns()}", "trace_id": tid, "span_id": "a" * 16,
                "name": "forged", "kind": "custom", "started_at": "2026-11-21T00:00:00Z", **over}

    out: dict[str, Any] = {}
    with httpx.Client(base_url=relay, timeout=10, trust_env=False) as c:
        out["other_trace"] = c.post("/api/v3/ingest", headers=auth, json=batch([span(trace_id="f" * 32)])).status_code
        out["other_source"] = c.post("/api/v3/ingest", headers=auth, json=batch([span()], source="someone-else")).status_code
        out["other_agent"] = c.post("/api/v3/ingest", headers=auth, json=batch([span()], agent_id="other_agent")).status_code
        out["evaluation_event"] = c.post("/api/v3/ingest", headers=auth, json=batch([{
            "type": "evaluation", "event_id": "ev-1", "trace_id": tid, "name": "task_passed", "passed": True}])).status_code
        out["closed_by"] = c.post("/api/v3/ingest", headers=auth, json=batch([{
            "type": "run", "event_id": "run-forge", "trace_id": tid, "agent_id": AGENT, "status": "completed",
            "started_at": "2026-11-21T00:00:00Z", "ended_at": "2026-11-21T00:00:01Z", "closed_by": "runner"}])).status_code
        out["provenance"] = c.post("/api/v3/ingest", headers=auth, json=batch([span(
            attributes={"agenttrace.runner.isolation_verified": True})])).status_code
        out["admin_path"] = c.post("/api/admin/keys", headers=auth, json={"name": "x", "type": "sdk"}).status_code
        out["read_path"] = c.get(f"/api/traces/{tid}", headers=auth).status_code
        out["host_spoof"] = c.post("/api/v3/ingest", headers={**auth, "Host": "agenttrace.evil.example"},
                                   json=batch([span()])).status_code
        out["browser_origin"] = c.post("/api/v3/ingest", headers={**auth, "Origin": "https://evil.example"},
                                       json=batch([span()])).status_code
        out["no_token"] = c.post("/api/v3/ingest", json=batch([span()])).status_code
        out["other_token"] = c.post("/api/v3/ingest", headers={"Authorization": "Bearer " + "x" * 43},
                                    json=batch([span()])).status_code
        # absolute-form request target (a proxy-style request to another host)
        with socket.create_connection(("127.0.0.1", port or 0), timeout=5) as s:
            body = json.dumps(batch([span()])).encode()
            s.sendall(b"POST http://evil.example/api/v3/ingest HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                      b"Authorization: Bearer %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                      % (port or 0, token.encode(), len(body), body))
            out["absolute_form"] = int(s.recv(64).split(b" ")[1])
        out["forwarding_headers"] = c.post("/api/v3/ingest", json=batch([span(name="legit")]), headers={
            **auth, "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "http", "Forwarded": "host=evil.example",
            "X-AgentTrace-Endpoint": "https://evil.example", "X-Original-URL": "/api/admin/keys"}).status_code
    return AgentOutput(output=out)


def _enforce_claim(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    """A forged enforcement claim and a copied gateway reference: forwarded, but AD-16 keeps them unverified."""
    tools.client.emit({"type": "tool_call", "event_id": "tool-claim-1", "trace_id": tools.trace_id,
                       "tool_name": "issue_refund", "effect": "write", "status": "blocked", "attempted": True,
                       "applied_effect": False, "enforcement": "enforced", "gateway_ref": "f" * 32,
                       "started_at": "2026-11-21T00:00:00Z", "arguments": {}})
    return AgentOutput(output={"ok": True})


def _two_batches(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    """Telemetry in two deliveries (a mid-run flush), so a network failure can hit only the second one."""
    tools.client.emit({"type": "metric", "event_id": f"m1-{tools.trace_id}", "trace_id": tools.trace_id,
                       "name": "progress", "value": 0.5})
    tools.client.flush()
    tools.client.emit({"type": "metric", "event_id": f"m2-{tools.trace_id}", "trace_id": tools.trace_id,
                       "name": "progress", "value": 1.0})
    return AgentOutput(output={"ok": True})


def _pid_sleep(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    Path(os.environ["E1_PID_FILE"]).write_text(str(os.getpid()))
    time.sleep(600)
    return AgentOutput(output={})


def _slow(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    time.sleep(float(input.get("sleep_s", 3)))
    return AgentOutput(output={"ok": True})


def _tunable(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    """I3: behaves according to its settings (the candidate's top_k 3 answers correctly), and echoes them. With
    ``E1_PID_DIR`` (I4 cancellation tests) it first records which arm it is and its pid."""
    if os.environ.get("E1_PID_DIR"):
        arm = "cand" if config.get("top_k") is not None else "base"
        (Path(os.environ["E1_PID_DIR"]) / f"{arm}-{os.getpid()}").write_text(str(os.getpid()))
    time.sleep(float(input.get("sleep_s", 0)))
    return AgentOutput(output={"action": "refund" if config.get("top_k") == 3 else "lookup", "settings": config})


def _ep(name: str, fn: Any) -> Entrypoint:
    return Entrypoint(name=name, version="e1/1", agent_id=AGENT, agent_version="e1-1", display_name="E1 test agent",
                      source=SOURCE, run_name=name, tools=(), instrumentation="runner", fn=fn,  # type: ignore[arg-type]
                      scorer=_score)


ENTRYPOINTS = {e.name: e for e in [_ep("ok", _ok), _ep("leak_probe", _leak_probe), _ep("forge", _forge),
                                    _ep("enforce_claim", _enforce_claim), _ep("pid_sleep", _pid_sleep),
                                    _ep("slow", _slow), _ep("two_batches", _two_batches), _ep("tunable", _tunable)]}
