from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import ensure_trace_readable, get_db, not_found
from app.db.models import Span, Trace
from app.instrumentation.redaction import bound_attributes, to_preview
from app.instrumentation.types import SpanKind, SpanRecord, SpanStatus, TraceRecord, TraceStatus
from app.tracing import queries, store

router = APIRouter(tags=["traces"])


@router.get("/traces")
def list_traces(request: Request, agent_id: str | None = None, status: str | None = None, q: str | None = Query(None, max_length=200),
                since: datetime | None = None, until: datetime | None = None, has_errors: bool | None = None,
                eval_run_id: str | None = None, experiment_id: str | None = None, synthetic: bool | None = None,
                limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.auth.scope import auth_of, member_sources

    return queries.list_traces(db, agent_id=agent_id, status=status, search=q, since=since, until=until,
                               has_errors=has_errors, eval_run_id=eval_run_id, experiment_id=experiment_id,
                               synthetic=synthetic, limit=limit, offset=offset,
                               sources=member_sources(auth_of(request)))


@router.get("/traces/{trace_id}")
def trace_detail(trace_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ensure_trace_readable(request, db, trace_id)  # S1.2 read_own: 404 for anything not owned
    d = queries.get_trace_detail(db, trace_id)
    if d is None:
        raise not_found("trace")
    return d


@router.get("/traces/{trace_id}/spans/{span_id}")
def span_detail(trace_id: str, span_id: str, request: Request,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ensure_trace_readable(request, db, trace_id)  # read_own keys and P4-C scoped members: 404 unless owned
    s = db.get(Span, span_id)
    t = db.get(Trace, trace_id)
    if s is None or t is None or s.trace_id != trace_id:
        raise not_found("span")
    return queries.span_dict(s, t.started_at)


@router.get("/metrics/overview")
def overview(agent_id: str | None = "research_agent", db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return queries.overview(db, agent_id=agent_id or None)


# ---- ingestion -------------------------------------------------------------------------


class IngestSpan(BaseModel):
    span_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    parent_span_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    name: str = Field(max_length=200)
    kind: SpanKind = SpanKind.CUSTOM
    status: SpanStatus
    started_at: datetime
    ended_at: datetime | None = None
    input: Any = None
    output: Any = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    tool_name: str | None = Field(default=None, max_length=64)
    model_name: str | None = Field(default=None, max_length=128)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    error_category: str | None = Field(default=None, max_length=48)
    error_message: str | None = Field(default=None, max_length=2000)


class IngestBatch(BaseModel):
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    agent_id: str = Field(max_length=64)
    agent_version: str = Field(default="external", max_length=32)
    name: str = Field(default="external trace", max_length=200)
    started_at: datetime
    status: TraceStatus = TraceStatus.RUNNING
    ended_at: datetime | None = None
    spans: list[IngestSpan] = Field(max_length=500)
    # S1.2 (optional, additive): the source this V2 batch writes. Omitted: the key's only authorized source.
    source: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")


def _forbidden(code: str, message: str, status: int = 403) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


@router.post("/ingest/traces", status_code=202)
def ingest(batch: IngestBatch, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Idempotent span ingestion for external producers. Re-sending a span is a no-op once it has
    completed; aggregates are recomputed server-side. Previews are redacted and truncated.

    S1.2: with a source-bound key the batch writes one authorized source, and may only touch a trace that source
    owns (or create a new one)."""
    from app.v3.ingest import IngestForbidden, KeyBinding, SourceUnresolved, is_reserved_source, resolve_source

    if batch.source is not None and is_reserved_source(batch.source):
        raise _forbidden("validation_error", f"source name {batch.source!r} is reserved for AgentTrace itself", 422)
    binding = KeyBinding.from_auth(getattr(request.state, "auth", None))
    source = batch.source
    if binding is not None:
        try:
            source = resolve_source(binding, batch.source)
        except IngestForbidden as exc:
            raise _forbidden("forbidden", str(exc)) from exc
        except SourceUnresolved as exc:
            raise _forbidden("source_required", str(exc), 422) from exc
        if not binding.allows_agent(batch.agent_id):
            raise _forbidden("forbidden", f"this API key may not write agent {batch.agent_id!r}")
    from app.v3 import quota

    quota.enforce(request, len(batch.spans) + 1)  # S1.4: the trace header counts as one event
    existing = db.get(Trace, batch.trace_id)
    if existing is not None and existing.agent_id != batch.agent_id:
        raise HTTPException(409, detail={"code": "conflict", "message": "trace_id belongs to another agent"})
    from app.v3.ingest import server_owned

    if existing is not None and server_owned(existing):  # AD-16: no untrusted writes into server-recorded traces
        raise HTTPException(409, detail={"code": "conflict", "message": "trace_id was recorded by AgentTrace itself"})
    if binding is not None and existing is not None and existing.source != source:
        why = "has no recorded owner" if existing.source is None else "is owned by another source"
        raise _forbidden("not_trace_owner", f"trace_id {why}", 409)
    rec = TraceRecord(trace_id=batch.trace_id, agent_id=batch.agent_id, agent_version=batch.agent_version,
                      name=batch.name, started_at=batch.started_at, status=batch.status, ended_at=batch.ended_at,
                      attributes={"source": "ingest_api"})
    store.upsert_trace_start(db, rec)
    if existing is None and source is not None:
        # claim the new trace for this source; under a concurrent create of the same id only one claim can win
        from sqlalchemy import select, update

        db.execute(update(Trace).where(Trace.id == batch.trace_id, Trace.source.is_(None))
                   .values(source=source, owner_key_id=binding.key_id if binding else None))
        db.flush()
        if binding is not None and db.scalar(select(Trace.source).where(Trace.id == batch.trace_id)) != source:
            raise _forbidden("not_trace_owner", "trace_id is owned by another source", 409)
    accepted = ignored = 0
    for sp in batch.spans:
        duration = ((sp.ended_at - sp.started_at).total_seconds() * 1000) if sp.ended_at else None
        if duration is not None and duration < 0:
            raise HTTPException(422, detail={"code": "invalid_span", "message": f"span {sp.span_id} ends before it starts"})
        r = SpanRecord(span_id=sp.span_id, trace_id=batch.trace_id, parent_span_id=sp.parent_span_id, name=sp.name,
                       kind=sp.kind, sequence=0, started_at=sp.started_at, status=sp.status, ended_at=sp.ended_at,
                       duration_ms=duration, input_preview=to_preview(sp.input, 2000),
                       output_preview=to_preview(sp.output, 2000), attributes=bound_attributes(sp.attributes),
                       tool_name=sp.tool_name, model_name=sp.model_name, input_tokens=sp.input_tokens,
                       output_tokens=sp.output_tokens, error_category=sp.error_category,
                       error_message=sp.error_message)
        changed = store.insert_span_start(db, r) if sp.status == SpanStatus.RUNNING else store.upsert_span_end(db, r)
        accepted += int(changed)
        ignored += int(not changed)
    if batch.status != TraceStatus.RUNNING:
        if batch.ended_at:
            rec.duration_ms = (batch.ended_at - batch.started_at).total_seconds() * 1000
        store.finalize_trace(db, rec)
    return {"trace_id": batch.trace_id, "accepted": accepted, "ignored_duplicates": ignored}
