"""V3 event ingestion: per-event validation, server-side redaction, idempotency via the ingest ledger,
out-of-order tolerance (placeholder runs, orphan spans allowed), late-event marking.

Ingested content is data. Nothing in an event is ever executed or used as an instruction.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import (
    Agent,
    Handoff,
    IngestLedger,
    RunMetric,
    Span,
    StateTransition,
    ToolCall,
    Trace,
    TraceLink,
)
from app.instrumentation.redaction import bound_attributes, redact_obj, to_preview
from app.instrumentation.types import SpanKind, SpanRecord, SpanStatus, TraceStatus
from app.tracing import store
from app.v3.contracts import TRACEPARENT, V3Event

log = logging.getLogger(__name__)

MAX_EVENTS = 1000
MAX_EVENT_BYTES = 64_000
_adapter: TypeAdapter[Any] = TypeAdapter(V3Event)
_RUN_STATUS = {"running": TraceStatus.RUNNING, "completed": TraceStatus.COMPLETED, "failed": TraceStatus.FAILED,
               "cancelled": TraceStatus.FAILED, "unknown": TraceStatus.RUNNING}
_SPAN_STATUS = {"running": SpanStatus.RUNNING, "ok": SpanStatus.OK, "error": SpanStatus.ERROR,
                "cancelled": SpanStatus.ERROR, "unknown": SpanStatus.RUNNING}
OTEL_GENAI = {"gen_ai.usage.input_tokens": "input_tokens", "gen_ai.usage.output_tokens": "output_tokens",
              "gen_ai.request.model": "model"}


class IngestBatchError(Exception):
    pass


def _safe(value: Any) -> Any:
    return bound_attributes({"v": redact_obj(value)}, max_chars=4000).get("v")


def _ensure_agent(s: Session, agent_id: str) -> None:
    s.execute(insert(Agent).values(id=agent_id, name=agent_id, description="registered via v3 ingestion")
              .on_conflict_do_nothing(index_elements=["id"]))


def _ensure_trace(s: Session, trace_id: str, agent_id: str, source: str) -> Trace:
    tr = s.get(Trace, trace_id)
    if tr is None:  # child event arrived before its run event: placeholder, filled in by the run event
        tr = Trace(id=trace_id, agent_id=agent_id, agent_version="unknown", name="(run event not yet received)",
                   status="RUNNING", started_at=datetime.now(UTC), source=source, environment="unknown",
                   attributes={"placeholder": True})
        s.add(tr)
        s.flush()
    return tr


def _ledger(s: Session, source: str, ev: Any, raw: dict[str, Any], late: bool) -> str:
    digest = stable_hash(raw, length=64)
    row = s.get(IngestLedger, (source, ev.event_id))
    if row is not None:
        return "duplicate" if row.digest == digest else "collision"
    s.add(IngestLedger(source=source, event_id=ev.event_id, event_type=ev.type, trace_id=ev.trace_id, digest=digest,
                       status="late" if late else "applied"))
    s.flush()
    return "new"


def ingest_batch(s: Session, *, source: str, schema_version: str, agent_id: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    if not schema_version.startswith("3."):
        raise IngestBatchError(f"unsupported schema_version {schema_version!r}; this endpoint accepts 3.x "
                               "(use /api/ingest/traces for v2 SDK payloads)")
    if len(events) > MAX_EVENTS:
        raise IngestBatchError(f"batch too large ({len(events)} > {MAX_EVENTS} events)")
    _ensure_agent(s, agent_id)
    res: dict[str, Any] = {"accepted": 0, "duplicates": 0, "collisions": [], "rejected": [], "late": 0,
                           "ignored_fields": 0, "traces": set()}
    touched: set[str] = set()
    finished: set[str] = set()  # traces whose terminal run event was applied in this batch
    late_traces: set[str] = set()
    for i, raw in enumerate(events):
        if len(json.dumps(raw, default=str)) > MAX_EVENT_BYTES:
            res["rejected"].append({"index": i, "error": f"event larger than {MAX_EVENT_BYTES} bytes"})
            continue
        try:
            ev = _adapter.validate_python(raw)
        except ValidationError as exc:
            res["rejected"].append({"index": i, "error": f"{exc.error_count()} validation error(s)",
                                    "details": [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()[:3]]})
            continue
        known = set(type(ev).model_fields) | {"type"}
        res["ignored_fields"] += len(set(raw) - known)
        sp = s.begin_nested()
        try:
            tr = _ensure_trace(s, ev.trace_id, getattr(ev, "agent_id", None) or agent_id, source)
            late = tr.status != "RUNNING" and ev.type != "run"
            state = _ledger(s, source, ev, raw, late)
            if state == "duplicate":
                res["duplicates"] += 1
                sp.commit()
                continue
            if state == "collision":
                res["collisions"].append({"index": i, "event_id": ev.event_id,
                                          "error": "same (source, event_id) already ingested with different content"})
                sp.rollback()
                continue
            _apply(s, ev, source, agent_id)
            sp.commit()
        except Exception as exc:  # one bad event never poisons the batch
            sp.rollback()
            res["rejected"].append({"index": i, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            continue
        res["accepted"] += 1
        res["late"] += int(late)
        touched.add(ev.trace_id)
        if ev.type == "run" and ev.status in ("completed", "failed", "cancelled"):
            finished.add(ev.trace_id)
        elif late:
            late_traces.add(ev.trace_id)
    for tid in touched:
        t_row = s.get(Trace, tid)
        if t_row is not None:
            agg = store.compute_trace_aggregates(s, tid)
            for k, v in agg.items():
                setattr(t_row, k, v)
    s.execute(update(Agent).where(Agent.id == agent_id).values(name=Agent.name))
    res["traces"] = sorted(touched)
    if source != "in_process":  # built-in agents evaluate in their own runners
        res["policy_evaluation"] = _evaluate_finished(s, finished, late_traces)
    return res


def _evaluate_finished(s: Session, finished: set[str], late_traces: set[str]) -> dict[str, Any]:
    """Generic posthoc evaluation for externally reported runs (any SDK agent): when a run finishes, evaluate
    every active posthoc policy over its recorded evidence and open incidents for high/critical FAILs. If
    events arrive after the run already finished and was evaluated, its posthoc findings are recomputed from
    the now more complete evidence (findings are derived data; incidents are deduplicated)."""
    from sqlalchemy import delete

    from app.db.models import PolicyFinding
    from app.v3.incidents import from_policy_findings
    from app.v3.policy.service import evaluate_trace

    out: dict[str, Any] = {}
    redo = {t for t in late_traces - finished
            if s.scalar(select(PolicyFinding.id).where(PolicyFinding.trace_id == t, PolicyFinding.stage == "posthoc").limit(1))}
    for tid in sorted(finished | redo):
        sp = s.begin_nested()
        try:
            if tid in redo:
                s.execute(delete(PolicyFinding).where(PolicyFinding.trace_id == tid, PolicyFinding.stage == "posthoc",
                                                      PolicyFinding.enforced.is_(False)))
            results = evaluate_trace(s, tid)
            tr = s.get(Trace, tid)
            opened = from_policy_findings(s, tid, tr.agent_id if tr else "unknown", results, severities=("critical", "high"))
            sp.commit()
            out[tid] = {"evaluated": len(results), "fail": [r["policy_id"] for r in results if r["result"] == "FAIL"],
                        "unknown": [r["policy_id"] for r in results if r["result"] == "UNKNOWN"],
                        "incidents_opened": opened, "reevaluated_after_late_events": tid in redo}
        except Exception as exc:  # observability must not reject the batch; the error is reported to the client
            sp.rollback()
            log.exception("posthoc policy evaluation failed", extra={"trace_id": tid})
            out[tid] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return out


def _apply(s: Session, ev: Any, source: str, default_agent: str) -> None:
    t = ev.type
    if t == "run":
        _ensure_agent(s, ev.agent_id)
        tr = s.get(Trace, ev.trace_id)
        assert tr is not None
        tr.agent_id, tr.agent_version, tr.name = ev.agent_id, ev.agent_version, ev.name
        tr.workflow_id, tr.environment, tr.source = ev.workflow_id, ev.environment, source
        tr.started_at = ev.started_at
        tr.input_preview = to_preview(redact_obj(ev.input), 2000)
        if ev.output is not None:
            tr.output_preview = to_preview(redact_obj(ev.output), 2000)
        if ev.status != "running" or tr.status == "RUNNING":
            tr.status = _RUN_STATUS[ev.status].value
        if ev.ended_at:
            tr.ended_at = ev.ended_at
            tr.duration_ms = (ev.ended_at - ev.started_at).total_seconds() * 1000
        if ev.synthetic_fault:
            tr.synthetic_fault = ev.synthetic_fault
        attrs = {k: v for k, v in (tr.attributes or {}).items() if k != "placeholder"}
        attrs["v3"] = {"config_version": ev.config_version, "config_hash": ev.config_hash, "status": ev.status}
        tr.attributes = attrs
        if ev.parent_traceparent:
            m = TRACEPARENT.match(ev.parent_traceparent)
            assert m is not None
            parent_trace, parent_span = m.group(1), m.group(2)
            if s.get(Trace, parent_trace) is not None:
                root = s.scalar(select(Span.id).where(Span.trace_id == ev.trace_id, Span.parent_span_id.is_(None)))
                s.add(TraceLink(id=new_id(), trace_id=parent_trace, from_span_id=parent_span,
                                to_span_id=root or "0" * 16, to_trace_id=ev.trace_id, link_type="causes",
                                attributes={"via": "traceparent"}, source=source, event_id=f"{ev.event_id}:tp"))
            else:
                tr.attributes = {**tr.attributes, "unresolved_parent_traceparent": ev.parent_traceparent}
    elif t == "span":
        attrs = dict(ev.attributes)
        for otel, field in OTEL_GENAI.items():  # partial OpenTelemetry GenAI mapping
            if otel in attrs and getattr(ev, field) is None:
                setattr(ev, field, attrs[otel])
        if ev.status == "cancelled":
            ev.error_category = ev.error_category or "cancelled"
        owner = s.get(Trace, ev.trace_id)
        if owner is not None and owner.status != "RUNNING":
            attrs["arrived_after_terminal_state"] = True
        rec = SpanRecord(span_id=ev.span_id, trace_id=ev.trace_id, parent_span_id=ev.parent_span_id, name=ev.name,
                         kind=SpanKind(ev.kind), sequence=0, started_at=ev.started_at, status=_SPAN_STATUS[ev.status],
                         ended_at=ev.ended_at, input_preview=to_preview(redact_obj(ev.input), 2000),
                         output_preview=to_preview(redact_obj(ev.output), 2000), attributes=bound_attributes(attrs),
                         tool_name=ev.tool_name, model_name=ev.model, input_tokens=ev.input_tokens,
                         output_tokens=ev.output_tokens, error_category=ev.error_category,
                         error_message=ev.error_message)
        if ev.ended_at is not None:
            rec.duration_ms = max(0.0, (ev.ended_at - ev.started_at).total_seconds() * 1000)
        existing = s.get(Span, ev.span_id)
        if existing is not None and existing.trace_id != ev.trace_id:
            raise ValueError("span_id already belongs to another trace")
        if ev.status == "running":
            store.insert_span_start(s, rec)
        else:
            store.upsert_span_end(s, rec)
        s.execute(update(Span).where(Span.id == ev.span_id).values(
            actor=ev.actor, source=source, schema_version="3.0"))
    elif t == "tool_call":
        s.add(ToolCall(id=new_id(), trace_id=ev.trace_id, span_id=ev.span_id, agent_id=ev.agent_id or default_agent,
                       tool_name=ev.tool_name, tool_version=ev.tool_version, effect=ev.effect,
                       arguments=_safe(ev.arguments) or {}, result=_safe(ev.result), status=ev.status,
                       attempt=ev.attempt, idempotency_key=ev.idempotency_key, simulated=ev.simulated,
                       attempted=ev.attempted, applied_effect=ev.applied_effect, enforcement=ev.enforcement,
                       error_category=ev.error_category, started_at=ev.started_at, ended_at=ev.ended_at,
                       source=source, event_id=ev.event_id))
    elif t == "handoff":
        fields = [{"name": f.name, "value": _safe(f.value), "unit": f.unit, "source_ref": f.source_ref,
                   "digest": stable_hash(f.value)} for f in ev.fields]
        s.add(Handoff(id=new_id(), trace_id=ev.trace_id, workflow_id=ev.workflow_id, from_agent=ev.from_agent,
                      to_agent=ev.to_agent, from_span_id=ev.from_span_id, to_span_id=ev.to_span_id,
                      payload_schema=ev.payload_schema, fields=fields, payload_digest=stable_hash(fields, 64),
                      transformations=ev.transformations, delivery=ev.delivery, sent_at=ev.sent_at,
                      received_at_target=ev.received_at, source=source, event_id=ev.event_id))
    elif t == "state_transition":
        ch = [{"field": c.field, "before": _safe(c.before), "after": _safe(c.after)} for c in ev.changes]
        s.add(StateTransition(id=new_id(), trace_id=ev.trace_id, span_id=ev.span_id, agent_id=ev.agent_id,
                              entity=ev.entity, before_digest=stable_hash([c["before"] for c in ch]),
                              after_digest=stable_hash([c["after"] for c in ch]), changes=ch,
                              observation=ev.observation, at=ev.at, source=source, event_id=ev.event_id))
    elif t == "link":
        s.add(TraceLink(id=new_id(), trace_id=ev.trace_id, from_span_id=ev.from_span_id, to_span_id=ev.to_span_id,
                        to_trace_id=ev.to_trace_id, link_type=ev.link_type, attributes=_safe(ev.attributes) or {},
                        source=source, event_id=ev.event_id))
    else:  # metric / evaluation
        s.add(RunMetric(id=new_id(), trace_id=ev.trace_id, span_id=ev.span_id, name=ev.name, kind=ev.type,
                        value=ev.value, unit=ev.unit, passed=ev.passed, details=_safe(ev.details) or {},
                        source=source, event_id=ev.event_id))

