"""Trace instrumentation.

A ``Tracer`` instance represents one trace (one agent execution). Spans are opened with the
``span()`` context manager; the current span is tracked in a ``ContextVar`` so nested calls
(LangGraph node -> tool -> retrieval) produce correct parent/child relationships without
callers passing span handles around.

Guarantees
----------
* Timing uses ``time.perf_counter`` (monotonic) for durations; wall-clock only for display.
* A span can be ended exactly once; later ``end()`` calls are ignored and counted.
* Exceptions inside a span mark it ERROR with a taxonomy category and are **re-raised**.
* Every start and end is forwarded to the sink immediately, so partially executed traces
  survive crashes and live progress is observable.
* Token counts stay ``None`` (unknown) unless the provider reports them.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.core.errors import ErrorCategory, classify_exception
from app.core.ids import new_span_id
from app.instrumentation.redaction import bound_attributes, redact_text, to_preview
from app.instrumentation.types import SpanKind, SpanRecord, SpanStatus, TraceRecord, TraceStatus

log = logging.getLogger(__name__)


class TraceSink(Protocol):
    def on_trace_start(self, trace: TraceRecord) -> None: ...
    def on_span_start(self, span: SpanRecord) -> None: ...
    def on_span_end(self, span: SpanRecord) -> None: ...
    def on_trace_end(self, trace: TraceRecord) -> None: ...


_current_span: ContextVar[ActiveSpan | None] = ContextVar("agenttrace_current_span", default=None)


class ActiveSpan:
    """Mutable handle for an in-flight span."""

    def __init__(self, tracer: Tracer, record: SpanRecord, t0: float) -> None:
        self._tracer = tracer
        self.record = record
        self._t0 = t0
        self._ended = False
        self._lock = threading.Lock()

    @property
    def span_id(self) -> str:
        return self.record.span_id

    @property
    def ended(self) -> bool:
        return self._ended

    def set_input(self, value: Any) -> None:
        self.record.input_preview = to_preview(value, self._tracer.preview_limit)

    def set_output(self, value: Any) -> None:
        self.record.output_preview = to_preview(value, self._tracer.preview_limit)

    def set_attribute(self, key: str, value: Any) -> None:
        self.record.attributes[key] = value

    def set_attributes(self, values: dict[str, Any]) -> None:
        self.record.attributes.update(values)

    def set_tokens(self, input_tokens: int | None, output_tokens: int | None) -> None:
        self.record.input_tokens = input_tokens
        self.record.output_tokens = output_tokens

    def record_error(self, exc: BaseException | None = None, *, category: ErrorCategory | None = None,
                     message: str | None = None) -> None:
        cat = category or (classify_exception(exc) if exc is not None else ErrorCategory.UNKNOWN)
        self.record.status = SpanStatus.ERROR
        self.record.error_category = cat.value
        msg = message or (f"{type(exc).__name__}: {exc}" if exc is not None else cat.value)
        self.record.error_message = redact_text(msg)[:2000]
        details = getattr(exc, "details", None)
        if details:
            self.record.attributes.setdefault("error_details", details)

    def end(self, status: SpanStatus | None = None) -> bool:
        """End the span. Returns False (and does nothing) if it was already ended."""
        with self._lock:
            if self._ended:
                if not self._tracer._finished:
                    self._tracer.duplicate_end_count += 1
                    log.warning("duplicate span end ignored", extra={"span_id": self.span_id})
                return False
            self._ended = True
        rec = self.record
        elapsed = time.perf_counter() - self._t0
        rec.duration_ms = round(elapsed * 1000, 3)
        rec.ended_at = rec.started_at + timedelta(seconds=elapsed)
        if status is not None:
            rec.status = status
        elif rec.status == SpanStatus.RUNNING:
            rec.status = SpanStatus.OK
        rec.attributes = bound_attributes(rec.attributes)
        self._tracer._emit_span_end(rec)
        return True


class Tracer:
    def __init__(self, trace: TraceRecord, sink: TraceSink, preview_limit: int = 2000) -> None:
        self.trace = trace
        self.sink = sink
        self.preview_limit = preview_limit
        self.duplicate_end_count = 0
        self.late_span_count = 0  # spans started/ended after the trace finished (e.g. abandoned timed-out tools)
        self.root: ActiveSpan | None = None
        self._sequence = 0
        self._seq_lock = threading.Lock()
        self._t0 = time.perf_counter()
        self._started = False
        self._finished = False
        self.counters: dict[str, int] = {"llm": 0, "tool": 0, "error": 0, "spans": 0}
        self.tokens_in: int | None = None
        self.tokens_out: int | None = None

    # -- trace lifecycle -------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.sink.on_trace_start(self.trace)

    def finish(self, status: TraceStatus, *, error: BaseException | None = None,
               category: ErrorCategory | None = None, output: Any = None) -> None:
        if self._finished:
            return
        self._finished = True
        elapsed = time.perf_counter() - self._t0
        tr = self.trace
        tr.status = status
        tr.duration_ms = round(elapsed * 1000, 3)
        tr.ended_at = tr.started_at + timedelta(seconds=elapsed)
        if output is not None:
            tr.output_preview = to_preview(output, self.preview_limit)
        if error is not None or category is not None:
            cat = category if category is not None else classify_exception(error)  # type: ignore[arg-type]
            tr.error_category = cat.value
            if error is not None:
                tr.error_message = redact_text(f"{type(error).__name__}: {error}")[:2000]
        self.sink.on_trace_end(tr)

    # -- spans -------------------------------------------------------------
    def _next_sequence(self) -> int:
        with self._seq_lock:
            self._sequence += 1
            return self._sequence

    def start_span(self, name: str, kind: SpanKind, *, input: Any = None,
                   attributes: dict[str, Any] | None = None, parent: ActiveSpan | None = None,
                   tool_name: str | None = None, model_name: str | None = None) -> ActiveSpan:
        if not self._started:
            self.start()
        current = _current_span.get()
        if parent is None:
            # Only inherit a context parent that belongs to *this* trace; fall back to root.
            if current is not None and current._tracer is self and not current.ended:
                parent = current
            elif self.root is not None and not self.root.ended:
                parent = self.root
        record = SpanRecord(
            span_id=new_span_id(),
            trace_id=self.trace.trace_id,
            parent_span_id=parent.span_id if parent else None,
            name=name,
            kind=kind,
            sequence=self._next_sequence(),
            started_at=datetime.now(UTC),
            attributes=dict(attributes or {}),
            tool_name=tool_name,
            model_name=model_name,
            input_preview=to_preview(input, self.preview_limit),
        )
        handle = ActiveSpan(self, record, time.perf_counter())
        if self._finished:
            # The trace is closed (e.g. a timed-out tool thread kept running). Never write into a finished
            # trace: keep the handle usable for the caller but do not persist it.
            self.late_span_count += 1
            handle._ended = True
            return handle
        if self.root is None and parent is None:
            self.root = handle
        self.counters["spans"] += 1
        if kind == SpanKind.LLM:
            self.counters["llm"] += 1
        elif kind == SpanKind.TOOL:
            self.counters["tool"] += 1
        self.sink.on_span_start(record)
        return handle

    @contextmanager
    def span(self, name: str, kind: SpanKind = SpanKind.CUSTOM, **kwargs: Any) -> Iterator[ActiveSpan]:
        handle = self.start_span(name, kind, **kwargs)
        token = _current_span.set(handle)
        try:
            yield handle
        except BaseException as exc:
            if handle.record.status != SpanStatus.ERROR:
                handle.record_error(exc)
            handle.end(SpanStatus.ERROR)
            raise
        else:
            handle.end()
        finally:
            _current_span.reset(token)

    def _emit_span_end(self, rec: SpanRecord) -> None:
        if self._finished:
            self.late_span_count += 1
            log.warning("span ended after its trace finished; dropped", extra={"span_id": rec.span_id})
            return
        if rec.status == SpanStatus.ERROR:
            self.counters["error"] += 1
        if rec.kind == SpanKind.LLM:
            if rec.input_tokens is not None:
                self.tokens_in = (self.tokens_in or 0) + rec.input_tokens
            if rec.output_tokens is not None:
                self.tokens_out = (self.tokens_out or 0) + rec.output_tokens
        self.sink.on_span_end(rec)


def current_span() -> ActiveSpan | None:
    return _current_span.get()


class MemorySink:
    """Collects trace events in memory (tests and offline tooling)."""

    def __init__(self) -> None:
        self.traces: dict[str, TraceRecord] = {}
        self.spans: dict[str, SpanRecord] = {}
        self.events: list[tuple[str, str]] = []

    def on_trace_start(self, trace: TraceRecord) -> None:
        self.traces[trace.trace_id] = trace
        self.events.append(("trace_start", trace.trace_id))

    def on_span_start(self, span: SpanRecord) -> None:
        self.spans[span.span_id] = span
        self.events.append(("span_start", span.span_id))

    def on_span_end(self, span: SpanRecord) -> None:
        self.spans[span.span_id] = span
        self.events.append(("span_end", span.span_id))

    def on_trace_end(self, trace: TraceRecord) -> None:
        self.traces[trace.trace_id] = trace
        self.events.append(("trace_end", trace.trace_id))
