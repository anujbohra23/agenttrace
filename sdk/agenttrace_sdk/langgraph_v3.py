"""LangGraph instrumentation for the V3 event model (requires ``langchain-core``).

Attach :class:`LangGraphV3Handler` as a callback when invoking an unmodified compiled graph inside
:func:`agenttrace_sdk.trace_run`. Every event comes from a real LangChain/LangGraph callback; nothing is
synthesized:

* graph / node / routing-function / chat-model / tool runs -> spans, nested by LangChain's ``parent_run_id``
  (runs tagged ``langsmith:hidden``, i.e. LangGraph internals, are folded into their visible parent);
* node transitions -> ``follows_from`` links between consecutive node spans, with LangGraph's own
  ``langgraph_step`` / ``langgraph_triggers`` metadata;
* tool executions -> ``tool_call`` events (declared ``effect``; ``unknown`` unless you declare it);
* a call of a tool after a *failed* call of the same tool in the same run -> ``attempt`` > 1 and a
  ``retry_of`` link to the failed call (this is the agent re-invoking the tool, not a hidden retry loop);
* LangChain runnable retries (``on_retry``) -> counted on the span.

Tool errors are recorded the way they actually surfaced, and labelled so (``error_observed_via``):
``raised`` (``on_tool_error``), ``tool_message_status`` (a ``ToolMessage`` with ``status="error"``),
``exception_in_result`` (the tool returned an exception object instead of raising, as some integrations do),
or ``nested_tool_error`` (a tool whose child tool run failed). Tracing never alters the agent's behaviour.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

from agenttrace_sdk.redact import bounded
from agenttrace_sdk.v3 import Effect, _require


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class _Run:
    span_id: str
    parent_span_id: str
    name: str
    kind: str
    started_at: str
    input: Any
    attributes: dict[str, Any] = field(default_factory=dict)
    tool: str | None = None
    tool_args: dict[str, Any] | None = None
    attempt: int = 1
    child_error: str | None = None
    parent_run: UUID | None = None


class LangGraphV3Handler(BaseCallbackHandler):
    raise_error = False  # never let observability break the agent
    run_inline = True  # keep callback order deterministic under asyncio

    def __init__(self, *, tool_effects: dict[str, Effect] | None = None, default_effect: Effect = "unknown",
                 tool_versions: dict[str, str] | None = None) -> None:
        ctx = _require()  # must be created inside trace_run()
        self._client, self._trace_id, self._root_span, self._agent_id = ctx.client, ctx.trace_id, ctx.span_id, ctx.agent_id
        self._effects = dict(tool_effects or {})
        self._default_effect: Effect = default_effect
        self._versions = dict(tool_versions or {})
        self._lock = threading.Lock()
        self._runs: dict[UUID, _Run] = {}
        self._hidden: dict[UUID, UUID | None] = {}  # hidden run -> its visible ancestor
        self._last_node: tuple[str, str, int | None] | None = None  # (span_id, node, step)
        self._tool_history: dict[str, list[tuple[str, bool]]] = {}  # tool -> [(span_id, failed)]
        self.stats = {"nodes": 0, "transitions": 0, "llm_calls": 0, "tool_calls": 0, "tool_errors": 0,
                      "tool_retries": 0, "runnable_retries": 0}

    # ---- run tree -------------------------------------------------------------------------------------
    def _visible(self, run_id: UUID | None) -> UUID | None:
        while run_id is not None and run_id in self._hidden:
            run_id = self._hidden[run_id]
        return run_id

    def _parent_span(self, parent_run_id: UUID | None) -> tuple[str, UUID | None]:
        vis = self._visible(parent_run_id)
        run = self._runs.get(vis) if vis is not None else None
        return (run.span_id, vis) if run else (self._root_span, None)

    def _start(self, run_id: UUID, parent_run_id: UUID | None, name: str, kind: str, inputs: Any,
               attributes: dict[str, Any] | None = None) -> _Run:
        parent_span, parent_run = self._parent_span(parent_run_id)
        run = _Run(secrets.token_hex(8), parent_span, name[:200], kind, _now(), inputs, dict(attributes or {}),
                   parent_run=parent_run)
        self._runs[run_id] = run
        return run

    def _end(self, run_id: UUID, *, status: str = "ok", output: Any = None, error_category: str | None = None,
             error_message: str | None = None, attributes: dict[str, Any] | None = None) -> _Run | None:
        run = self._runs.pop(run_id, None)
        if run is None:
            return None
        run.attributes.update(attributes or {})
        if status == "error" and run.parent_run is not None and run.parent_run in self._runs:
            parent = self._runs[run.parent_run]
            parent.child_error = parent.child_error or (error_category or "error")
        self._client.emit({
            "type": "span", "event_id": self._client._event_id("span"), "trace_id": self._trace_id,
            "span_id": run.span_id, "parent_span_id": run.parent_span_id, "name": run.name, "kind": run.kind,
            "actor": self._agent_id, "status": status, "started_at": run.started_at, "ended_at": _now(),
            "input": bounded(run.input), "output": bounded(output), "attributes": bounded(run.attributes),
            "error_category": error_category, "error_message": (error_message or "")[:500] or None})
        return run

    def _link(self, from_span: str, to_span: str, link_type: str, **attributes: Any) -> None:
        self._client.emit({"type": "link", "event_id": self._client._event_id("link"), "trace_id": self._trace_id,
                           "from_span_id": from_span, "to_span_id": to_span, "link_type": link_type,
                           "attributes": bounded(attributes)})

    # ---- graph and nodes ------------------------------------------------------------------------------
    def on_chain_start(self, serialized: dict[str, Any] | None, inputs: Any, *, run_id: UUID,
                       parent_run_id: UUID | None = None, tags: list[str] | None = None,
                       metadata: dict[str, Any] | None = None, **kw: Any) -> None:
        with self._lock:
            if parent_run_id is not None and "langsmith:hidden" in (tags or []):
                self._hidden[run_id] = parent_run_id
                return
            md = metadata or {}
            node, step = md.get("langgraph_node"), md.get("langgraph_step")
            inner = kw.get("name") or (serialized or {}).get("name") or "chain"
            attrs = {k: md[k] for k in ("langgraph_node", "langgraph_step", "langgraph_triggers",
                                         "langgraph_checkpoint_ns") if k in md}
            if parent_run_id is None:
                self._start(run_id, None, f"graph.{inner}", "custom", inputs, {"langgraph_graph": inner})
            elif node and inner == node:
                run = self._start(run_id, parent_run_id, f"node.{node}", "node", inputs, attrs)
                self.stats["nodes"] += 1
                if self._last_node is not None:
                    prev_span, prev_node, prev_step = self._last_node
                    self._link(run.span_id, prev_span, "follows_from", from_node=prev_node, to_node=node,
                               from_step=prev_step, to_step=step, triggers=md.get("langgraph_triggers"))
                    self.stats["transitions"] += 1
                self._last_node = (run.span_id, node, step if isinstance(step, int) else None)
            elif node:  # e.g. a conditional-edge routing function evaluated after the node
                self._start(run_id, parent_run_id, f"edge.{inner}", "custom", inputs, {**attrs, "router": inner})
            else:
                self._start(run_id, parent_run_id, str(inner), "custom", inputs, attrs)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            if run_id in self._hidden:
                return
            run = self._runs.get(run_id)
            extra = {"route_decision": outputs} if run and run.name.startswith("edge.") and isinstance(outputs, str) else {}
            self._end(run_id, output=outputs, attributes=extra)

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            if run_id in self._hidden:
                return
            self._end(run_id, status="error", error_category=type(error).__name__, error_message=str(error))

    def on_retry(self, retry_state: Any, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            run = self._runs.get(self._visible(run_id) or run_id)
            if run is not None:
                run.attributes["runnable_retries"] = int(run.attributes.get("runnable_retries", 0)) + 1
            self.stats["runnable_retries"] += 1

    # ---- chat models ----------------------------------------------------------------------------------
    def on_chat_model_start(self, serialized: dict[str, Any] | None, messages: Any, *, run_id: UUID,
                            parent_run_id: UUID | None = None, metadata: dict[str, Any] | None = None, **kw: Any) -> None:
        with self._lock:
            md = metadata or {}
            model = md.get("ls_model_name") or ((serialized or {}).get("kwargs") or {}).get("model")
            msgs = [{"role": getattr(m, "type", "?"), "content": str(getattr(m, "content", m))[:500]}
                    for batch in (messages or []) for m in batch]
            self._start(run_id, parent_run_id, "llm.chat", "llm", msgs,
                        {"gen_ai.request.model": model, "gen_ai.system": md.get("ls_provider")})
            self.stats["llm_calls"] += 1

    def on_llm_end(self, response: Any, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            attrs: dict[str, Any] = {}
            out: Any = None
            try:
                msg = response.generations[0][0].message
                usage = getattr(msg, "usage_metadata", None) or {}
                if usage:
                    attrs["gen_ai.usage.input_tokens"] = usage.get("input_tokens")
                    attrs["gen_ai.usage.output_tokens"] = usage.get("output_tokens")
                calls = getattr(msg, "tool_calls", None) or []
                attrs["requested_tool_calls"] = [{"name": c.get("name"), "id": c.get("id"), "args": c.get("args")}
                                                 for c in calls]
                out = {"content": str(msg.content)[:2000], "tool_calls": attrs["requested_tool_calls"]}
            except (AttributeError, IndexError, TypeError):
                out = str(getattr(response, "generations", ""))[:2000]
            self._end(run_id, output=out, attributes=attrs)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            self._end(run_id, status="error", error_category=type(error).__name__, error_message=str(error))

    # ---- tools ----------------------------------------------------------------------------------------
    def on_tool_start(self, serialized: dict[str, Any] | None, input_str: str, *, run_id: UUID,
                      parent_run_id: UUID | None = None, inputs: dict[str, Any] | None = None, **kw: Any) -> None:
        with self._lock:
            name = (serialized or {}).get("name") or kw.get("name") or "tool"
            args = dict(inputs) if isinstance(inputs, dict) else {"input": input_str}
            history = self._tool_history.setdefault(name, [])
            run = self._start(run_id, parent_run_id, f"tool.{name}", "tool", args, {"tool_name": name})
            run.tool, run.tool_args, run.attempt = name, args, len(history) + 1
            failed_before = [sid for sid, failed in history if failed]
            if failed_before:
                run.attributes["retry_of_span"] = failed_before[-1]
            self.stats["tool_calls"] += 1

    def _finish_tool(self, run_id: UUID, *, output: Any, raised: BaseException | None) -> None:
        run = self._runs.get(run_id)
        if run is None or run.tool is None:
            return
        status, category, via, message = "ok", None, None, None
        content: Any = output
        if raised is not None:
            status, category, via, message = "error", type(raised).__name__, "raised", str(raised)
        else:
            if getattr(output, "type", None) == "tool" and hasattr(output, "content"):  # ToolMessage
                content = output.content
                if getattr(output, "status", "success") == "error":
                    status, category, via, message = "error", "ToolMessageError", "tool_message_status", str(content)
            if status == "ok" and isinstance(output, dict) and isinstance(output.get("error"), BaseException):
                exc = output["error"]
                status, category, via, message = "error", type(exc).__name__, "exception_in_result", str(exc)
                content = {**output, "error": f"{type(exc).__name__}: {exc}"}
            if status == "ok" and run.child_error:
                status, category, via, message = "error", run.child_error, "nested_tool_error", "a nested tool run failed"
        attrs: dict[str, Any] = {"attempt": run.attempt}
        if via:
            attrs["error_observed_via"] = via
        if run.attempt > 1 and "retry_of_span" in run.attributes:
            self._link(run.span_id, run.attributes["retry_of_span"], "retry_of", tool=run.tool, attempt=run.attempt)
            self.stats["tool_retries"] += 1
        tool, args, attempt, span_id, started = run.tool, run.tool_args or {}, run.attempt, run.span_id, run.started_at
        self._end(run_id, status=status, output=content, error_category=category, error_message=message, attributes=attrs)
        self._tool_history.setdefault(tool, []).append((span_id, status == "error"))
        if status == "error":
            self.stats["tool_errors"] += 1
        effect = self._effects.get(tool, self._default_effect)
        self._client.emit({
            "type": "tool_call", "event_id": self._client._event_id("tool"), "trace_id": self._trace_id,
            "span_id": span_id, "agent_id": self._agent_id, "tool_name": tool, "tool_version": self._versions.get(tool),
            "effect": effect, "arguments": bounded(args), "result": bounded(content), "status": status,
            "attempt": min(attempt, 100), "attempted": True,
            "applied_effect": False if effect == "read" else None, "enforcement": "none",
            "error_category": (category or "")[:48] or None, "started_at": started, "ended_at": _now()})

    def on_tool_end(self, output: Any, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            self._finish_tool(run_id, output=output, raised=None)

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            self._finish_tool(run_id, output=None, raised=error)
