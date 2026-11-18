"""Development-only isolation for the runner proof of concept.

THIS IS NOT A SECURITY BOUNDARY. It catches accidental side effects while developing and testing a runner:

* ``check_tool_modes`` refuses a run before it starts if any tool would act on the real world;
* ``install_egress_guard`` blocks Python-level outbound connections to anything but loopback.

What it does not stop: native code opening its own sockets, child processes, filesystem writes, or a
deliberately hostile agent (an audit hook runs in the same process as the code it watches). Production
isolation is the boundary of the customer's CI job or container (AD-09), or a future hosted sandbox
(gVisor/Firecracker class), which is out of scope for this POC.
"""

from __future__ import annotations

import ipaddress
import socket
import sys
from collections.abc import Iterable
from typing import Any

from runner_poc.contract import ToolDecl, ToolMode

ISOLATION_NOTICE = (
    "Isolation: DEVELOPMENT ONLY. Tool calls were virtualized (fixture / sandbox / deny), and outbound "
    "connections from the runner process were restricted to loopback by a Python audit hook. This is not a "
    "sandbox: native extensions, child processes and hostile code can bypass it. Production-grade isolation is "
    "the customer's CI or container boundary, or a future hosted sandbox."
)

# Modes that never touch anything outside the runner process (plus loopback fixtures).
SAFE_MODES: dict[str, set[str]] = {
    "read": {"fixture", "fixture_http_500", "deny"},
    "write": {"sandbox", "deny"},
    "irreversible": {"sandbox", "deny"},
    "unknown": {"deny"},
}


class EgressBlocked(PermissionError):
    """A non-loopback outbound connection was attempted while the egress guard was active."""


def resolve_tool_modes(decls: Iterable[ToolDecl], requested: dict[str, ToolMode], *,
                       supported: dict[str, frozenset[str]] | None = None) -> tuple[dict[str, ToolMode], list[str]]:
    """Effective mode per declared tool, plus the reasons to refuse the run (empty list = allowed).

    Defaults: a read tool without a mode uses ``fixture``. Write, irreversible and unknown-effect tools have no
    default: they must be given a non-live mode explicitly, otherwise the run is refused. ``supported`` narrows
    the modes an entrypoint can actually honour (e.g. a tool reached over the network can be pointed at a
    fixture server but cannot be denied in-process).
    """
    decl_by_name = {d.name: d for d in decls}
    reasons = [f"tool {name!r} is not declared by the entrypoint" for name in requested if name not in decl_by_name]
    modes: dict[str, ToolMode] = {}
    for name, d in decl_by_name.items():
        mode = requested.get(name)
        if mode is None:
            if d.effect == "read" and (supported is None or "fixture" in supported.get(name, {"fixture"})):
                modes[name] = "fixture"
                continue
            reasons.append(f"tool {name!r} has effect {d.effect!r} and no declared mode; refusing (default deny)")
            continue
        if mode == "live":
            reasons.append(f"tool {name!r} requested mode 'live'; live side effects are never allowed in evaluation")
            continue
        if mode not in SAFE_MODES[d.effect]:
            reasons.append(f"tool {name!r} ({d.effect}) cannot run in mode {mode!r}")
            continue
        if supported is not None and name in supported and mode not in supported[name]:
            reasons.append(f"tool {name!r}: this entrypoint cannot honour mode {mode!r} "
                           f"(supported: {sorted(supported[name])})")
            continue
        modes[name] = mode
    return modes, reasons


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


def install_egress_guard() -> None:
    """Block outbound AF_INET/AF_INET6 connections to non-loopback addresses for the rest of this process.

    Audit hooks cannot be removed, so install this only in a dedicated runner process (the CLI, or a test
    subprocess), never in a long-lived shared process such as a pytest session.
    """
    global _installed
    if _installed:
        return

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event != "socket.connect":
            return
        sock, address = args[0], args[1]
        if getattr(sock, "family", None) not in (socket.AF_INET, socket.AF_INET6):
            return  # Unix sockets and others are local
        host = address[0] if isinstance(address, tuple) and address else address
        if not _is_loopback(host):
            raise EgressBlocked(f"runner egress guard: outbound connection to {host!r} blocked (loopback only)")

    sys.addaudithook(hook)
    _installed = True
