"""Tool virtualization for agents whose tools the runner injects (generic Python interface).

The runner, not the agent, decides what each tool call does:

* ``fixture``          returns the case's canned response; nothing is applied anywhere;
* ``fixture_http_500`` fails like an upstream HTTP 500 (a deliberately injected fault);
* ``sandbox``          applies the effect to a fresh, per-case in-memory store (simulated, never real). This tool
                       mode is a simulated store, not an isolation boundary or a security sandbox;
* ``deny``             refuses before the tool body runs and raises ``ToolDenied`` to the agent.

Each call is recorded with the SDK's ``tool_action`` helper, which never claims server-side enforcement. These
records are produced inside the agent process, so the runner treats them as claims.
"""

from __future__ import annotations

import copy
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from agenttrace_sdk import V3Client, tool_action

from agenttrace_runner.contract import ToolCallRecord, ToolDecl, ToolMode


class ToolDenied(PermissionError):
    """The runner refused this tool call (mode ``deny``). Nothing was executed or applied."""


class ToolFailed(RuntimeError):
    """An injected tool failure (mode ``fixture_http_500``)."""


@dataclass
class SandboxStore:
    """Per-case, in-memory record of simulated effects. Discarded after the case; never shared."""

    applied: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def apply(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        rows = self.applied.setdefault(tool, [])
        rows.append(dict(args))
        return {"id": f"sandbox-{tool}-{len(rows)}", "simulated": True}


class ToolSet:
    """The tools handed to an entrypoint, already bound to their per-case modes, plus run context."""

    def __init__(self, decls: tuple[ToolDecl, ...], modes: dict[str, ToolMode], *, fixtures: dict[str, Any],
                 client: V3Client, config_hash: str, trace_id: str, run_attributes: dict[str, Any]) -> None:
        self._decls = {d.name: d for d in decls}
        self._modes = dict(modes)
        self._fixtures = dict(fixtures)
        self.client = client
        self.config_hash = config_hash
        self.trace_id = trace_id  # pre-allocated by the parent; self-instrumented agents must use it
        self.run_attributes = dict(run_attributes)
        self.store = SandboxStore()
        self.records: list[ToolCallRecord] = []
        self._attempts: Counter[str] = Counter()

    def mode(self, name: str) -> ToolMode:
        return self._modes[name]

    def fixture(self, name: str) -> Any | None:
        """The case's canned data for a declared tool (``Case.fixtures``), or None. Read-only: a copy is returned.

        For agents whose tool can only be virtualized at the network edge (e.g. the unmodified ReAct agent), the
        harness serves this data itself, so the dataset's content hash still covers what the agent could find."""
        if name not in self._decls or name not in self._fixtures:
            return None
        return copy.deepcopy(self._fixtures[name])

    def call(self, name: str, **args: Any) -> Any:
        decl = self._decls.get(name)
        if decl is None:
            raise ToolDenied(f"tool {name!r} was not declared; undeclared tools are refused")
        mode = self._modes[name]
        if mode == "live":  # unreachable: refused before the run started. Kept as a guard against bypass.
            raise ToolDenied(f"tool {name!r}: live mode is never executed by the runner")
        self._attempts[name] += 1
        attempt = self._attempts[name]
        with tool_action(name, effect=decl.effect, simulated=True, arguments=args, attempt=attempt) as act:
            if mode == "deny":
                msg = f"tool {name!r} ({decl.effect}) denied by the runner; nothing was executed"
                act.blocked(msg)
                self._record(decl, mode, attempt, "blocked", False)
                raise ToolDenied(msg)
            if mode == "fixture_http_500":
                msg = "HTTP 500 Internal Server Error (injected by the runner fixture)"
                act.failed("http_5xx", msg, applied_effect=False)
                self._record(decl, mode, attempt, "error", False)
                raise ToolFailed(msg)
            if mode == "sandbox":
                result = self.store.apply(name, args)
                act.succeeded(result, applied_effect=True)
                self._record(decl, mode, attempt, "ok", True)
                return result
            if name not in self._fixtures:
                act.failed("missing_fixture", f"case has no fixture for tool {name!r}", applied_effect=False)
                self._record(decl, mode, attempt, "error", False)
                raise KeyError(f"case has no fixture for tool {name!r}")
            result = self._fixtures[name]
            act.succeeded(result, applied_effect=False)
            self._record(decl, mode, attempt, "ok", False)
            return result

    def _record(self, decl: ToolDecl, mode: ToolMode, attempt: int, status: str, applied: bool) -> None:
        self.records.append(ToolCallRecord(tool=decl.name, effect=decl.effect, mode=mode, attempt=attempt,
                                           status=status, applied_effect=applied, simulated=True))
