"""V3 replay lab and generic optimization API (agents with trusted adapters only)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.db.models import AutopilotCandidate, AutopilotCaseResult, AutopilotEvent, AutopilotJob
from app.v3 import optimize, replay
from app.v3.adapters_install import install_all

router = APIRouter(prefix="/v3", tags=["v3-reliability"])


class ReplayIn(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)
    from_stage: str | None = Field(default=None, max_length=64)


@router.get("/agents/{agent_id}/replay-spec")
def replay_spec(agent_id: str) -> dict[str, Any]:
    install_all()
    spec = replay.get_spec(agent_id)
    ospec = optimize.get_spec(agent_id)
    if spec is None:
        return {"available": False, "agent_id": agent_id,
                "reason": "REPLAY_UNAVAILABLE: no trusted replay adapter is installed for this agent"}
    return {"available": True, "agent_id": agent_id, "stages": list(spec.stages), "knob_stage": spec.knob_stage,
            "knobs": {k: list(v) for k, v in (ospec.knobs if ospec else {}).items()},
            "partitions": {"optimization": list(ospec.optimization), "holdout": list(ospec.holdout)} if ospec else None}


@router.post("/traces/{trace_id}/replay")
def replay_trace(trace_id: str, body: ReplayIn, request: Request) -> dict[str, Any]:
    actor = (getattr(request.state, "auth", None) or {}).get("actor", "local-user")
    try:
        return replay.replay(request.app.state.session_factory, trace_id, overrides=body.overrides,
                             from_stage=body.from_stage, actor=actor)
    except LookupError as exc:
        raise not_found("trace") from exc
    except replay.ReplayUnavailable as exc:
        raise HTTPException(409, detail={"code": "REPLAY_UNAVAILABLE", "message": exc.reason}) from exc
    except replay.ReplayRequestError as exc:
        raise HTTPException(422, detail={"code": "invalid_replay", "message": str(exc)[:1000]}) from exc


class OptimizeIn(BaseModel):
    source_trace_id: str = Field(max_length=32)
    budget: dict[str, int] = Field(default_factory=dict)


def _actor(request: Request) -> tuple[str, str]:
    auth = getattr(request.state, "auth", None) or {}
    return auth.get("actor", "local-user"), auth.get("mode", "local")


@router.post("/agents/{agent_id}/optimize", status_code=202)
def optimize_agent(agent_id: str, body: OptimizeIn, request: Request, db: Session = Depends(get_db, scope="function"),
                   idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
                   ) -> dict[str, Any]:
    """Queue an optimization job on the durable batch lane. Returns immediately; follow progress with
    GET /v3/optimizations/{id}/events. Nothing is promoted automatically."""
    actor, _ = _actor(request)
    try:
        job, created = optimize.submit_job(db, agent_id, source_trace_id=body.source_trace_id, owner=actor,
                                           idempotency_key=idempotency_key, budget=body.budget)
    except optimize.OptimizeUnavailable as exc:
        raise HTTPException(409, detail={"code": "OPTIMIZE_UNAVAILABLE", "message": str(exc)}) from exc
    except optimize.ActiveJobExists as exc:
        raise HTTPException(409, detail={"code": "job_already_active", "message": str(exc),
                                         "details": {"job_id": exc.job_id}}) from exc
    except LookupError as exc:
        raise not_found("source trace") from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "idempotency_conflict", "message": str(exc)}) from exc
    return {"job_id": job.id, "status": job.status, "created": created}


@router.post("/optimizations/{job_id}/cancel")
def cancel_optimization(job_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    actor, mode = _actor(request)
    scope = str((getattr(request.state, "auth", None) or {}).get("scopes") or "").split()
    try:
        j = optimize.request_cancel(db, job_id, actor=actor, may_override_owner=mode == "local" or "approve" in scope)
    except LookupError as exc:
        raise not_found("optimization job") from exc
    except PermissionError as exc:
        raise HTTPException(403, detail={"code": "not_job_owner", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(409, detail={"code": "not_cancellable", "message": str(exc)}) from exc
    return {"job_id": j.id, "status": j.status, "cancel_requested_at": j.cancel_requested_at.isoformat()
            if j.cancel_requested_at else None}


@router.get("/optimizations/{job_id}/events")
def optimization_events(job_id: str, after: int = 0, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Incremental, persisted progress (poll with ``after`` = last seen id)."""
    j = db.get(AutopilotJob, job_id)
    if j is None:
        raise not_found("optimization job")
    rows = db.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == job_id, AutopilotEvent.id > after)
                      .order_by(AutopilotEvent.id).limit(500))
    return {"job_id": job_id, "status": j.status, "stage": j.stage, "progress": j.progress or {},
            "decision": j.decision, "events": [{"id": e.id, "stage": e.stage, "kind": e.kind, "message": e.message,
                                                "at": e.created_at.isoformat()} for e in rows]}


@router.get("/agents/{agent_id}/release-decisions")
def release_decisions(agent_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.db.models import ReleaseGateDecision
    from app.optimization import registry as adapters
    from app.optimization.release import decision_json

    rows = db.scalars(select(ReleaseGateDecision).where(ReleaseGateDecision.agent_id == agent_id)
                      .order_by(ReleaseGateDecision.created_at.desc()).limit(50))
    return {"adapter": adapters.describe(agent_id), "items": [decision_json(d) for d in rows]}


def _job(j: AutopilotJob, db: Session | None = None) -> dict[str, Any]:
    from app.api.routes_autopilot import promotability_json

    return {"promotability": promotability_json(db, j) if db is not None else None,"job_id": j.id, "agent_id": j.agent_id, "status": j.status, "decision": j.decision, "stage": j.stage,
            "owner": j.owner, "progress": j.progress or {}, "cancel_requested_at": j.cancel_requested_at.isoformat()
            if j.cancel_requested_at else None, "started_at": j.started_at.isoformat() if j.started_at else None,
            "source_trace_id": j.source_trace_id, "knobs": j.allowed_dimensions, "baseline_config": j.baseline_config,
            "baseline_version_id": j.baseline_version_id, "recommendation": j.recommendation, "review": j.review,
            "budget": j.budget, "budget_used": j.budget_used, "error_message": j.error_message,
            "created_at": j.created_at.isoformat(), "finished_at": j.finished_at.isoformat() if j.finished_at else None}


@router.get("/optimizations")
def list_optimizations(agent_id: str | None = None, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(AutopilotJob).where(AutopilotJob.goal == "v3_reliability").order_by(AutopilotJob.created_at.desc()).limit(50)
    if agent_id:
        q = q.where(AutopilotJob.agent_id == agent_id)
    return {"items": [_job(j, db) for j in db.scalars(q)]}


@router.get("/optimizations/{job_id}")
def get_optimization(job_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    j = db.get(AutopilotJob, job_id)
    if j is None or j.goal != "v3_reliability":
        raise not_found("optimization job")
    cands = db.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id).order_by(AutopilotCandidate.created_at))
    results = db.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id).order_by(AutopilotCaseResult.created_at))
    events = db.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == job_id).order_by(AutopilotEvent.id))
    return {**_job(j, db),
            "candidates": [{"id": c.id, "name": c.name, "role": c.role, "status": c.status, "diff": c.diff, "scores": c.scores,
                            "validation_errors": c.validation_errors} for c in cands],
            "case_results": [{"candidate_id": r.candidate_id, "case_key": r.case_key, "partition": r.partition, "rung": r.rung,
                              "passed": r.passed, "trace_id": r.trace_id, "metrics": r.metrics} for r in results],
            "events": [{"stage": e.stage, "kind": e.kind, "message": e.message, "at": e.created_at.isoformat()} for e in events]}
