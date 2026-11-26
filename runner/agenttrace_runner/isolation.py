"""Development-only isolation for the runner.

THIS IS NOT A SECURITY SANDBOX: subprocess execution and the development network guard are not production-grade
sandboxing. They reduce accidental side effects while running agents on evaluation cases:

* ``resolve_tool_modes`` refuses a run before it starts if any tool would act on the real world;
* each case runs in its own subprocess and process group, with a wall-clock deadline (``executor``);
* the child receives an allow-listed environment only (``child_environment``);
* ``install_egress_guard`` blocks Python-level outbound connections to anything but loopback.

What it does not stop: native code opening its own sockets, processes that leave the process group (``setsid``),
filesystem access, memory/CPU exhaustion, or deliberately hostile code (the audit hook runs inside the very
process it watches). Production isolation is the customer's CI job or container boundary (AD-09), or a future
AgentTrace-hosted sandbox; this runner cannot verify either, so ``Isolation.verified`` is always False.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import sys
from collections.abc import Iterable, Mapping
from typing import Any

from agenttrace_runner.contract import Isolation, ToolDecl, ToolMode

ISOLATION_NOTICE = (
    "Isolation: DEVELOPMENT ONLY. Subprocess execution and the network guard are NOT production-grade "
    "sandboxing. Each case ran in its own subprocess with a deadline and an "
    "allow-listed environment; tool calls were virtualized (fixture / sandbox / deny); outbound connections from "
    "runner processes were limited to loopback by a Python audit hook. Native code, processes that leave the "
    "process group and hostile code can bypass this. Effects and tool records reported by the agent process are "
    "claims, not verified enforcement evidence."
)

# Modes that never touch anything outside the runner (plus loopback fixtures), per declared effect.
SAFE_MODES: dict[str, set[str]] = {
    "read": {"fixture", "fixture_http_500", "deny"},
    "write": {"sandbox", "deny"},
    "irreversible": {"sandbox", "deny"},
    "unknown": {"deny"},
}
# Modes the runner can actually impose, per virtualization kind. A network-reached tool of an unmodified agent can
# be redirected to a fixture server, but it cannot be denied or sandboxed in-process.
VIRTUALIZATION_MODES: dict[str, set[str]] = {
    "injected": {"fixture", "fixture_http_500", "sandbox", "deny"},
    "network_fixture": {"fixture", "fixture_http_500"},
    "none": set(),
}

# Environment variables a case process may inherit. Everything else is dropped unless passed explicitly.
CHILD_ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "PYTHONPATH", "VIRTUAL_ENV", "OLLAMA_HOST",
    "AGENTTRACE_ENDPOINT", "AGENTTRACE_INGEST_KEY",  # E1: always the relay's URL and a per-case relay token
    "AGENTTRACE_RELAY_SOCKET", "AGENTTRACE_CODE_PATH",  # E6 container mode: the relay's socket, the mounted code
})
# Never forwarded to agent code, even if asked: credentials that belong to the runner itself (e.g. a future
# results-upload token). The agent process only ever gets an ingest key.
FORBIDDEN_CHILD_ENV = re.compile(r"^AGENTTRACE_RUNNER_")


class EgressBlocked(PermissionError):
    """A non-loopback outbound connection was attempted while the egress guard was active."""


def resolve_tool_modes(decls: Iterable[ToolDecl], requested: Mapping[str, ToolMode]) -> tuple[dict[str, ToolMode], list[str]]:
    """Effective mode per declared tool, plus the reasons to refuse the run (empty list = allowed).

    * a tool with ``virtualization="none"`` refuses the run: the runner could not control it;
    * a read tool without a mode uses ``fixture`` (if its virtualization allows it);
    * write, irreversible and unknown-effect tools have no default (default deny = refuse the run);
    * ``live`` is never allowed.
    """
    decl_by_name = {d.name: d for d in decls}
    reasons = [f"tool {name!r} is not declared by the entrypoint" for name in requested if name not in decl_by_name]
    modes: dict[str, ToolMode] = {}
    for name, d in decl_by_name.items():
        possible = VIRTUALIZATION_MODES[d.virtualization] & SAFE_MODES[d.effect]
        if d.virtualization == "none":
            reasons.append(f"tool {name!r} cannot be virtualized by the runner; refusing to run it live")
            continue
        mode = requested.get(name)
        if mode == "live":
            reasons.append(f"tool {name!r} requested mode 'live'; live side effects are never allowed in evaluation")
            continue
        if mode is None:
            if d.effect == "read" and "fixture" in possible:
                modes[name] = "fixture"
                continue
            reasons.append(f"tool {name!r} has effect {d.effect!r} and no declared mode; refusing (default deny)")
            continue
        if mode not in SAFE_MODES[d.effect]:
            reasons.append(f"tool {name!r} ({d.effect}) cannot run in mode {mode!r}")
            continue
        if mode not in possible:
            reasons.append(f"tool {name!r} ({d.virtualization}) cannot be put in mode {mode!r} by this runner "
                           f"(possible: {sorted(possible)})")
            continue
        modes[name] = mode
    return modes, reasons


def isolation_for(declared: str | None = None) -> Isolation:
    """The isolation label for this run. ``declared`` is an operator statement, recorded but never verified."""
    mechanisms = ["subprocess_per_case", "process_group_kill", "deadline", "env_allowlist", "egress_audit_hook",
                  "tool_virtualization"]
    if declared is None:
        return Isolation(level="dev_guard", mechanisms=mechanisms,
                         notes="Development guards only: subprocess execution and the network guard are not "
                               "production-grade sandboxing. Not verified.")
    if declared == "container":
        return Isolation(level="declared_container", mechanisms=mechanisms,
                         notes="The operator declared that the runner runs inside a container. AgentTrace cannot "
                               "verify this; treat it as unverified.")
    raise ValueError(f"isolation level {declared!r} cannot be declared by a runner (hosted_sandbox is reserved for "
                     "AgentTrace-operated sandboxes)")


def child_environment(parent_env: Mapping[str, str], *, pass_env: Iterable[str] = (),
                      extra: Mapping[str, str] | None = None, secrets: Iterable[str] = ()) -> dict[str, str]:
    """Allow-listed environment for a case process. Runner credentials are never forwarded: by name
    (``AGENTTRACE_RUNNER_*``), and by value: any variable whose value contains one of ``secrets`` (the runner key)
    refuses the run, whatever it is called (E1)."""
    names = set(CHILD_ENV_ALLOWLIST)
    for n in pass_env:
        if FORBIDDEN_CHILD_ENV.match(n):
            raise ValueError(f"refusing to forward {n!r} to agent code: runner credentials stay in the runner")
        names.add(n)
    env = {k: v for k, v in parent_env.items() if k in names}
    for k, v in (extra or {}).items():
        if FORBIDDEN_CHILD_ENV.match(k):
            raise ValueError(f"refusing to forward {k!r} to agent code")
        env[k] = v
    for s in secrets:
        leaked = sorted(k for k, v in env.items() if s and s in v)
        if leaked:
            raise ValueError(f"refusing to start agent code: environment variable(s) {leaked} contain the runner "
                             "credential")
    return env


def _is_loopback(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode()
    if not isinstance(host, str):
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False  # any other hostname is treated as external


_installed = False


def install_egress_guard(allowed_hosts: Iterable[str] = ()) -> None:
    """Block outbound AF_INET/AF_INET6 connections to non-loopback addresses for the rest of this process.

    ``allowed_hosts`` (E1, supervisor only): the resolved addresses of the AgentTrace endpoint, which the supervisor
    must reach over HTTPS. Case workers never get any: agent code only reaches loopback (the relay, fixtures).
    Audit hooks cannot be removed, so install this only in a dedicated process (the CLI or a case worker),
    never in a long-lived shared process such as a pytest session.
    """
    global _installed
    if _installed:
        return
    allowed = frozenset(str(h).split("%")[0] for h in allowed_hosts)

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event != "socket.connect":
            return
        sock, address = args[0], args[1]
        if getattr(sock, "family", None) not in (socket.AF_INET, socket.AF_INET6):
            return  # Unix sockets and others are local
        host = address[0] if isinstance(address, tuple) and address else address
        if not _is_loopback(host) and str(host).split("%")[0] not in allowed:
            raise EgressBlocked(f"runner egress guard: outbound connection to {host!r} blocked (loopback only)")

    sys.addaudithook(hook)
    _installed = True


def resolve_endpoint_addresses(endpoint: str) -> list[str]:
    """IP addresses the supervisor may connect to for ``endpoint`` (resolved once, at start)."""
    from urllib.parse import urlparse

    p = urlparse(endpoint)
    port = p.port or (443 if p.scheme == "https" else 80)
    return sorted({str(ai[4][0]) for ai in socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)})


def env_snapshot_names() -> list[str]:
    """Names (never values) of the environment variables visible to this process."""
    return sorted(os.environ)
