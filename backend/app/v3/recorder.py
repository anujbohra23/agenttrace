"""In-process V3 event recorder for built-in agents. Writes through the same validated ingestion path
as the SDK (source ``in_process``), so built-in and external agents share one event model.

This is the only *trusted* ingestion path (AD-16): it calls ``ingest_batch(trusted=True)`` directly from server
code. Nothing reachable over HTTP can set that flag, and HTTP clients cannot use the ``in_process`` source name."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from app.db.session import session_scope
from app.v3.ingest import ingest_batch


class Recorder:
    def __init__(self, factory: Any, *, trace_id: str, agent_id: str, workflow_id: str | None = None) -> None:
        self.factory, self.trace_id, self.agent_id, self.workflow_id = factory, trace_id, agent_id, workflow_id
        self.source = "in_process"

    def _send(self, ev: dict[str, Any]) -> dict[str, Any]:
        ev = {"event_id": f"{ev['type']}-{secrets.token_hex(8)}", "trace_id": self.trace_id, **ev}
        with session_scope(self.factory) as s:
            out = ingest_batch(s, source=self.source, schema_version="3.0", agent_id=self.agent_id, events=[ev],
                               trusted=True)
        if out["rejected"] or out["collisions"]:
            raise ValueError(f"recorder event rejected: {out['rejected'] or out['collisions']}")
        return ev

    def tool_call(self, *, span_id: str | None, tool: str, effect: str, arguments: dict[str, Any], result: Any,
                  status: str, attempt: int = 1, idempotency_key: str | None = None, simulated: bool = True,
                  attempted: bool = True, applied_effect: bool | None = None, enforcement: str = "none",
                  error_category: str | None = None, started_at: datetime | None = None,
                  agent_id: str | None = None, gateway_ref: str | None = None) -> str:
        """``enforcement`` is recorded as a claim. ``gateway_ref`` (the reference the trusted PolicyGateway decided on)
        is what lets the server *verify* enforcement against its own preflight findings."""
        ev = self._send({"type": "tool_call", "span_id": span_id, "agent_id": agent_id or self.agent_id,
                         "tool_name": tool, "effect": effect, "arguments": arguments, "result": result,
                         "status": status, "attempt": attempt, "idempotency_key": idempotency_key,
                         "simulated": simulated, "attempted": attempted, "applied_effect": applied_effect,
                         "enforcement": enforcement, "gateway_ref": gateway_ref, "error_category": error_category,
                         "started_at": (started_at or datetime.now(UTC)).isoformat(), "ended_at": datetime.now(UTC).isoformat()})
        return str(ev["event_id"])

    def handoff(self, *, from_agent: str, to_agent: str, from_span_id: str | None, payload_schema: str,
                fields: list[dict[str, Any]], transformations: list[str] | None = None, to_span_id: str | None = None) -> str:
        ev = self._send({"type": "handoff", "workflow_id": self.workflow_id, "from_agent": from_agent, "to_agent": to_agent,
                         "from_span_id": from_span_id, "to_span_id": to_span_id, "payload_schema": payload_schema,
                         "fields": fields, "transformations": transformations or [], "sent_at": datetime.now(UTC).isoformat()})
        return str(ev["event_id"])

    def state(self, *, span_id: str | None, entity: str, changes: list[dict[str, Any]], observation: str = "captured",
              agent_id: str | None = None) -> None:
        self._send({"type": "state_transition", "span_id": span_id, "agent_id": agent_id or self.agent_id,
                    "entity": entity, "changes": changes, "observation": observation, "at": datetime.now(UTC).isoformat()})

    def metric(self, name: str, value: float | None = None, *, passed: bool | None = None, unit: str | None = None,
               details: dict[str, Any] | None = None, kind: str = "metric") -> None:
        self._send({"type": kind, "name": name, "value": value, "passed": passed, "unit": unit, "details": details or {}})
