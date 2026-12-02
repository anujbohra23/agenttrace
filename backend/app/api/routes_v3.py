from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import ensure_trace_readable, get_db, not_found
from app.api.routes_agents import request_error
from app.core.config import get_settings, source_binding_required
from app.db.models import AgentRegistration
from app.execution.service import ExecutionRequestError
from app.v3 import registry as reg
from app.v3.contracts import ID, AgentRegistrationIn
from app.v3.ingest import (
    IngestBatchError,
    IngestForbidden,
    KeyBinding,
    SourceUnresolved,
    ingest_batch,
    is_reserved_source,
    resolve_source,
)

router = APIRouter(prefix="/v3", tags=["v3"])


@router.get("/agents")
def list_agents(request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.auth.scope import auth_of, member_sources, restrict

    ms = member_sources(auth_of(request))  # P4-C: a scoped member sees agents registered by their sources only
    q = restrict(select(AgentRegistration), auth_of(request), AgentRegistration.owner_source)
    rows = list(db.scalars(q.order_by(AgentRegistration.integration, AgentRegistration.agent_id)))
    stats = reg.agent_stats(db, [r.agent_id for r in rows], sources=ms)
    return {"items": [reg.registration_json(r, stats.get(r.agent_id)) for r in rows]}


@router.get("/agents/{agent_id}")
def get_agent(agent_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.auth.scope import auth_of, member_sources, source_visible

    r = db.get(AgentRegistration, agent_id)
    if r is None or not source_visible(auth_of(request), r.owner_source):
        raise not_found("agent registration")
    return reg.registration_json(r, reg.agent_stats(db, [agent_id], sources=member_sources(auth_of(request)))[agent_id])


@router.post("/agents/register")
def register(body: AgentRegistrationIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """SDK self-registration. Declared capabilities are recorded; the effective level is decided by the server.
    S1.2: with a source-bound key, the agent belongs to the key's source and its allowed agents apply."""
    binding = KeyBinding.from_auth(getattr(request.state, "auth", None))
    owner = None
    if binding is not None:
        try:
            owner = resolve_source(binding, body.source)
        except IngestForbidden as exc:
            raise HTTPException(403, detail={"code": "forbidden", "message": str(exc)}) from exc
        except SourceUnresolved as exc:
            raise HTTPException(422, detail={"code": "source_required", "message": str(exc)}) from exc
        if not binding.allows_agent(body.agent_id):
            raise HTTPException(403, detail={"code": "forbidden",
                                             "message": f"this API key may not register agent {body.agent_id!r}"})
    try:
        return reg.registration_json(reg.register_sdk_agent(db, body, owner_source=owner))
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc


class IngestBody(BaseModel):
    schema_version: str = Field(max_length=16)
    source: str = Field(pattern=ID)
    agent_id: str = Field(pattern=ID)
    events: list[dict[str, Any]] = Field(max_length=1000)

    @field_validator("source")
    @classmethod
    def _not_reserved(cls, v: str) -> str:
        if is_reserved_source(v):  # AD-16: only the server's own in-process path may use reserved source names
            raise ValueError(f"source name {v!r} is reserved for AgentTrace itself")
        return v


@router.post("/ingest", status_code=202)
def ingest(body: IngestBody, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    # S1.2: what the authenticated key may write comes from the server-side key record, never from the request
    binding = KeyBinding.from_auth(getattr(request.state, "auth", None))
    if binding is None or (body.source in binding.sources and binding.allows_agent(body.agent_id)):
        from app.v3 import quota

        quota.enforce(request, len(body.events))  # S1.4: an unauthorized batch is refused below, uncounted
    try:
        out = ingest_batch(db, source=body.source, schema_version=body.schema_version, agent_id=body.agent_id,
                           events=body.events, trusted=False, binding=binding)  # HTTP is never trusted (AD-16)
    except IngestBatchError as exc:
        raise HTTPException(422, detail={"code": "unsupported_batch", "message": str(exc)}) from exc
    except IngestForbidden as exc:
        raise HTTPException(403, detail={"code": "forbidden", "message": str(exc)}) from exc
    reg.touch(db, body.agent_id)
    return out


@router.get("/runner/identity")
def runner_identity(request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """E1: who this runner key is, before a runner executes anything: type, scopes (after the type's ceiling),
    bindings and expiry. Only `runner` keys reach this (the `evaluate` scope); never the secret or its hash."""
    from app.db.models import ApiKey

    auth = getattr(request.state, "auth", None) or {}
    key = db.get(ApiKey, auth.get("key_id") or "")
    if key is None:
        raise HTTPException(403, detail={"code": "forbidden", "message": "a runner API key is required"})
    return {"key_id": key.id, "name": key.name, "prefix": key.key_prefix, "type": auth.get("key_type"),
            "scopes": sorted(str(auth.get("scopes", "")).split()), "sources": auth.get("allowed_sources"),
            "agents": auth.get("allowed_agents"), "expires_at": key.expires_at,
            "source_binding_required": source_binding_required(get_settings())}


@router.get("/traces/{trace_id}/events")
def trace_events(trace_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """V3 causal events recorded for a trace (tool calls, handoffs, state transitions, links, metrics)."""
    from app.db.models import Handoff, RunMetric, StateTransition, ToolCall, Trace, TraceLink

    ensure_trace_readable(request, db, trace_id)  # S1.2 read_own: 404 for anything not owned

    if db.get(Trace, trace_id) is None:
        raise not_found("trace")

    def rows(model: Any, order: Any) -> list[Any]:
        return list(db.scalars(select(model).where(model.trace_id == trace_id).order_by(order)))
    return {
        "tool_calls": [{"id": t.id, "span_id": t.span_id, "agent_id": t.agent_id, "tool_name": t.tool_name,
                        "tool_version": t.tool_version, "effect": t.effect, "arguments": t.arguments, "result": t.result,
                        "status": t.status, "attempt": t.attempt, "idempotency_key": t.idempotency_key,
                        "simulated": t.simulated, "attempted": t.attempted, "applied_effect": t.applied_effect,
                        # `enforcement` is the reporter's claim; `enforcement_verified` is derived by the server (AD-16)
                        "enforcement": t.enforcement, "enforcement_verified": t.enforcement_verified,
                        "enforcement_basis": t.enforcement_basis, "gateway_ref": t.gateway_ref,
                        "error_category": t.error_category, "started_at": t.started_at}
                       for t in rows(ToolCall, ToolCall.started_at)],
        "handoffs": [{"id": h.id, "from_agent": h.from_agent, "to_agent": h.to_agent, "from_span_id": h.from_span_id,
                      "to_span_id": h.to_span_id, "payload_schema": h.payload_schema, "fields": h.fields,
                      "transformations": h.transformations, "delivery": h.delivery, "sent_at": h.sent_at}
                     for h in rows(Handoff, Handoff.sent_at)],
        "state_transitions": [{"id": x.id, "span_id": x.span_id, "agent_id": x.agent_id, "entity": x.entity,
                               "changes": x.changes, "observation": x.observation, "at": x.at}
                              for x in rows(StateTransition, StateTransition.at)],
        "links": [{"id": x.id, "from_span_id": x.from_span_id, "to_span_id": x.to_span_id, "to_trace_id": x.to_trace_id,
                   "link_type": x.link_type, "attributes": x.attributes} for x in rows(TraceLink, TraceLink.received_at)],
        "metrics": [{"id": x.id, "span_id": x.span_id, "name": x.name, "kind": x.kind, "value": x.value,
                     "unit": x.unit, "passed": x.passed, "details": x.details} for x in rows(RunMetric, RunMetric.received_at)],
        "incoming_links": [{"id": x.id, "from_trace_id": x.trace_id, "from_span_id": x.from_span_id,
                            "link_type": x.link_type} for x in db.scalars(select(TraceLink).where(TraceLink.to_trace_id == trace_id))],
    }


@router.get("/agents/{agent_id}/overview")
def agent_overview(agent_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Rates always come with their denominators; metrics that the data cannot support are null."""
    from sqlalchemy import func, or_

    from app.db.models import AgentConfigVersion, RunMetric, ToolCall, Trace
    from app.evaluation.stats import percentile

    r = db.get(AgentRegistration, agent_id)
    if r is None:
        raise not_found("agent registration")
    base = select(Trace).where(Trace.agent_id == agent_id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    done = list(db.scalars(base.where(Trace.status.in_(["COMPLETED", "FAILED", "TIMED_OUT"]))
                           .order_by(Trace.started_at.desc()).limit(500)))
    lat = [t.duration_ms for t in done if t.duration_ms is not None]
    n_done = len(done)
    tool = db.execute(select(func.count(), func.count().filter(ToolCall.status == "error"),
                             func.count().filter(ToolCall.effect.in_(["write", "irreversible"])))
                      .join(Trace, Trace.id == ToolCall.trace_id).where(Trace.agent_id == agent_id)).one()
    evals = db.execute(select(func.count(), func.count().filter(RunMetric.passed.is_(True)),
                              func.count().filter(RunMetric.passed.is_(False)))
                       .join(Trace, Trace.id == RunMetric.trace_id)
                       .where(Trace.agent_id == agent_id, RunMetric.kind == "evaluation")).one()
    # M1 PR 4: an agent-reported verdict is scorable only on a trace with complete telemetry (AD-16); on an
    # incomplete trace it is "reported, not scorable"; legacy/open traces are unknown.
    complete, incomplete = Trace.telemetry_status == "complete", Trace.telemetry_status == "incomplete"
    ev_split = db.execute(select(
        func.count().filter(complete, RunMetric.passed.is_(True)), func.count().filter(complete, RunMetric.passed.is_(False)),
        func.count().filter(incomplete), func.count().filter(incomplete, RunMetric.passed.is_(True)),
        func.count().filter(or_(Trace.telemetry_status.is_(None),
                                Trace.telemetry_status.not_in(["complete", "incomplete"]))))
        .select_from(RunMetric).join(Trace, Trace.id == RunMetric.trace_id)
        .where(Trace.agent_id == agent_id, RunMetric.kind == "evaluation")).one()
    from app.tracing.queries import tool_execution_totals

    executions = tool_execution_totals(db, list(db.scalars(select(Trace.id).where(Trace.agent_id == agent_id))))
    recent = list(db.scalars(base.order_by(Trace.started_at.desc()).limit(10)))
    from app.tracing.queries import tool_execution_stats, trace_summary

    rtools = tool_execution_stats(db, [t.id for t in recent])
    from app.v3.registry import config_version_labels

    labels = config_version_labels(db, recent)
    versions = list(db.scalars(select(AgentConfigVersion).where(AgentConfigVersion.agent_id == agent_id)
                               .order_by(AgentConfigVersion.version.desc()).limit(10)))
    return {
        "registration": reg.registration_json(r),
        "runs": {"total": total, "finished_sample": n_done,
                 "success": {"count": sum(1 for t in done if t.status == "COMPLETED"), "of": n_done},
                 "failed": {"count": sum(1 for t in done if t.status != "COMPLETED"), "of": n_done},
                 "with_span_errors": {"count": sum(1 for t in done if t.error_span_count), "of": n_done},
                 # M1 PR 4 (additive). "success" above keeps its meaning (status COMPLETED). Completion is not task
                 # correctness; complete telemetry means no *known* gaps, not proof the agent disclosed everything.
                 "completed": {"count": sum(1 for t in done if t.status == "COMPLETED"), "of": n_done},
                 "completed_with_complete_telemetry": {"count": sum(1 for t in done if t.status == "COMPLETED"
                                                                    and t.telemetry_status == "complete"), "of": n_done},
                 "telemetry": {"complete": sum(1 for t in done if t.telemetry_status == "complete"),
                               "incomplete": sum(1 for t in done if t.telemetry_status == "incomplete"),
                               "unknown": sum(1 for t in done if t.telemetry_status not in ("complete", "incomplete")),
                               "of": n_done}},
        "latency_ms": {"p50": percentile(lat, 50), "p95": percentile(lat, 95), "n": len(lat)},
        # "total"/"errors"/"writes" count recorded tool-call rows (unchanged; nested calls are rows too);
        # "executions" counts top-level tool executions (M1 PR 4).
        "tool_calls": {"total": tool[0], "errors": tool[1], "writes": tool[2], "executions": executions["total"],
                       "failed_executions": executions["failed"], "nested_tool_spans": executions["nested_tool_spans"]},
        # recorded/passed/failed unchanged (every agent-reported verdict). The split below is what can be scored.
        "evaluations": {"recorded": evals[0], "passed": evals[1], "failed": evals[2],
                        "scorable": {"passed": ev_split[0], "failed": ev_split[1]},
                        "not_scorable": {"count": ev_split[2], "reported_passed": ev_split[3],
                                         "reason": "reported on a trace with incomplete telemetry"},
                        "telemetry_unknown": ev_split[4]},
        "recent": [{**trace_summary(t, None, rtools.get(t.id)), "config_version": labels.get(t.id)} for t in recent],
        "config_versions": [{"version": v.version, "version_id": v.id, "source": v.source, "created_at": v.created_at}
                            for v in versions],
        "note": "Rates are over the most recent ≤500 finished runs; 'of' is the denominator.",
    }


# ---- P1: onboarding -------------------------------------------------------------------------------------------

@router.get("/onboarding/status")
def onboarding_status(request: Request, agent_id: str = Query(pattern=ID, max_length=64),
                      source: str = Query(pattern=ID, max_length=64),
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Where one agent and source are on the path to a first evaluation, diagnosis and improvement (read scope; never
    any key material). Runner and SDK keys cannot read it (they are not on the evaluate or read-own path lists)."""
    from app.v3 import onboarding

    auth = getattr(request.state, "auth", None) or {}
    if auth.get("key_type") == "runner" or auth.get("evaluate_only") or auth.get("read_own_only"):
        raise HTTPException(403, detail={"code": "forbidden", "message": "onboarding status needs the read scope"})
    bound = auth.get("allowed_sources")
    # defense in depth: keys with plain `read` (service, legacy) are never source-bound today; SDK and runner keys
    # (the source-bound ones) are refused above. If a bound key ever gains `read`, it reads only its own sources.
    if bound and source not in bound:
        raise HTTPException(403, detail={"code": "forbidden", "message": "this API key is bound to other sources"})
    agents = auth.get("allowed_agents")
    if agents is not None and agent_id not in agents:
        raise HTTPException(403, detail={"code": "forbidden", "message": "this API key may not read this agent"})
    from app.auth.scope import require_source

    require_source(auth, source, "source")  # P4-C: a scoped member, only their own sources
    return onboarding.status(db, agent_id, source)
