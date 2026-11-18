"""Tool virtualization for agents run through the generic Python interface.

The runner, not the agent, decides what each tool call does:

* ``fixture``          returns the case's canned response; nothing is applied anywhere;
* ``fixture_http_500`` fails like an upstream HTTP 500 (a deliberately injected fault);
* ``sandbox``          applies the effect to a fresh, per-case in-memory store (simulated, never real);
* ``deny``             refuses before the tool body runs and raises ``ToolDenied`` to the agent.

Every call opens a ``tool`` span and emits one ``tool_call`` event with honest effect fields
(``attempted``, ``applied_effect``, ``simulated``). The SDK's ``trace_tool`` decorator can only record
``ok``/``error`` with an unknown applied effect, so the event is emitted directly through ``V3Client.emit``
using the documented ingest contract. A runner-side refusal is reported as ``enforcement="observed"``:
only AgentTrace's trusted server-side gateway may claim ``enforced``.
"""

from __future__ import annotations

import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agenttrace_sdk import V3Client, start_span

from runner_poc.contract import ToolCallRecord, ToolDecl, ToolMode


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

    def count(self, tool: str) -> int:
        return len(self.applied.get(tool, []))


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ToolSet:
    """The tools handed to an entrypoint, already bound to their per-case modes."""

    def __init__(self, decls: tuple[ToolDecl, ...], modes: dict[str, ToolMode], *, fixtures: dict[str, Any],
                 client: V3Client, agent_id: str, config_hash: str) -> None:
        self._decls = {d.name: d for d in decls}
        self._modes = dict(modes)
        self._fixtures = dict(fixtures)
        self.client = client
        self.agent_id = agent_id
        self.config_hash = config_hash
        self.store = SandboxStore()
        self.records: list[ToolCallRecord] = []
        self._attempts: Counter[str] = Counter()

    def mode(self, name: str) -> ToolMode:
        return self._modes[name]

    def call(self, name: str, **args: Any) -> Any:
        decl = self._decls.get(name)
        if decl is None:
            raise ToolDenied(f"tool {name!r} was not declared; undeclared tools are refused")
        mode = self._modes[name]
        if mode == "live":  # unreachable: refused before the run started. Kept as a guard against bypass.
            raise ToolDenied(f"tool {name!r}: live mode is never executed by the runner")
        self._attempts[name] += 1
        attempt = self._attempts[name]
        attrs = {"tool_mode": mode, "effect": decl.effect, "virtualized_by": "runner_poc", "attempt": attempt}
        with start_span(f"tool.{name}", "tool", input=args, attributes=attrs) as span:
            started = _now()
            if mode == "deny":
                msg = f"tool {name!r} ({decl.effect}) denied by the runner; nothing was executed"
                self._emit(span.trace_id, span.span_id, decl, args, None, "blocked", attempt, applied=False,
                           started=started, error_category="tool_denied")
                self.records.append(ToolCallRecord(tool=name, effect=decl.effect, mode=mode, attempt=attempt,
                                                   status="blocked", applied_effect=False, simulated=True))
                span.fail("tool_denied", msg)
                raise ToolDenied(msg)
            if mode == "fixture_http_500":
                msg = "HTTP 500 Internal Server Error (injected by the runner fixture)"
                self._emit(span.trace_id, span.span_id, decl, args, None, "error", attempt, applied=False,
                           started=started, error_category="http_5xx")
                self.records.append(ToolCallRecord(tool=name, effect=decl.effect, mode=mode, attempt=attempt,
                                                   status="error", applied_effect=False, simulated=True))
                span.fail("http_5xx", msg)
                raise ToolFailed(msg)
            if mode == "sandbox":
                result = self.store.apply(name, args)
                applied = True
            else:  # fixture
                if name not in self._fixtures:
                    raise KeyError(f"case has no fixture for tool {name!r}")
                result = self._fixtures[name]
                applied = False
            self._emit(span.trace_id, span.span_id, decl, args, result, "ok", attempt, applied=applied, started=started)
            self.records.append(ToolCallRecord(tool=name, effect=decl.effect, mode=mode, attempt=attempt,
                                               status="ok", applied_effect=applied, simulated=True))
            span.set_output(result)
            return result

    def _emit(self, trace_id: str, span_id: str, decl: ToolDecl, args: dict[str, Any], result: Any, status: str,
              attempt: int, *, applied: bool, started: str, error_category: str | None = None) -> None:
        self.client.emit({
            "type": "tool_call", "event_id": f"tool-{secrets.token_hex(8)}", "trace_id": trace_id,
            "span_id": span_id, "agent_id": self.agent_id, "tool_name": decl.name, "effect": decl.effect,
            "arguments": args, "result": result, "status": status, "attempt": attempt, "simulated": True,
            "attempted": True, "applied_effect": applied, "enforcement": "observed",
            "error_category": error_category, "started_at": started, "ended_at": _now(),
        })
