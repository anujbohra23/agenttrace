"""E5: regression-gate verdicts (``/api/v3/verdicts``). Gate definitions are served with suites (``/api/v3/gates``).

* ``POST /api/v3/verdicts``: decide (or return the already-decided) verdict for a baseline and a candidate under one
  gate version. Runner keys: only for evaluations they own, and gates within their sources and agents. People and
  service keys with ``operate``: any. Incomparable inputs are refused (409) and no verdict is recorded.
* ``GET``: ``read`` sees every verdict; a runner key sees only verdicts of its sources and agents (others: 404).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_scoring import bound_reader, evaluation_for
from app.auth import audit
from app.db.models import AgentGateVerdict
from app.v3 import evaluations as evals
from app.v3 import gates
from app.v3 import scoring as sc

router = APIRouter(prefix="/v3/verdicts", tags=["verdicts"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


class Side(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    config: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")


class VerdictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gate_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    gate_version: int | None = Field(default=None, ge=1)  # None = the latest published version
    baseline: Side
    candidate: Side


@router.post("", status_code=201)
def decide(body: VerdictIn, request: Request, response: Response,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """201 for a newly decided verdict; 200 for the same inputs decided before (returned unchanged)."""
    from app.db.session import get_session_factory

    factory = getattr(request.app.state, "session_factory", None) or get_session_factory()
    for side in (body.baseline, body.candidate):
        evals.sweep(factory, side.evaluation_id)
    base = evaluation_for(request, db, body.baseline.evaluation_id, write=True)
    cand = evaluation_for(request, db, body.candidate.evaluation_id, write=True)
    db.refresh(base)
    db.refresh(cand)
    actor = str(_auth(request).get("actor") or "local-user")
    try:
        gate, gv = sc.resolve_version(db, bound_reader(_auth(request)), "gate", body.gate_id, body.gate_version)
        verdict, created = gates.compute_verdict(db, gate, gv, base, body.baseline.config, cand, body.candidate.config,
                                                 actor=actor)
    except sc.ScoringError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                "details": exc.details}) from exc
    if created:
        audit.record(db, actor=actor, action="verdict.decided", target_type="verdict", target_id=verdict.id,
                     details={"verdict": verdict.verdict, "gate_id": gate.id, "gate_version": gv.version,
                              "gate_hash": gv.content_hash, "baseline": f"{base.id}:{body.baseline.config}",
                              "candidate": f"{cand.id}:{body.candidate.config}",
                              "reasons": [r["code"] for r in verdict.reasons]})
    response.status_code = 201 if created else 200
    return {**gates.verdict_json(verdict), "created": created}


def _readable(request: Request, v: AgentGateVerdict | None) -> AgentGateVerdict:
    if v is None or not bound_reader(_auth(request)).may_read(v):  # type: ignore[arg-type]
        raise not_found("verdict")
    return v


@router.get("/{verdict_id}")
def get_verdict(verdict_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return gates.verdict_json(_readable(request, db.get(AgentGateVerdict, verdict_id)))


@router.get("")
def list_verdicts(request: Request, evaluation_id: str | None = None, gate_id: str | None = None, limit: int = 50,
                  db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(AgentGateVerdict).order_by(AgentGateVerdict.created_at.desc()).limit(max(1, min(limit, 200)))
    if evaluation_id:
        q = q.where(or_(AgentGateVerdict.baseline_evaluation_id == evaluation_id,
                        AgentGateVerdict.candidate_evaluation_id == evaluation_id))
    if gate_id:
        q = q.where(AgentGateVerdict.gate_id == gate_id)
    reader = bound_reader(_auth(request))
    return {"items": [gates.verdict_json(v, detail=False) for v in db.scalars(q)
                      if reader.may_read(v)]}  # type: ignore[arg-type]
