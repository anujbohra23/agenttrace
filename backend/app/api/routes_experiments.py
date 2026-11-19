from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_agents import request_error
from app.api.routes_evals import run_json
from app.db.models import EvalRun, Experiment
from app.execution.service import ExecutionRequestError
from app.experiments.service import create_experiment, repair_experiment_cases, resume_experiment

router = APIRouter(tags=["experiments"])


def exp_json(e: Experiment, full: bool = False) -> dict[str, Any]:
    cmp = e.comparison or {}
    d = {"experiment_id": e.id, "name": e.name, "description": e.description, "dataset_id": e.dataset_id,
         "mode": e.mode, "baseline_label": e.baseline_label, "candidate_label": e.candidate_label,
         "baseline_config": e.baseline_config, "candidate_config": e.candidate_config, "status": e.status,
         "baseline_run_id": e.baseline_run_id, "candidate_run_id": e.candidate_run_id,
         "error_message": e.error_message, "created_at": e.created_at, "started_at": e.started_at,
         "finished_at": e.finished_at, "case_keys": e.case_keys,
         "summary": {k: cmp.get(k) for k in ("verdict", "counts", "primary_metric", "primary_delta_mean",
                                             "primary_delta_ci95", "paired_cases")} if cmp else None}
    if full:
        d["comparison"] = cmp or None
    return d


class ExperimentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    dataset_id: str
    mode: str = Field(pattern="^(agent|retrieval)$")
    baseline_config: dict[str, Any]
    candidate_config: dict[str, Any]
    baseline_label: str = Field(default="baseline", max_length=64)
    candidate_label: str = Field(default="candidate", max_length=64)
    case_keys: list[str] | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/experiments", status_code=202)
def start_experiment(body: ExperimentCreate, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        exp, created = create_experiment(db, **body.model_dump())
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {**exp_json(exp), "created": created}


@router.get("/experiments")
def list_experiments(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                     db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rows = list(db.scalars(select(Experiment).order_by(Experiment.created_at.desc()).limit(limit).offset(offset)))
    return {"items": [exp_json(e) for e in rows], "limit": limit, "offset": offset}


@router.get("/experiments/{experiment_id}")
def experiment_detail(experiment_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    e = db.get(Experiment, experiment_id)
    if e is None:
        raise not_found("experiment")
    runs = {}
    for arm, rid in (("baseline", e.baseline_run_id), ("candidate", e.candidate_run_id)):
        r = db.get(EvalRun, rid) if rid else None
        runs[arm] = run_json(r, with_aggregate=False) if r else None
    return {**exp_json(e, full=True), "runs": runs}


@router.post("/experiments/{experiment_id}/resume", status_code=202)
def resume(experiment_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        return exp_json(resume_experiment(db, experiment_id))
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc


class RepairRequest(BaseModel):
    arm: str = Field(pattern="^(baseline|candidate)$")
    case_keys: list[str] = Field(min_length=1, max_length=50)
    reason: str = Field(pattern="^(infrastructure_failure|resource_contention)$")


@router.post("/experiments/{experiment_id}/repair", status_code=202)
def repair(experiment_id: str, body: RepairRequest, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Re-run specific cases of one arm, recording the previous measurement and the reason."""
    try:
        entries = repair_experiment_cases(db, experiment_id, body.arm, body.case_keys, body.reason)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {"experiment_id": experiment_id, "repaired": entries}
