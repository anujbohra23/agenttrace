"""Idempotent trace/span persistence.

Both the in-process ``DbTraceSink`` and the HTTP ingestion endpoint go through these
functions, so the same rules apply to every producer:

* span start  -> INSERT ... ON CONFLICT DO NOTHING (duplicate starts are no-ops)
* span end    -> UPSERT that only overwrites a row still in RUNNING state, i.e. a completed
                 span is immutable and duplicate/late completions are ignored
* trace end   -> aggregates (span/tool/LLM/error counts, tokens) are recomputed from the
                 stored spans, never trusted from the client
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Span, Trace
from app.instrumentation.types import SpanRecord, SpanStatus, TraceRecord

_SPAN_COLUMNS = {c.name for c in Span.__table__.columns}
_TRACE_COLUMNS = {c.name for c in Trace.__table__.columns}


def _span_row(rec: SpanRecord) -> dict[str, Any]:
    data = asdict(rec)
    data["id"] = data.pop("span_id")
    data["kind"] = str(rec.kind)
    data["status"] = str(rec.status)
    actor = rec.attributes.get("actor")
    if isinstance(actor, str) and actor:
        data["actor"] = actor[:64]
    return {k: v for k, v in data.items() if k in _SPAN_COLUMNS}


def _trace_row(rec: TraceRecord) -> dict[str, Any]:
    data = asdict(rec)
    data["id"] = data.pop("trace_id")
    data["status"] = str(rec.status)
    return {k: v for k, v in data.items() if k in _TRACE_COLUMNS}


def upsert_trace_start(session: Session, rec: TraceRecord) -> None:
    stmt = insert(Trace).values(**_trace_row(rec)).on_conflict_do_nothing(index_elements=["id"])
    session.execute(stmt)


def insert_span_start(session: Session, rec: SpanRecord) -> bool:
    stmt = insert(Span).values(**_span_row(rec)).on_conflict_do_nothing(index_elements=["id"]).returning(Span.id)
    # RETURNING yields a row only if the insert happened (rowcount is unreliable for INSERT).
    return session.execute(stmt).first() is not None


def upsert_span_end(session: Session, rec: SpanRecord) -> bool:
    """Record span completion. Returns False if the span was already completed."""
    row = _span_row(rec)
    base = insert(Span).values(**row)
    update_cols = {k: base.excluded[k] for k in row if k not in {"id", "trace_id", "started_at", "sequence"}}
    stmt = base.on_conflict_do_update(
        index_elements=["id"], set_=update_cols, where=(Span.status == SpanStatus.RUNNING.value)
    ).returning(Span.id)
    return session.execute(stmt).first() is not None


def compute_trace_aggregates(session: Session, trace_id: str) -> dict[str, Any]:
    q = select(
        func.count(Span.id),
        func.count(case((Span.kind == "llm", 1))),
        func.count(case((Span.kind == "tool", 1))),
        func.count(case((Span.status == "ERROR", 1))),
        # SUM over NULLs is NULL -> unknown tokens stay unknown.
        func.sum(case((Span.kind == "llm", Span.input_tokens))),
        func.sum(case((Span.kind == "llm", Span.output_tokens))),
    ).where(Span.trace_id == trace_id)
    spans, llm, tools, errors, tin, tout = session.execute(q).one()
    return {
        "span_count": spans,
        "llm_call_count": llm,
        "tool_call_count": tools,
        "error_span_count": errors,
        "input_tokens": int(tin) if tin is not None else None,
        "output_tokens": int(tout) if tout is not None else None,
    }


def finalize_trace(session: Session, rec: TraceRecord) -> None:
    upsert_trace_start(session, rec)
    # Spans left RUNNING when the trace ends were interrupted: close them explicitly.
    session.execute(
        update(Span)
        .where(Span.trace_id == rec.trace_id, Span.status == SpanStatus.RUNNING.value)
        .values(status=SpanStatus.ERROR.value, error_category="interrupted",
                error_message="Span was still running when its trace ended.")
    )
    values = _trace_row(rec)
    values.pop("id")
    values.update(compute_trace_aggregates(session, rec.trace_id))
    session.execute(update(Trace).where(Trace.id == rec.trace_id).values(**values))
