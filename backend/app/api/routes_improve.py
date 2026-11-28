"""I1 API: diagnoses of scored evaluations, and dataset roles (holdout).

* ``POST /api/v3/agent-diagnoses`` (operate) queues a diagnosis (202, idempotent with ``idempotency_key``);
* ``GET /api/v3/agent-diagnoses[?evaluation_id=]``, ``GET /api/v3/agent-diagnoses/{id}`` (read);
* ``POST /api/v3/datasets/{id}/role`` (operate) marks a dataset as ``holdout`` (permanent);
  ``GET /api/v3/datasets/{id}/role`` (read).

Runner and SDK keys can't call these: they never hold ``operate``, and diagnosis reads aren't in their allow-lists.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import audit
from app.db.models import AgentDataset, AgentDatasetRole, AgentDiagnosis, AgentEvaluation
from app.improve import diagnosis as dg
from app.v3 import evaluations as evs

router = APIRouter(prefix="/v3", tags=["improve"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def _fail(exc: dg.DiagnosisError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


class DiagnosisIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    scoring_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    config_name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    case_ids: list[str] | None = Field(default=None, max_length=50)
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/agent-diagnoses", status_code=202)
def request_diagnosis(body: DiagnosisIn, request: Request,
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        d, created = dg.create(db, _auth(request), evaluation_id=body.evaluation_id, scoring_id=body.scoring_id,
                               config_name=body.config_name, case_ids=body.case_ids,
                               idempotency_key=body.idempotency_key, actor=_actor(request))
    except dg.DiagnosisError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="diagnosis.requested", target_type="diagnosis", target_id=d.id,
                     details={"evaluation_id": d.evaluation_id, "config": d.config_name, "model": d.model})
    return {**dg.to_json(d, detail=False), "created": created}


def _visible(db: Session, request: Request, d: AgentDiagnosis | None) -> AgentDiagnosis:
    if d is None or not evs.readable(db, _auth(request), db.get(AgentEvaluation, d.evaluation_id)):
        raise HTTPException(404, detail={"code": "not_found", "message": "diagnosis not found"})
    return d


@router.get("/agent-diagnoses")
def list_diagnoses(request: Request, evaluation_id: str | None = Query(default=None, pattern=r"^[0-9a-f]{32}$"),
                   limit: int = Query(default=50, ge=1, le=200),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(AgentDiagnosis).order_by(AgentDiagnosis.created_at.desc()).limit(limit)
    if evaluation_id:
        q = q.where(AgentDiagnosis.evaluation_id == evaluation_id)
    auth = _auth(request)
    items = [dg.to_json(d, detail=False) for d in db.scalars(q)
             if evs.readable(db, auth, db.get(AgentEvaluation, d.evaluation_id))]
    return {"items": items}


@router.get("/agent-diagnoses/{diagnosis_id}")
def get_diagnosis(diagnosis_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return dg.to_json(_visible(db, request, db.get(AgentDiagnosis, diagnosis_id)))


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["holdout"]


@router.post("/datasets/{dataset_id}/role", status_code=201)
def assign_role(dataset_id: str, body: RoleIn, request: Request,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if db.get(AgentDataset, dataset_id) is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "dataset not found"})
    existing = db.get(AgentDatasetRole, dataset_id)
    if existing is not None:
        if existing.role != body.role:
            raise HTTPException(409, detail={"code": "role_assigned", "message": f"the dataset is already {existing.role}"})
        return {"dataset_id": dataset_id, "role": existing.role, "created": False}
    db.add(AgentDatasetRole(dataset_id=dataset_id, role=body.role, created_by=_actor(request)[:64]))
    audit.record(db, actor=_actor(request), action="dataset.role_assigned", target_type="dataset", target_id=dataset_id,
                 details={"role": body.role})
    return {"dataset_id": dataset_id, "role": body.role, "created": True}


@router.get("/datasets/{dataset_id}/role")
def get_role(dataset_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if db.get(AgentDataset, dataset_id) is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "dataset not found"})
    r = db.get(AgentDatasetRole, dataset_id)
    return {"dataset_id": dataset_id, "role": r.role if r else None}
