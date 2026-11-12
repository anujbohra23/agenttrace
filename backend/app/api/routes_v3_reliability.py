"""V3 replay lab and generic optimization API (agents with trusted adapters only)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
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
    max_candidates: int = Field(default=40, ge=1, le=60)


@router.post("/agents/{agent_id}/optimize")
def optimize_agent(agent_id: str, body: OptimizeIn, request: Request) -> dict[str, Any]:
    """Deterministic, simulator-only agents finish in seconds, so the job runs in-request. Nothing is promoted."""
    actor = (getattr(request.state, "auth", None) or {}).get("actor", "local-user")
    try:
        job_id = optimize.run_job(request.app.state.session_factory, agent_id, source_trace_id=body.source_trace_id,
                                  actor=actor, max_candidates=body.max_candidates)
    except optimize.OptimizeUnavailable as exc:
        raise HTTPException(409, detail={"code": "OPTIMIZE_UNAVAILABLE", "message": str(exc)}) from exc
    except LookupError as exc:
        raise not_found("source trace") from exc
    return {"job_id": job_id}


def _job(j: AutopilotJob) -> dict[str, Any]:
    return {"job_id": j.id, "agent_id": j.agent_id, "status": j.status, "decision": j.decision, "stage": j.stage,
            "source_trace_id": j.source_trace_id, "knobs": j.allowed_dimensions, "baseline_config": j.baseline_config,
            "baseline_version_id": j.baseline_version_id, "recommendation": j.recommendation, "review": j.review,
            "budget": j.budget, "budget_used": j.budget_used, "error_message": j.error_message,
            "created_at": j.created_at.isoformat(), "finished_at": j.finished_at.isoformat() if j.finished_at else None}


@router.get("/optimizations")
def list_optimizations(agent_id: str | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    q = select(AutopilotJob).where(AutopilotJob.goal == "v3_reliability").order_by(AutopilotJob.created_at.desc()).limit(50)
    if agent_id:
        q = q.where(AutopilotJob.agent_id == agent_id)
    return {"items": [_job(j) for j in db.scalars(q)]}


@router.get("/optimizations/{job_id}")
def get_optimization(job_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    j = db.get(AutopilotJob, job_id)
    if j is None or j.goal != "v3_reliability":
        raise not_found("optimization job")
    cands = db.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id).order_by(AutopilotCandidate.created_at))
    results = db.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id).order_by(AutopilotCaseResult.created_at))
    events = db.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == job_id).order_by(AutopilotEvent.id))
    return {**_job(j),
            "candidates": [{"id": c.id, "name": c.name, "role": c.role, "status": c.status, "diff": c.diff, "scores": c.scores,
                            "validation_errors": c.validation_errors} for c in cands],
            "case_results": [{"candidate_id": r.candidate_id, "case_key": r.case_key, "partition": r.partition, "rung": r.rung,
                              "passed": r.passed, "trace_id": r.trace_id, "metrics": r.metrics} for r in results],
            "events": [{"stage": e.stage, "kind": e.kind, "message": e.message, "at": e.created_at.isoformat()} for e in events]}
