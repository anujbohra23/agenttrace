"""agenttrace-sdk v3 surface: runs, spans, tool calls, handoffs, state transitions, metrics, registration.

Events are buffered per client and sent in batches to ``POST /api/v3/ingest`` with stable event ids, so
retries are idempotent on the server. Context (current run / span) propagates through ``contextvars`` across
threads started with ``contextvars.copy_context()`` and asyncio tasks; ``traceparent()`` /
``continue_from_traceparent()`` carry correlation across HTTP boundaries (W3C Trace Context).

The SDK never raises because of an observability outage: delivery problems are counted in the
``DeliveryReport``. Exceptions raised by *your* code always propagate unchanged.
"""

from __future__ import annotations

import functools
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar

import httpx

from agenttrace_sdk.client import DeliveryReport
from agenttrace_sdk.redact import bounded, checked_api_key, scrub_credentials

SDK_VERSION = "0.4.0"
SCHEMA_VERSION = "3.0"
Effect = Literal["read", "write", "irreversible", "unknown"]
_TP = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
F = TypeVar("F", bound=Callable[..., Any])


def _now() -> str:
    return datetime.now(UTC).isoformat()


class V3Client:
    def __init__(self, *, endpoint: str = "http://127.0.0.1:8000", agent_id: str, source: str | None = None,
                 api_key: str | None = None, max_batch: int = 200, max_buffer: int = 5000, max_retries: int = 3,
                 timeout_s: float = 5.0, backoff_s: float = 0.2, http_client: httpx.Client | None = None) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.agent_id = agent_id
        self.source = source or f"{agent_id}-sdk"
        self.max_batch = max(1, min(max_batch, 1000))
        self.max_buffer = max_buffer
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        api_key = checked_api_key(api_key)
        self._secret = api_key
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = http_client or httpx.Client(timeout=timeout_s, headers=headers)
        if http_client is not None and api_key:
            self._http.headers.update(headers)
        self._buf: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._seq = 0
        self.report = DeliveryReport()
        self.dropped_events = 0

    # ---- identity / registration -----------------------------------------------------------------
    def register(self, *, display_name: str, agent_version: str = "unknown", framework: str | None = None,
                 capabilities: tuple[str, ...] = ("OBSERVE",), tools: list[dict[str, Any]] | None = None,
                 knobs: list[str] | None = None) -> dict[str, Any] | None:
        """Declare this agent. The server decides the *effective* capability (REPLAY/OPTIMIZE need trusted adapters)."""
        body = {"agent_id": self.agent_id, "display_name": display_name, "agent_version": agent_version,
                "framework": framework, "sdk_version": SDK_VERSION, "declared_capabilities": list(capabilities),
                "supported_event_types": ["run", "span", "tool_call", "handoff", "state_transition", "metric"],
                "tools": tools or [], "knobs": knobs or []}
        try:
            r = self._http.post(f"{self.endpoint}/api/v3/agents/register", json=body)
            if r.status_code < 300:
                return r.json()
            self.report.errors.append(scrub_credentials(f"register: HTTP {r.status_code}: {r.text[:200]}", self._secret))
        except httpx.HTTPError as exc:
            self.report.errors.append(scrub_credentials(f"register: {type(exc).__name__}: {exc}", self._secret))
        return None

    # ---- buffering / delivery -------------------------------------------------------------------------
    def _event_id(self, kind: str) -> str:
        with self._lock:
            self._seq += 1
            return f"{kind}-{secrets.token_hex(6)}-{self._seq}"

    def emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            if len(self._buf) >= self.max_buffer:
                self.dropped_events += 1  # bounded memory: drop and count, never block the agent
                return
            self._buf.append(event)
            full = len(self._buf) >= self.max_batch
        if full:
            self.flush()

    def flush(self) -> DeliveryReport:
        while True:
            with self._lock:
                batch, self._buf = self._buf[: self.max_batch], self._buf[self.max_batch:]
            if not batch:
                return self.report
            self._post({"schema_version": SCHEMA_VERSION, "source": self.source, "agent_id": self.agent_id,
                        "events": batch})

    def _post(self, body: dict[str, Any]) -> None:
        last = ""
        for attempt in range(self.max_retries + 1):
            try:
                r = self._http.post(f"{self.endpoint}/api/v3/ingest", json=body)
                if r.status_code < 300:
                    data = r.json()
                    self.report.batches_sent += 1
                    self.report.spans_accepted += int(data.get("accepted", 0))
                    self.report.spans_duplicate += int(data.get("duplicates", 0))
                    refused = data.get("rejected", []) + data.get("collisions", [])
                    self.report.rejected_events += len(refused)
                    for rej in refused:
                        self.report.errors.append(f"event {rej.get('index')}: {rej.get('error')}")
                    return
                last = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code < 500 and r.status_code != 429:
                    break
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(self.backoff_s * (2 ** attempt))
        self.report.batches_failed += 1
        self.report.errors.append(scrub_credentials(last, self._secret))


@dataclass
class _Ctx:
    client: V3Client
    trace_id: str
    span_id: str
    agent_id: str
    workflow_id: str | None = None


_ctx: ContextVar[_Ctx | None] = ContextVar("agenttrace_v3_ctx", default=None)


def _require() -> _Ctx:
    c = _ctx.get()
    if c is None:
        raise RuntimeError("no active agenttrace run: use trace_run() first")
    return c


@dataclass
class SpanHandle:
    span_id: str
    trace_id: str
    output: Any = None
    attributes: dict[str, Any] = field(default_factory=dict)
    error: tuple[str, str] | None = None

    def set_output(self, value: Any) -> None:
        self.output = value

    def fail(self, category: str, message: str) -> None:
        self.error = (category, message)


def traceparent() -> str | None:
    """W3C traceparent for the current span (to pass in an HTTP header to another service)."""
    c = _ctx.get()
    return f"00-{c.trace_id}-{c.span_id}-01" if c else None


@contextmanager
def trace_run(client: V3Client, name: str, *, input: Any = None, workflow_id: str | None = None,
              environment: str = "live", agent_version: str = "unknown", config_version: str | None = None,
              parent_traceparent: str | None = None, agent_id: str | None = None,
              synthetic_fault: str | None = None, trace_id: str | None = None,
              attributes: dict[str, Any] | None = None, config_hash: str | None = None) -> Iterator[SpanHandle]:
    """A run (trace) with a root agent span. Use ``parent_traceparent`` to link a run started by another service.
    ``synthetic_fault`` labels a deliberately injected test failure so it is never mistaken for an observed one.

    ``config_hash`` (optional, the 64-hex hash of the configuration this run uses, e.g. a released one) lets
    AgentTrace attribute production runs to a released configuration exactly (I5); ``config_version`` is a free label.

    ``trace_id`` (optional, 32 lowercase hex) lets a caller such as an evaluation runner pre-allocate the trace id,
    so it can still close the trace if this process dies. ``attributes`` (optional) are recorded on the root
    agent span. Both default to ``None``, which keeps the original behaviour."""
    if parent_traceparent is not None and not _TP.match(parent_traceparent):
        parent_traceparent = None  # malformed headers are ignored, never trusted
    if trace_id is not None and not _TRACE_ID.match(trace_id):
        raise ValueError("trace_id must be 32 lowercase hex characters")
    if config_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", config_hash):
        raise ValueError("config_hash must be 64 lowercase hex characters")
    trace_id, span_id = trace_id or secrets.token_hex(16), secrets.token_hex(8)
    aid = agent_id or client.agent_id
    started = _now()
    base = {"trace_id": trace_id, "agent_id": aid, "agent_version": agent_version, "name": name,
            "workflow_id": workflow_id, "environment": environment, "started_at": started,
            "input": bounded(input), "config_version": config_version, "parent_traceparent": parent_traceparent,
            **({"config_hash": config_hash} if config_hash is not None else {}),
            "synthetic_fault": synthetic_fault}
    client.emit({"type": "run", "event_id": client._event_id("run"), "status": "running", **base})
    h = SpanHandle(span_id, trace_id)
    token = _ctx.set(_Ctx(client, trace_id, span_id, aid, workflow_id))
    status, err = "ok", None
    try:
        yield h
    except BaseException as exc:
        status, err = "error", exc
        raise
    finally:
        _ctx.reset(token)
        ended = _now()
        root = {"type": "span", "event_id": client._event_id("span"), "trace_id": trace_id, "span_id": span_id,
                "name": name, "kind": "agent", "actor": aid, "status": status, "started_at": started,
                "ended_at": ended, "input": bounded(input), "output": bounded(h.output),
                "error_category": "exception" if err else None,
                "error_message": f"{type(err).__name__}: {err}"[:500] if err else None}
        if attributes is not None:  # only when given, so existing events keep their exact shape
            root["attributes"] = bounded(attributes)
        client.emit(root)
        client.emit({"type": "run", "event_id": client._event_id("run"), **base, "ended_at": ended,
                     "status": "failed" if err else "completed", "output": bounded(h.output)})


@contextmanager
def start_span(name: str, kind: str = "custom", *, input: Any = None, actor: str | None = None,
               attributes: dict[str, Any] | None = None) -> Iterator[SpanHandle]:
    c = _require()
    sid, started = secrets.token_hex(8), _now()
    h = SpanHandle(sid, c.trace_id, attributes=dict(attributes or {}))
    token = _ctx.set(_Ctx(c.client, c.trace_id, sid, actor or c.agent_id, c.workflow_id))
    err: BaseException | None = None
    try:
        yield h
    except BaseException as exc:
        err = exc
        raise
    finally:
        _ctx.reset(token)
        cat, msg = h.error or (("exception", f"{type(err).__name__}: {err}"[:500]) if err else (None, None))
        c.client.emit({"type": "span", "event_id": c.client._event_id("span"), "trace_id": c.trace_id, "span_id": sid,
                       "parent_span_id": c.span_id, "name": name, "kind": kind, "actor": actor or c.agent_id,
                       "status": "error" if cat else "ok", "started_at": started, "ended_at": _now(),
                       "input": bounded(input), "output": bounded(h.output), "attributes": bounded(h.attributes),
                       "error_category": cat, "error_message": msg})


def trace_tool(name: str, *, effect: Effect = "unknown", version: str | None = None,
               idempotency_key: Callable[..., str | None] | None = None) -> Callable[[F], F]:
    """Decorator: records a span + tool_call event. ``effect`` declares read / write / irreversible."""
    def deco(fn: F) -> F:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            c = _ctx.get()
            if c is None:
                return fn(*args, **kwargs)  # not inside a traced run: behave exactly like the function
            key = idempotency_key(*args, **kwargs) if idempotency_key else None
            started = _now()
            with start_span(f"tool.{name}", "tool", input={"args": args, "kwargs": kwargs}) as sp:
                status, result, err = "ok", None, None
                try:
                    result = fn(*args, **kwargs)
                    sp.set_output(result)
                    return result
                except BaseException as exc:
                    status, err = "error", exc
                    raise
                finally:
                    c.client.emit({"type": "tool_call", "event_id": c.client._event_id("tool"), "trace_id": c.trace_id,
                                   "span_id": sp.span_id, "agent_id": c.agent_id, "tool_name": name,
                                   "tool_version": version, "effect": effect,
                                   "arguments": bounded({"args": list(args), "kwargs": kwargs}),
                                   "result": bounded(result), "status": status, "idempotency_key": key,
                                   "attempted": True, "applied_effect": None if effect != "read" else False,
                                   "enforcement": "none", "error_category": type(err).__name__ if err else None,
                                   "started_at": started, "ended_at": _now()})
        return wrapper  # type: ignore[return-value]
    return deco


ToolStatus = Literal["ok", "error", "blocked", "unknown"]


class ToolAction:
    """Outcome of one tool action, set by the caller inside ``tool_action``. See ``tool_action``."""

    def __init__(self, effect: Effect) -> None:
        self.effect = effect
        self.status: ToolStatus | None = None
        self.result: Any = None
        self.applied_effect: bool | None = None
        self.error: tuple[str, str] | None = None

    def succeeded(self, result: Any = None, *, applied_effect: bool | None = None) -> None:
        """The action completed. ``applied_effect`` defaults to False for read tools and to unknown (None) for
        anything else: say ``True`` only if the effect was actually applied (e.g. to a sandbox)."""
        self.status, self.result = "ok", result
        self.applied_effect = applied_effect if applied_effect is not None else (False if self.effect == "read" else None)

    def blocked(self, reason: str) -> None:
        """The action was refused before it ran: attempted, nothing applied."""
        self.status, self.applied_effect, self.error = "blocked", False, ("tool_blocked", reason[:500])

    def failed(self, category: str, message: str, *, applied_effect: bool | None = None) -> None:
        """The action ran and failed. Whether anything was applied is unknown unless stated (reads: False)."""
        self.status, self.error = "error", (category[:48], message[:500])
        self.applied_effect = applied_effect if applied_effect is not None else (False if self.effect == "read" else None)


@contextmanager
def tool_action(name: str, *, effect: Effect = "unknown", simulated: bool, arguments: Any = None,
                attempt: int = 1, version: str | None = None) -> Iterator[ToolAction]:
    """Record one tool action with honest effect fields (a span + a ``tool_call`` event).

    Use it when the caller decides what a tool call does, e.g. an evaluation runner that serves fixtures,
    applies effects to a sandbox, or refuses a call::

        with tool_action("send_email", effect="irreversible", simulated=True, arguments=args) as act:
            act.blocked("not permitted in this evaluation")

    * ``simulated=True`` means no real-world system was touched (fixture or sandbox).
    * An exception inside the block records ``status="error"`` unless an outcome was already set.
    * Leaving the block without setting an outcome records ``status="unknown"``, never ``ok``.
    * This SDK never claims server-side enforcement: a refusal is recorded as ``enforcement="observed"`` (a
      client-side claim) and everything else as ``"none"``. Only AgentTrace's trusted gateway sets ``enforced``.
    """
    c = _require()
    started = _now()
    # the ingest contract requires an object for arguments
    args = {} if arguments is None else arguments if isinstance(arguments, dict) else {"value": arguments}
    attrs = {"effect": effect, "simulated": simulated, "attempt": attempt, "recorded_by": "tool_action"}
    with start_span(f"tool.{name}", "tool", input=args, attributes=attrs) as sp:
        act = ToolAction(effect)
        try:
            yield act
        except BaseException as exc:
            if act.status is None:
                act.failed("exception", f"{type(exc).__name__}: {exc}")
            raise
        finally:
            status: ToolStatus = act.status or "unknown"
            if act.error is not None:
                sp.fail(*act.error)
            else:
                sp.set_output(act.result)
            safe_args = bounded(args)
            if not isinstance(safe_args, dict):  # bounded() truncates oversized values to a string
                safe_args = {"truncated": safe_args}
            c.client.emit({"type": "tool_call", "event_id": c.client._event_id("tool"), "trace_id": c.trace_id,
                           "span_id": sp.span_id, "agent_id": c.agent_id, "tool_name": name, "tool_version": version,
                           "effect": effect, "arguments": safe_args, "result": bounded(act.result),
                           "status": status, "attempt": attempt, "simulated": simulated, "attempted": True,
                           "applied_effect": act.applied_effect,
                           "enforcement": "observed" if status == "blocked" else "none",
                           "error_category": act.error[0] if act.error else None,
                           "started_at": started, "ended_at": _now()})


def record_handoff(*, to_agent: str, fields: list[dict[str, Any]], payload_schema: str | None = None,
                   to_span_id: str | None = None, transformations: list[str] | None = None) -> str:
    c = _require()
    eid = c.client._event_id("handoff")
    c.client.emit({"type": "handoff", "event_id": eid, "trace_id": c.trace_id, "workflow_id": c.workflow_id,
                   "from_agent": c.agent_id, "to_agent": to_agent, "from_span_id": c.span_id, "to_span_id": to_span_id,
                   "payload_schema": payload_schema, "fields": [bounded(f) for f in fields],
                   "transformations": transformations or [], "sent_at": _now()})
    return eid


def record_state_transition(entity: str, changes: list[dict[str, Any]], *, observation: str = "captured") -> None:
    c = _require()
    c.client.emit({"type": "state_transition", "event_id": c.client._event_id("state"), "trace_id": c.trace_id,
                   "span_id": c.span_id, "agent_id": c.agent_id, "entity": entity,
                   "changes": [bounded(x) for x in changes], "observation": observation, "at": _now()})


def record_metric(name: str, value: float | None, *, unit: str | None = None, details: dict[str, Any] | None = None) -> None:
    c = _require()
    c.client.emit({"type": "metric", "event_id": c.client._event_id("metric"), "trace_id": c.trace_id,
                   "span_id": c.span_id, "name": name, "value": value, "unit": unit, "details": bounded(details or {})})


def record_evaluation(name: str, passed: bool | None, *, details: dict[str, Any] | None = None) -> None:
    c = _require()
    c.client.emit({"type": "evaluation", "event_id": c.client._event_id("eval"), "trace_id": c.trace_id,
                   "span_id": c.span_id, "name": name, "passed": passed, "details": bounded(details or {})})
