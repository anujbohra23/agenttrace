"""Context-managed traces and spans with ContextVar propagation."""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from agenttrace_sdk.client import AgentTraceClient
from agenttrace_sdk.redact import bounded

KINDS = {"agent", "node", "llm", "tool", "retrieval", "rerank", "validation", "evaluation", "custom"}


@dataclass
class _Trace:
    client: AgentTraceClient
    trace_id: str
    name: str
    started_at: datetime
    status: str = "RUNNING"

    def header(self, ended_at: datetime | None = None) -> dict[str, Any]:
        h = {"trace_id": self.trace_id, "name": self.name, "started_at": self.started_at.isoformat(), "status": self.status}
        if ended_at is not None:
            h["ended_at"] = ended_at.isoformat()
        return h


@dataclass
class SpanHandle:
    trace: _Trace
    span_id: str
    parent_span_id: str | None
    name: str
    kind: str
    started_at: datetime
    t0: float
    input: Any = None
    output: Any = None
    attributes: dict[str, Any] = field(default_factory=dict)
    tool_name: str | None = None
    model_name: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    error_category: str | None = None
    error_message: str | None = None
    ended: bool = False

    def set_output(self, value: Any) -> None:
        self.output = value

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def finish(self, error: BaseException | None = None) -> None:
        if self.ended:
            return  # duplicate completion is a no-op
        self.ended = True
        elapsed = time.perf_counter() - self.t0
        if error is not None:
            self.error_category = self.error_category or ("tool_exception" if self.kind == "tool" else "unknown")
            self.error_message = f"{type(error).__name__}: {error}"[:2000]
        span = {"span_id": self.span_id, "parent_span_id": self.parent_span_id, "name": self.name[:200],
                "kind": self.kind if self.kind in KINDS else "custom", "status": "ERROR" if error else "OK",
                "started_at": self.started_at.isoformat(),
                "ended_at": (self.started_at + timedelta(seconds=elapsed)).isoformat(),
                "input": bounded(self.input), "output": bounded(self.output), "attributes": bounded(self.attributes),
                "tool_name": self.tool_name, "model_name": self.model_name, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "error_category": self.error_category,
                "error_message": bounded(self.error_message) if self.error_message else None}
        self.trace.client.record_span(self.trace.header(), span)


_current_trace: ContextVar[_Trace | None] = ContextVar("agenttrace_sdk_trace", default=None)
_current_span: ContextVar[SpanHandle | None] = ContextVar("agenttrace_sdk_span", default=None)


def current_span() -> SpanHandle | None:
    return _current_span.get()


def start_span(name: str, kind: str = "custom", *, parent: SpanHandle | None = None, **fields: Any) -> SpanHandle:
    tr = _current_trace.get()
    if tr is None:
        raise RuntimeError("start_span() called outside agenttrace_sdk.trace()")
    par = parent if parent is not None else _current_span.get()
    return SpanHandle(trace=tr, span_id=secrets.token_hex(8), parent_span_id=par.span_id if par else None, name=name,
                      kind=kind, started_at=datetime.now(UTC), t0=time.perf_counter(), **fields)


@contextmanager
def trace(client: AgentTraceClient, name: str, *, input: Any = None) -> Iterator[SpanHandle]:
    """Open a trace with a root ``agent`` span. Exceptions propagate unchanged."""
    tr = _Trace(client=client, trace_id=secrets.token_hex(16), name=name, started_at=datetime.now(UTC))
    t_tok = _current_trace.set(tr)
    root = SpanHandle(trace=tr, span_id=secrets.token_hex(8), parent_span_id=None, name=name, kind="agent",
                      started_at=tr.started_at, t0=time.perf_counter(), input=input)
    s_tok = _current_span.set(root)
    t0 = time.perf_counter()
    try:
        yield root
    except BaseException as exc:
        root.finish(error=exc)
        tr.status = "FAILED"
        client.end_trace(tr.header(tr.started_at + timedelta(seconds=time.perf_counter() - t0)))
        raise
    else:
        root.finish()
        tr.status = "COMPLETED"
        client.end_trace(tr.header(tr.started_at + timedelta(seconds=time.perf_counter() - t0)))
    finally:
        _current_span.reset(s_tok)
        _current_trace.reset(t_tok)


@contextmanager
def span(name: str, kind: str = "custom", **fields: Any) -> Iterator[SpanHandle]:
    h = start_span(name, kind, **fields)
    tok = _current_span.set(h)
    try:
        yield h
    except BaseException as exc:
        h.finish(error=exc)
        raise
    else:
        h.finish()
    finally:
        _current_span.reset(tok)
