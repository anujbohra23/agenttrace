"""Database-backed trace sink. Each event is written in its own short transaction."""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session, sessionmaker

from app.db.session import session_scope
from app.instrumentation.types import SpanRecord, TraceRecord
from app.tracing import store

log = logging.getLogger(__name__)


class DbTraceSink:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory
        self.write_failures = 0

    def _write(self, op: str, fn, *args) -> None:
        try:
            with session_scope(self._factory) as s:
                fn(s, *args)
        except Exception:
            # Persistence problems must be loud but must not change agent behaviour; the
            # span-end/trace-end upserts are self-healing if an earlier write was lost.
            self.write_failures += 1
            log.exception("trace sink write failed", extra={"op": op})

    def on_trace_start(self, trace: TraceRecord) -> None:
        self._write("trace_start", store.upsert_trace_start, trace)

    def on_span_start(self, span: SpanRecord) -> None:
        self._write("span_start", store.insert_span_start, span)

    def on_span_end(self, span: SpanRecord) -> None:
        self._write("span_end", store.upsert_span_end, span)

    def on_trace_end(self, trace: TraceRecord) -> None:
        self._write("trace_end", store.finalize_trace, trace)
