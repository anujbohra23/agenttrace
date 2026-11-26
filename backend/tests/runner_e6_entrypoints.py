"""E6 test entrypoints: probes that report what agent code can see and do inside the runner's container. They only
inspect their own environment; nothing here touches anything outside the test machine."""

from __future__ import annotations

import os
import socket
import time
from pathlib import Path
from typing import Any

from agenttrace_runner.contract import Case, Metric, RunResult
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolSet

SOURCE, AGENT = "agenttrace-runner-e1", "runner_e1_agent"  # the E1 test runner key is bound to this source


def _score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    blocked = not_scorable(result)
    return (blocked[0], blocked[1], []) if blocked else (True, "ok", [])


def _writable(path: str) -> bool:
    try:
        p = Path(path) / f".probe-{os.getpid()}"
        p.write_text("x")
        p.unlink()
        return True
    except OSError:
        return False


def _status(field: str) -> str | None:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field + ":"):
            return line.split(":", 1)[1].strip()
    return None


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text()[:2000]
    except OSError as exc:
        return f"<{type(exc).__name__}>"


def _connect(host: str, port: int) -> str:
    try:
        with socket.create_connection((host, port), timeout=2):
            return "connected"
    except OSError as exc:
        return type(exc).__name__


def _probe(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    files_here = sorted(p.name for p in Path.cwd().iterdir())
    secrets_seen = {p: _read(p) for p in input.get("secret_paths", [])}
    return AgentOutput(output={
        "uid": os.getuid(), "gid": os.getgid(), "groups": os.getgroups(), "cap_eff": _status("CapEff"),
        "cap_prm": _status("CapPrm"), "no_new_privs": _status("NoNewPrivs"), "env": dict(os.environ),
        "writable": {d: _writable(d) for d in ("/", "/code/0", "/etc", "/case", "/tmp", "/home")},
        "files_here": files_here, "secrets_seen": secrets_seen,
        "docker_socket": os.path.exists("/var/run/docker.sock"),
        "network": {f"{h}:{p}": _connect(h, p) for h, p in input.get("connect", [])},
        "pid1": _read("/proc/1/cmdline"), "memory_max": _read("/sys/fs/cgroup/memory.max"),
        "pids_max": _read("/sys/fs/cgroup/pids.max"), "cpu_max": _read("/sys/fs/cgroup/cpu.max"),
        "interfaces": sorted(n for _, n in socket.if_nameindex()), "relay": _relay_check(),
        # routes and addresses, not interface names: a `--network none` namespace can still list the kernel's
        # unconfigured fallback tunnel devices (gre0, erspan0, ...), which carry no address and no route
        "ipv4_routes": len(Path("/proc/net/route").read_text().splitlines()) - 1,
        "ipv6_addresses": sorted({ln.split()[-1] for ln in Path("/proc/net/if_inet6").read_text().splitlines()})
        if Path("/proc/net/if_inet6").exists() else [],
        "relay_socket": _stat(os.environ.get("AGENTTRACE_RELAY_SOCKET", "")),
    })


def _stat(path: str) -> str:
    try:
        st = os.stat(path)
        return f"mode={oct(st.st_mode)} uid={st.st_uid} gid={st.st_gid}"
    except OSError as exc:
        return type(exc).__name__


def _relay_check() -> str:
    """What happens when this process talks to the relay through its socket (as the SDK does)."""
    import httpx

    try:
        c = httpx.Client(transport=httpx.HTTPTransport(uds=os.environ["AGENTTRACE_RELAY_SOCKET"]), timeout=5,
                         headers={"Authorization": f"Bearer {os.environ['AGENTTRACE_INGEST_KEY']}"})
        r = c.post(os.environ["AGENTTRACE_ENDPOINT"] + "/api/v3/agents/register", json={"agent_id": AGENT})
        return f"http {r.status_code}"
    except Exception as exc:  # report, never raise
        return f"{type(exc).__name__}: {exc}"[:300]


def _sleep(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    time.sleep(float(input.get("sleep_s", 600)))
    return AgentOutput(output={"ok": True})


def _forks(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    started, error = 0, None
    try:
        for _ in range(int(input.get("n", 1000))):
            if os.fork() == 0:
                time.sleep(30)
                os._exit(0)
            started += 1
    except OSError as exc:
        error = type(exc).__name__
    return AgentOutput(output={"started": started, "error": error})


def _ok(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={"ok": True, "answer": str(input.get("q", ""))})


def _ep(name: str, fn: Any) -> Entrypoint:
    return Entrypoint(name=name, version="e6/1", agent_id=AGENT, agent_version="e6-1", display_name="E6 test agent",
                      source=SOURCE, run_name=name, tools=(), instrumentation="runner", fn=fn,  # type: ignore[arg-type]
                      scorer=_score)


ENTRYPOINTS = {e.name: e for e in [_ep("probe", _probe), _ep("sleep", _sleep), _ep("forks", _forks), _ep("ok", _ok)]}
