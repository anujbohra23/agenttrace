from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_agents import request_error
from app.autopilot.partitions import partition_json
from app.autopilot.policy import PRESETS
from app.autopilot.runtime import DEFAULT_BUDGET
from app.autopilot.search_space import describe
from app.autopilot.service import GOALS, create_job, resume_job
from app.db.models import (
    AutopilotCandidate,
    AutopilotCaseResult,
    AutopilotEvent,
    AutopilotHypothesis,
    AutopilotJob,
    DatasetPartition,
    Trace,
)
from app.execution.service import ExecutionRequestError
from app.v3.auth import attributed_actor

router = APIRouter(prefix="/autopilot", tags=["autopilot"])
TERMINAL = ("AWAITING_REVIEW", "COMPLETED", "FAILED")


def promotability_json(db: Session, j: AutopilotJob) -> dict[str, Any]:
    """M1 PR 4: the same read-only check approve_job enforces (the UI shows Approve only when promotable)."""
    from app.autopilot.review import job_promotability

    return job_promotability(db, j).json()


def job_json(j: AutopilotJob, t: Trace | None = None, full: bool = False,
             promotability: dict[str, Any] | None = None) -> dict[str, Any]:
    d = {"job_id": j.id, "agent_id": j.agent_id, "status": j.status, "stage": j.stage, "goal": j.goal,
         "source_trace_id": j.source_trace_id, "source_execution_id": j.source_execution_id,
         "target_case_key": j.target_case_key, "decision": j.decision, "allowed_dimensions": j.allowed_dimensions,
         "budget": j.budget, "budget_used": j.budget_used, "policy": j.policy, "use_llm": j.use_llm,
         "baseline_version_id": j.baseline_version_id, "optimizer_trace_id": j.optimizer_trace_id,
         "family": (j.diagnosis or {}).get("family"), "review": j.review, "error_message": j.error_message,
         "created_at": j.created_at, "started_at": j.started_at, "finished_at": j.finished_at,
         "question": t.input_preview if t else None, "promotability": promotability}
    if full:
        d.update({"baseline_config": j.baseline_config, "diagnosis": j.diagnosis, "pareto": j.pareto,
                  "partition_id": j.partition_id})
    return d


class JobCreate(BaseModel):
    trace_id: str = Field(max_length=32)
    goal: str = "fix_failure"
    allowed_dimensions: list[str] | None = None
    budget: dict[str, Any] | None = None
    policy: str | dict[str, Any] | None = "balanced"
    use_llm: bool = True
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.get("/options")
def options() -> dict[str, Any]:
    """Everything the UI needs to configure a job: goals, search space, budget defaults, policies."""
    return {"goals": GOALS, "search_space": describe(), "default_budget": DEFAULT_BUDGET, "policies": PRESETS}


@router.post("/jobs", status_code=202)
def start_job(body: JobCreate, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        job, created = create_job(db, body.trace_id, goal=body.goal, allowed_dimensions=body.allowed_dimensions,
                                  budget=body.budget, policy=body.policy, use_llm=body.use_llm,
                                  idempotency_key=body.idempotency_key)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {**job_json(job), "created": created}


@router.get("/jobs")
def list_jobs(status: str | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
              db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    # V3 generic-optimizer jobs share these tables but are listed by /api/v3/optimizations
    q = (select(AutopilotJob, Trace).join(Trace, Trace.id == AutopilotJob.source_trace_id)
         .where(AutopilotJob.goal != "v3_reliability"))
    if status:
        q = q.where(AutopilotJob.status == status)
    rows = db.execute(q.order_by(AutopilotJob.created_at.desc()).limit(limit).offset(offset)).all()
    return {"items": [job_json(j, t, promotability=promotability_json(db, j)) for j, t in rows], "limit": limit,
            "offset": offset}


def _get(db: Session, job_id: str) -> AutopilotJob:
    j = db.get(AutopilotJob, job_id)
    if j is None:
        raise not_found("Autopilot job")
    return j


@router.get("/jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    j = _get(db, job_id)
    return job_json(j, db.get(Trace, j.source_trace_id), full=True, promotability=promotability_json(db, j))


@router.get("/jobs/{job_id}/events")
def events(job_id: str, after: int = Query(0, ge=0), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _get(db, job_id)
    rows = list(db.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == job_id, AutopilotEvent.id > after)
                           .order_by(AutopilotEvent.id).limit(500)))
    return {"items": [{"id": e.id, "stage": e.stage, "kind": e.kind, "message": e.message, "data": e.data,
                       "created_at": e.created_at} for e in rows]}


@router.get("/jobs/{job_id}/hypotheses")
def hypotheses(job_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _get(db, job_id)
    rows = list(db.scalars(select(AutopilotHypothesis).where(AutopilotHypothesis.job_id == job_id)
                           .order_by(AutopilotHypothesis.confidence.desc())))
    return {"items": [{"hypothesis_id": h.id, "dimension": h.dimension, "observed_failure": h.observed_failure,
                       "evidence": [e for e in h.evidence if e.get("type") != "change"],
                       "change": next((e["change"] for e in h.evidence if e.get("type") == "change"), None),
                       "proposed_change": h.proposed_change, "predicted_improvement": h.predicted_improvement,
                       "tradeoff": h.tradeoff, "verification": h.verification, "confidence": h.confidence,
                       "method": h.method, "status": h.status, "rejection_reason": h.rejection_reason} for h in rows]}


@router.get("/jobs/{job_id}/candidates")
def candidates(job_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    j = _get(db, job_id)
    done = j.status in TERMINAL
    rows = list(db.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id)
                           .order_by(AutopilotCandidate.created_at)))
    results = list(db.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id)))
    out = []
    for c in rows:
        mine = [r for r in results if r.candidate_id == c.id]
        cases = []
        for r in sorted(mine, key=lambda r: (r.partition, r.rung, r.case_key)):
            if r.partition == "holdout" and not done:
                continue  # held-out case details stay hidden until the job has finished
            cases.append({"case_key": r.case_key, "partition": r.partition, "rung": r.rung, "mode": r.replay_mode,
                          "trace_id": r.trace_id, "status": r.execution_status, "passed": r.passed,
                          "correctness": r.correctness, "failure_category": r.failure_category,
                          "latency_ms": r.latency_ms, "replay_id": (r.metrics or {}).get("replay_id")})
        out.append({"candidate_id": c.id, "name": c.name, "role": c.role, "status": c.status, "diff": c.diff,
                    "config": c.config, "config_hash": c.config_hash, "hypothesis_id": c.hypothesis_id,
                    "target_outcome": c.target_outcome, "scores": c.scores, "elimination": c.elimination,
                    "validation_errors": c.validation_errors, "cases": cases,
                    "holdout_evaluations": sum(1 for r in mine if r.partition == "holdout")})
    return {"items": out, "holdout_details_visible": done}


def derived_caveats(rec: dict[str, Any], pareto: dict[str, Any] | None) -> list[str]:
    """Caveats implied by the stored evidence (shown even for jobs recorded before they were generated)."""
    ev = rec.get("evidence") or {}
    out = []
    if (pareto or {}).get("latency_basis") == "synthesis_stage":
        out.append("Candidate synthesis often runs right after the baseline on the same evidence, so the provider "
                   "can reuse a cached prompt prefix: lower candidate latency is not evidence of a real speed-up.")
    b_opt = ((ev.get("optimization") or {}).get("baseline") or {}).get("success_rate")
    b_hold = ((ev.get("holdout") or {}).get("baseline") or {}).get("success_rate")
    if b_opt == 1.0 or b_hold == 1.0:
        out.append("The baseline already passed every regression/held-out case it was compared on, so those checks "
                   "can only show non-inferiority (no regressions), not a general improvement.")
    return out


@router.get("/jobs/{job_id}/recommendation")
def recommendation(job_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    j = _get(db, job_id)
    if j.status not in TERMINAL:
        return {"status": j.status, "recommendation": None, "note": "the job has not finished"}
    rec = dict(j.recommendation or {})
    stored = list(rec.get("caveats") or [])
    extra = [c for c in derived_caveats(rec, j.pareto) if c not in stored]
    rec["caveats"] = stored + [f"{c} (derived from stored evidence)" for c in extra]
    return {"status": j.status, "decision": j.decision, "recommendation": rec, "pareto": j.pareto, "review": j.review}


@router.post("/jobs/{job_id}/resume", status_code=202)
def resume(job_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        return job_json(resume_job(db, job_id))
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc


class RejectRequest(BaseModel):
    actor: str = Field(default="local-user", max_length=64)
    reason: str | None = Field(default=None, max_length=2000)


@router.post("/jobs/{job_id}/reject")
def reject(job_id: str, body: RejectRequest, request: Request,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.autopilot.review import reject_job

    actor, reason = attributed_actor(request, body.actor, body.reason)
    try:
        return job_json(reject_job(db, job_id, actor=actor, reason=reason))
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc


@router.get("/partitions")
def partitions(db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return {"items": [partition_json(p) for p in db.scalars(select(DatasetPartition))]}
