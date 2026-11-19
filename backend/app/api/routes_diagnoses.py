from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_agents import request_error
from app.db.models import Diagnosis, Trace
from app.diagnosis.service import create_diagnosis
from app.execution.service import ExecutionRequestError

router = APIRouter(tags=["diagnosis"])


def diag_json(d: Diagnosis, t: Trace | None = None) -> dict[str, Any]:
    return {"diagnosis_id": d.id, "target_trace_id": d.target_trace_id, "status": d.status, "use_llm": d.use_llm,
            "model_name": d.model_name, "investigator_trace_id": d.investigator_trace_id, "report": d.report,
            "error_message": d.error_message, "created_at": d.created_at, "started_at": d.started_at,
            "finished_at": d.finished_at,
            "target": None if t is None else {"input_preview": t.input_preview, "status": t.status,
                                              "error_category": t.error_category,
                                              "synthetic_fault": t.synthetic_fault}}


class DiagnosisCreate(BaseModel):
    trace_id: str
    use_llm: bool = True
    model: str | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/diagnoses", status_code=202)
def request_diagnosis(body: DiagnosisCreate, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        d, created = create_diagnosis(db, body.trace_id, use_llm=body.use_llm, model=body.model,
                                      idempotency_key=body.idempotency_key)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {**diag_json(d), "created": created}


@router.get("/diagnoses")
def list_diagnoses(trace_id: str | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(Diagnosis, Trace).join(Trace, Trace.id == Diagnosis.target_trace_id)
    if trace_id:
        q = q.where(Diagnosis.target_trace_id == trace_id)
    rows = db.execute(q.order_by(Diagnosis.created_at.desc()).limit(limit).offset(offset)).all()
    items = []
    for d, t in rows:
        j = diag_json(d, t)
        rep = j.pop("report") or {}
        j["summary"] = rep.get("summary")
        j["method"] = rep.get("method")
        pf = rep.get("primary_finding") or {}
        j["primary"] = {k: pf.get(k) for k in ("category", "title", "confidence", "method")} if pf else None
        items.append(j)
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/diagnoses/{diagnosis_id}")
def diagnosis_detail(diagnosis_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    d = db.get(Diagnosis, diagnosis_id)
    if d is None:
        raise not_found("diagnosis")
    return diag_json(d, db.get(Trace, d.target_trace_id))
