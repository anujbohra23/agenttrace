from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_agents import request_error
from app.db.models import EvalCase, EvalDataset, EvalResult, EvalRun
from app.evaluation.runner import create_eval_run, resume_eval_run
from app.execution.service import ExecutionRequestError

router = APIRouter(tags=["evaluation"])


def dataset_json(d: EvalDataset) -> dict[str, Any]:
    return {"dataset_id": d.id, "name": d.name, "version": d.version, "description": d.description,
            "case_count": d.case_count, "content_hash": d.content_hash, "corpus_hash": d.corpus_hash,
            "created_at": d.created_at}


def run_json(r: EvalRun, with_aggregate: bool = True) -> dict[str, Any]:
    return {"run_id": r.id, "dataset_id": r.dataset_id, "name": r.name, "mode": r.mode, "config": r.config,
            "config_hash": r.config_hash, "status": r.status, "experiment_id": r.experiment_id, "arm": r.arm,
            "progress_done": r.progress_done, "progress_total": r.progress_total, "error_message": r.error_message,
            "created_at": r.created_at, "started_at": r.started_at, "finished_at": r.finished_at,
            "case_keys": r.case_keys, "repairs": r.repairs or [],
            **({"aggregate": r.aggregate} if with_aggregate else {})}


@router.get("/datasets")
def list_datasets(db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rows = list(db.scalars(select(EvalDataset).order_by(EvalDataset.name, EvalDataset.version)))
    return {"items": [dataset_json(d) for d in rows], "total": len(rows)}


@router.get("/datasets/{dataset_id}")
def dataset_detail(dataset_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    d = db.get(EvalDataset, dataset_id)
    if d is None:
        raise not_found("dataset")
    cases = list(db.scalars(select(EvalCase).where(EvalCase.dataset_id == dataset_id).order_by(EvalCase.case_key)))
    return {**dataset_json(d), "cases": [
        {"case_id": c.id, "case_key": c.case_key, "question": c.question, "answerable": c.answerable,
         "expected_answer": c.expected_answer, "acceptance": c.acceptance, "relevant_passages": c.relevant_passages,
         "difficulty": c.difficulty, "tags": c.tags, "expected_failure": c.expected_failure} for c in cases]}


class EvalRunCreate(BaseModel):
    dataset_id: str
    mode: str = Field(pattern="^(agent|retrieval)$")
    config: dict[str, Any] = Field(default_factory=dict)
    name: str | None = Field(default=None, max_length=200)
    case_keys: list[str] | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/eval-runs", status_code=202)
def start_eval_run(body: EvalRunCreate, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        run, created = create_eval_run(db, dataset_id=body.dataset_id, mode=body.mode, config=body.config,
                                       name=body.name, case_keys=body.case_keys,
                                       idempotency_key=body.idempotency_key)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {**run_json(run), "created": created}


@router.get("/eval-runs")
def list_eval_runs(dataset_id: str | None = None, include_experiments: bool = True,
                   limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(EvalRun)
    if dataset_id:
        q = q.where(EvalRun.dataset_id == dataset_id)
    if not include_experiments:
        q = q.where(EvalRun.experiment_id.is_(None))
    rows = list(db.scalars(q.order_by(EvalRun.created_at.desc()).limit(limit).offset(offset)))
    return {"items": [run_json(r) for r in rows], "limit": limit, "offset": offset}


@router.get("/eval-runs/{run_id}")
def eval_run_detail(run_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    r = db.get(EvalRun, run_id)
    if r is None:
        raise not_found("evaluation run")
    return run_json(r)


@router.get("/eval-runs/{run_id}/results")
def eval_run_results(run_id: str, passed: bool | None = None, limit: int = Query(100, ge=1, le=200),
                     offset: int = Query(0, ge=0), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if db.get(EvalRun, run_id) is None:
        raise not_found("evaluation run")
    q = select(EvalResult).where(EvalResult.run_id == run_id)
    if passed is not None:
        q = q.where(EvalResult.passed.is_(passed))
    rows = list(db.scalars(q.order_by(EvalResult.case_key).limit(limit).offset(offset)))
    return {"items": [{"result_id": r.id, "case_key": r.case_key, "execution_id": r.execution_id,
                       "trace_id": r.trace_id, "execution_status": r.execution_status, "passed": r.passed,
                       "correctness": r.correctness, "failure_category": r.failure_category, "metrics": r.metrics,
                       "details": r.details, "latency_ms": r.latency_ms} for r in rows],
            "limit": limit, "offset": offset}


@router.post("/eval-runs/{run_id}/resume", status_code=202)
def resume(run_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        return run_json(resume_eval_run(db, run_id))
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
