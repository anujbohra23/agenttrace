"""V3 event ingestion: per-event validation, server-side redaction, idempotency via the ingest ledger,
out-of-order tolerance (placeholder runs, orphan spans allowed), late-event marking.

Ingested content is data. Nothing in an event is ever executed or used as an instruction.

Trust (AD-16): whether a batch is trusted is decided by the *caller* (``trusted=True`` only from the server's own
in-process recorder), never by anything in the request. Untrusted batches cannot use reserved source names, never
get verified enforcement, and always get posthoc policy evaluation. Enforcement values reported by clients are
stored verbatim as *claims*; ``enforcement_verified`` is derived by the server from its own gateway findings.

Integrity (AD-16): rejected events are recorded, and a trace with known telemetry gaps is marked ``incomplete``.
Its posthoc findings can then never be PASS (they become UNKNOWN); a FAIL supported by valid evidence stays FAIL.
Completeness only means "no known gaps": it cannot prove that an agent disclosed every action it took.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import (
    Agent,
    Handoff,
    IngestLedger,
    IngestRejection,
    PolicyFinding,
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
               "cancelled": TraceStatus.FAILED, "timed_out": TraceStatus.TIMED_OUT, "unknown": TraceStatus.RUNNING}
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled", "timed_out")
# Source names reserved for the server itself. Untrusted callers (HTTP) may never use them (AD-16).
RESERVED_SOURCE = re.compile(r"^(in_process|agenttrace\.|server:)")  # in_process, in_process_v1v2, ...
TELEMETRY_GAP_METRIC = "agenttrace.telemetry_gap"  # a client may report its own gaps: it can only lower trust
_HEX32 = re.compile(r"^[0-9a-f]{32}$")


def is_reserved_source(name: str) -> bool:
    return bool(RESERVED_SOURCE.match(name))


def server_owned(tr: Trace) -> bool:
    """A trace recorded by AgentTrace itself (built-in agents, executions): untrusted clients may not add to it."""
    return bool(tr.execution_id) or (tr.source is not None and is_reserved_source(tr.source))
_SPAN_STATUS = {"running": SpanStatus.RUNNING, "ok": SpanStatus.OK, "error": SpanStatus.ERROR,
                "cancelled": SpanStatus.ERROR, "unknown": SpanStatus.RUNNING}
OTEL_GENAI = {"gen_ai.usage.input_tokens": "input_tokens", "gen_ai.usage.output_tokens": "output_tokens",
              "gen_ai.request.model": "model"}


class IngestBatchError(Exception):
    pass


class _NotOwner(Exception):
    """An event for a trace the sender may not write, detected on the row actually used (S1.2 race re-check)."""


class IngestForbidden(Exception):
    """S1.2: the authenticated key may not write this batch's source or agent (HTTP 403; nothing is applied)."""


@dataclass(frozen=True)
class KeyBinding:
    """S1.2: what the authenticated API key may write. Built by the API from the server-side key record, never from
    request data. ``agents`` None means any agent within the allowed sources."""

    key_id: str
    sources: frozenset[str]
    agents: frozenset[str] | None = None

    @classmethod
    def from_auth(cls, auth: dict[str, Any] | None) -> KeyBinding | None:
        if not auth or auth.get("allowed_sources") is None:
            return None  # local mode, or a legacy unbound key where binding is not required (unchanged behaviour)
        agents = auth.get("allowed_agents")
        return cls(key_id=str(auth["key_id"]), sources=frozenset(auth["allowed_sources"]),
                   agents=frozenset(agents) if agents is not None else None)

    def allows_agent(self, agent_id: str | None) -> bool:
        return agent_id is None or self.agents is None or agent_id in self.agents


class SourceUnresolved(Exception):
    """S1.2: a request without a source, from a key bound to several sources (HTTP 422)."""


def resolve_source(binding: KeyBinding, declared: str | None) -> str:
    """The source a request writes: the declared one (which must be authorized), or, when none is declared, the key's
    only source. Never a client value the key is not bound to."""
    if declared is None:
        if len(binding.sources) != 1:
            raise SourceUnresolved("this API key is bound to several sources: send `source` explicitly")
        return next(iter(binding.sources))
    if declared not in binding.sources:
        raise IngestForbidden(f"this API key may not write source {declared!r}")
    return declared


def _safe(value: Any) -> Any:
    return bound_attributes({"v": redact_obj(value)}, max_chars=4000).get("v")


def _ensure_agent(s: Session, agent_id: str) -> None:
    s.execute(insert(Agent).values(id=agent_id, name=agent_id, description="registered via v3 ingestion")
              .on_conflict_do_nothing(index_elements=["id"]))


def _ensure_trace(s: Session, trace_id: str, agent_id: str, source: str, owner_key_id: str | None = None) -> Trace:
    tr = s.get(Trace, trace_id)
    if tr is None:  # child event arrived before its run event: placeholder, filled in by the run event
        # the creating event's source owns the trace from here on, placeholder or not (S1.2)
        tr = Trace(id=trace_id, agent_id=agent_id, agent_version="unknown", name="(run event not yet received)",
                   status="RUNNING", started_at=datetime.now(UTC), source=source, environment="unknown",
                   attributes={"placeholder": True}, owner_key_id=owner_key_id)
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


def _record_rejection(s: Session, *, source: str, trusted: bool, raw: Any, reason: str) -> str | None:
    """Persist a refused event. Returns its trace id when one is readable from the raw event."""
    raw_d = raw if isinstance(raw, dict) else {}
    tid_raw = raw_d.get("trace_id")
    tid = tid_raw if isinstance(tid_raw, str) and _HEX32.match(tid_raw) else None
    eid = raw_d.get("event_id") if isinstance(raw_d.get("event_id"), str) else None
    etype = raw_d.get("type") if isinstance(raw_d.get("type"), str) else None
    s.add(IngestRejection(id=new_id(), source=source, trusted=trusted, trace_id=tid,
                          event_id=eid[:64] if eid else None, event_type=etype[:32] if etype else None,
                          reason=reason[:1000], received_at=datetime.now(UTC)))
    return tid


def _add_issue(tr: Trace, issue: dict[str, Any]) -> None:
    issues = list(tr.telemetry_issues or [])
    if issue not in issues:
        issues.append(issue)
    tr.telemetry_issues = issues


def _refresh_telemetry(s: Session, tr: Trace) -> None:
    """open while running; complete when terminal with no known gaps; incomplete (sticky) with any known gap.

    S1.2: only rejections of events sent under the trace's *own* source count. Another client's refused events (even
    ones naming this trace id, before or after it exists) are kept for audit but can never make it look incomplete.
    A legacy trace without a recorded source keeps the AD-16 behaviour (any rejection counts)."""
    issues = [i for i in (tr.telemetry_issues or []) if i.get("kind") != "rejected_events"]
    q = select(func.count()).select_from(IngestRejection).where(IngestRejection.trace_id == tr.id)
    if tr.source is not None:
        q = q.where(IngestRejection.source == tr.source)
    n = s.scalar(q) or 0
    if n:
        issues.append({"kind": "rejected_events", "count": int(n)})
    tr.telemetry_issues = issues or None
    tr.telemetry_status = "incomplete" if issues else ("open" if tr.status == "RUNNING" else "complete")


def _verify_enforcement(s: Session, ev: Any, gateway_ref: str | None) -> tuple[bool | None, str]:
    """Server-derived enforcement for one tool action. ``gateway_ref`` is non-None only on the trusted path.

    Verified only if a server-written, current preflight finding with that reference exists on the same trace and
    its decision is consistent with the action (blocked <=> some DENY; otherwise no DENY)."""
    if gateway_ref is not None:
        decisions = list(s.scalars(select(PolicyFinding.decision).where(
            PolicyFinding.trace_id == ev.trace_id, PolicyFinding.stage == "preflight",
            PolicyFinding.enforced.is_(True), PolicyFinding.tool_call_ref == gateway_ref,
            PolicyFinding.superseded_at.is_(None))))
        if decisions and ((ev.status == "blocked") == ("DENY" in decisions)):
            return True, "gateway_verified"
        return False, "gateway_mismatch"
    if ev.enforcement == "enforced":
        return False, "unverified_claim"
    return None, "none"


def ingest_batch(s: Session, *, source: str, schema_version: str, agent_id: str, events: list[dict[str, Any]],
                 trusted: bool = False, binding: KeyBinding | None = None) -> dict[str, Any]:
    """Apply a batch. ``trusted`` is set only by server-side callers (the in-process recorder), never from a request.

    S1.2 ``binding`` (from the authenticated API key): the batch source and agent must be authorized, or the whole
    batch is refused (IngestForbidden); each event may only touch a trace owned by that source (its creating event's
    source), whatever its type, including late and out-of-order events. Refused events are recorded under the
    sender's source, so they never degrade the owner's telemetry."""
    if not trusted and is_reserved_source(source):
        raise IngestBatchError(f"source name {source!r} is reserved for AgentTrace itself")
    if binding is not None:
        if source not in binding.sources:
            raise IngestForbidden(f"this API key may not write source {source!r}")
        if not binding.allows_agent(agent_id):
            raise IngestForbidden(f"this API key may not write agent {agent_id!r}")
    if not schema_version.startswith("3."):
        raise IngestBatchError(f"unsupported schema_version {schema_version!r}; this endpoint accepts 3.x "
                               "(use /api/ingest/traces for v2 SDK payloads)")
    if len(events) > MAX_EVENTS:
        raise IngestBatchError(f"batch too large ({len(events)} > {MAX_EVENTS} events)")
    _ensure_agent(s, agent_id)
    res: dict[str, Any] = {"accepted": 0, "duplicates": 0, "collisions": [], "rejected": [], "late": 0,
                           "ignored_fields": 0, "traces": set(), "untrusted_gateway_refs_ignored": 0}
    touched: set[str] = set()
    rejected_traces: set[str] = set()

    def reject(raw: Any, reason: str) -> None:
        tid = _record_rejection(s, source=source, trusted=trusted, raw=raw, reason=reason)
        if tid:
            rejected_traces.add(tid)

    finished: set[str] = set()  # traces whose terminal run event was applied in this batch
    late_traces: set[str] = set()
    for i, raw in enumerate(events):
        if len(json.dumps(raw, default=str)) > MAX_EVENT_BYTES:
            res["rejected"].append({"index": i, "error": f"event larger than {MAX_EVENT_BYTES} bytes"})
            reject(raw, f"event larger than {MAX_EVENT_BYTES} bytes")
            continue
        try:
            ev = _adapter.validate_python(raw)
        except ValidationError as exc:
            res["rejected"].append({"index": i, "error": f"{exc.error_count()} validation error(s)",
                                    "details": [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()[:3]]})
            first = exc.errors()[0] if exc.errors() else {"loc": (), "msg": ""}
            reject(raw, f"validation: {first['loc']} {first['msg']}")
            continue
        known = set(type(ev).model_fields) | {"type"}
        res["ignored_fields"] += len(set(raw) - known)
        existing = s.get(Trace, ev.trace_id)
        if not trusted and existing is not None and server_owned(existing):
            # untrusted events may not be injected into a trace recorded by the server's own trusted path. Recorded
            # for audit, but it does not mark that trace incomplete (an outsider must not degrade trusted evidence).
            res["rejected"].append({"index": i, "error": "trace was recorded by AgentTrace itself; untrusted events "
                                                         "cannot be added to it"})
            _record_rejection(s, source=source, trusted=trusted, raw=raw, reason="untrusted event for a server-owned trace")
            continue
        if binding is not None:
            ev_agent = getattr(ev, "agent_id", None)
            if existing is not None and existing.source != source:
                why = ("trace has no recorded owner" if existing.source is None
                       else "trace is owned by another source")
                res["rejected"].append({"index": i, "error": f"not_trace_owner: {why}"})
                reject(raw, f"not_trace_owner: {why}")  # recorded under the sender's source: no effect on the owner
                continue
            if not binding.allows_agent(ev_agent):
                res["rejected"].append({"index": i, "error": f"agent {ev_agent!r} is not authorized for this key"})
                reject(raw, f"agent {ev_agent!r} is not authorized for this key")
                continue
        sp = s.begin_nested()
        try:
            tr = _ensure_trace(s, ev.trace_id, getattr(ev, "agent_id", None) or agent_id, source,
                               owner_key_id=binding.key_id if binding else None)
            # Re-check on the row actually used: another source may have committed this trace id between the check
            # above and here (READ COMMITTED). Never apply an event to a trace this sender does not own.
            if not trusted and server_owned(tr):
                raise _NotOwner("trace was recorded by AgentTrace itself; untrusted events cannot be added to it")
            if binding is not None and tr.source != source:
                raise _NotOwner("not_trace_owner: trace is owned by another source")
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
                reject(raw, "collision: same (source, event_id) already ingested with different content")
                continue
            if not trusted and getattr(ev, "gateway_ref", None):
                res["untrusted_gateway_refs_ignored"] += 1
            _apply(s, ev, source, agent_id, trusted=trusted)
            sp.commit()
        except _NotOwner as exc:
            sp.rollback()
            res["rejected"].append({"index": i, "error": str(exc)})
            _record_rejection(s, source=source, trusted=trusted, raw=raw, reason=str(exc))  # never degrades the owner
            continue
        except IntegrityError as exc:
            sp.rollback()
            other = s.get(Trace, ev.trace_id) if binding is not None else None
            if other is not None and other.source != source:  # lost a concurrent create of the same trace id
                res["rejected"].append({"index": i, "error": "not_trace_owner: trace is owned by another source"})
                _record_rejection(s, source=source, trusted=trusted, raw=raw,
                                  reason="not_trace_owner: trace is owned by another source")
                continue
            res["rejected"].append({"index": i, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            reject(raw, f"apply: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        except Exception as exc:  # one bad event never poisons the batch
            sp.rollback()
            res["rejected"].append({"index": i, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            reject(raw, f"apply: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        res["accepted"] += 1
        res["late"] += int(late)
        touched.add(ev.trace_id)
        if ev.type == "run" and ev.status in TERMINAL_RUN_STATUSES:
            finished.add(ev.trace_id)
        elif late:
            late_traces.add(ev.trace_id)
    for tid in touched:
        t_row = s.get(Trace, tid)
        if t_row is not None:
            agg = store.compute_trace_aggregates(s, tid)
            for k, v in agg.items():
                setattr(t_row, k, v)
    if not trusted:  # built-in in-process traces fail loudly on any rejection instead (the recorder raises)
        s.flush()
        for tid in touched | rejected_traces:
            t_row = s.get(Trace, tid)
            if t_row is not None and not server_owned(t_row):
                was = t_row.telemetry_status
                _refresh_telemetry(s, t_row)
                if was != "incomplete" and t_row.telemetry_status == "incomplete" and tid not in finished:
                    late_traces.add(tid)  # evidence became known-incomplete after evaluation: re-evaluate
    s.execute(update(Agent).where(Agent.id == agent_id).values(name=Agent.name))
    res["traces"] = sorted(touched)
    if not trusted:  # every untrusted batch gets posthoc evaluation; built-in agents evaluate in their own runners
        res["policy_evaluation"] = _evaluate_finished(s, finished, late_traces)
    return res


def _evaluate_finished(s: Session, finished: set[str], late_traces: set[str]) -> dict[str, Any]:
    """Generic posthoc evaluation for externally reported runs (any SDK agent): when a run finishes, evaluate
    every active posthoc policy over its recorded evidence and open incidents for high/critical FAILs. If
    events arrive after the run already finished and was evaluated, its posthoc findings are recomputed from
    the now more complete evidence (findings are derived data; incidents are deduplicated)."""
    from app.v3.incidents import from_policy_findings
    from app.v3.policy.service import evaluate_trace

    out: dict[str, Any] = {}

    def current_posthoc(t: str) -> tuple[Any, ...]:
        return (PolicyFinding.trace_id == t, PolicyFinding.stage == "posthoc", PolicyFinding.enforced.is_(False),
                PolicyFinding.superseded_at.is_(None))

    redo = {t for t in late_traces - finished if s.scalar(select(PolicyFinding.id).where(*current_posthoc(t)).limit(1))}
    for tid in sorted(finished | redo):
        sp = s.begin_nested()
        try:
            # Auditable re-evaluation: earlier posthoc findings are kept and marked superseded, never deleted.
            # Gateway (preflight) findings and release decisions are never touched.
            s.execute(update(PolicyFinding).where(*current_posthoc(tid)).values(
                superseded_at=datetime.now(UTC), superseded_reason="late_events" if tid in redo else "reevaluated"))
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


def _apply(s: Session, ev: Any, source: str, default_agent: str, *, trusted: bool = False) -> None:
    t = ev.type
    if t == "run":
        _ensure_agent(s, ev.agent_id)
        tr = s.get(Trace, ev.trace_id)
        assert tr is not None
        tr.agent_id, tr.agent_version, tr.name = ev.agent_id, ev.agent_version, ev.name
        tr.workflow_id, tr.environment, tr.source = ev.workflow_id, ev.environment, source
        tr.started_at = ev.started_at
        if ev.input is not None:  # a later run event without input (e.g. the terminal one) keeps the recorded input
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
        if ev.closed_by:  # someone other than the agent ended the run: known telemetry gap (lowers trust only)
            _add_issue(tr, {"kind": "closed_by_runner", "status": ev.status})
        if ev.status in TERMINAL_RUN_STATUSES:
            # spans still running when the run ends were interrupted (same rule as V1 traces); the applied effect of
            # every tool call stays exactly as reported (unknown stays unknown)
            s.execute(update(Span).where(Span.trace_id == ev.trace_id, Span.status == SpanStatus.RUNNING.value)
                      .values(status=SpanStatus.ERROR.value, error_category="interrupted",
                              error_message="Span was still running when its run ended.",
                              ended_at=ev.ended_at or datetime.now(UTC)))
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
        gateway_ref = ev.gateway_ref if trusted else None  # a client-supplied gateway reference is never honoured
        verified, basis = _verify_enforcement(s, ev, gateway_ref)
        s.add(ToolCall(id=new_id(), trace_id=ev.trace_id, span_id=ev.span_id, agent_id=ev.agent_id or default_agent,
                       tool_name=ev.tool_name, tool_version=ev.tool_version, effect=ev.effect,
                       arguments=_safe(ev.arguments) or {}, result=_safe(ev.result), status=ev.status,
                       attempt=ev.attempt, idempotency_key=ev.idempotency_key, simulated=ev.simulated,
                       attempted=ev.attempted, applied_effect=ev.applied_effect, enforcement=ev.enforcement,
                       enforcement_verified=verified, enforcement_basis=basis, gateway_ref=gateway_ref,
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
        if ev.name == TELEMETRY_GAP_METRIC:  # a reporter declaring its own telemetry gap (can only lower trust)
            tr = s.get(Trace, ev.trace_id)
            if tr is not None:
                _add_issue(tr, {"kind": "reported_gap", "event_id": ev.event_id, "detail": _safe(ev.details) or {}})

