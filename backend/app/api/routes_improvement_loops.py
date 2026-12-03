"""I4 API: closed improvement loops (``/api/v3/improvement-loops``).

People and service keys:
* ``POST /`` (operate): start a loop from a COMPLETED I3 experiment, with a budget (201; idempotent with
  ``idempotency_key``). It builds the first feedback pack and queues one I2 generation;
* ``POST /{id}/cancel`` (operate): cancel the loop and every experiment of it that has not ended;
* ``GET /``, ``GET /{id}``, ``GET /{id}/iterations/{n}/feedback`` (read).

Runner keys (scope ``evaluate``): ``GET /{id}`` only, a reduced view (status and experiment ids) for their own source.

Nothing here approves anything: proposal reviews (I2) and experiment approvals (I3) stay separate human decisions on
their own endpoints, with the ``approve`` scope.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import audit
from app.db.models import ImprovementLoop, ImprovementLoopIteration
from app.improve import loops

router = APIRouter(prefix="/v3/improvement-loops", tags=["improve"])
_ID = r"^[0-9a-f]{32}$"


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def _fail(exc: loops.LoopError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


def _factory(request: Request) -> Any:
    from app.db.session import get_session_factory

    return getattr(request.app.state, "session_factory", None) or get_session_factory()


class BudgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_iterations: int | None = None
    max_candidates_per_iteration: int | None = None
    max_experiments: int | None = None
    max_runs: int | None = None
    max_model_calls: int | None = None
    max_wall_clock_s: int | None = None


class StartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed_experiment_id: str = Field(pattern=_ID)
    # P3: optional fresh I1 diagnosis of the seed experiment's own evaluation (validated; default: the seed's)
    diagnosis_id: str | None = Field(default=None, pattern=_ID)
    budget: BudgetIn | None = None
    idempotency_key: str = Field(min_length=8, max_length=128)


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=2000)


@router.post("", status_code=201)
def start(body: StartIn, request: Request, response: Response,
          db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.core.config import require_model_features

    require_model_features()  # P4-C: a loop generates proposals with a model each iteration
    try:
        loop, created = loops.start(db, _auth(request), seed_experiment_id=body.seed_experiment_id,
                                    budget=body.budget.model_dump(exclude_none=True) if body.budget else None,
                                    idempotency_key=body.idempotency_key, actor=_actor(request),
                                    diagnosis_id=body.diagnosis_id)
    except loops.LoopError as exc:
        if exc.status in (403, 409):
            audit.record_refusal(_factory(request), actor=_actor(request), action="loop.start_refused", code=exc.code,
                                 message=exc.message, target_type="improvement_experiment",
                                 target_id=body.seed_experiment_id, details={})
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="loop.started", target_type="improvement_loop",
                     target_id=loop.id, details={"seed_experiment_id": loop.seed_experiment_id, "budget": loop.budget,
                                                 "baseline_hash": loop.baseline_hash,
                                                 "diagnosis_id": loop.diagnosis_id,
                                                 "diagnosis_origin": "seed" if body.diagnosis_id is None
                                                 else "seed_evaluation"})
    else:
        response.status_code = 200
    return {**loops.to_json(db, loop), "created": created}


@router.get("")
def list_loops(request: Request, seed_experiment_id: str | None = Query(default=None, pattern=_ID),
               agent_id: str | None = Query(default=None, max_length=64), limit: int = Query(default=50, ge=1, le=200),
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(ImprovementLoop).order_by(ImprovementLoop.created_at.desc()).limit(limit)
    if seed_experiment_id:
        q = q.where(ImprovementLoop.seed_experiment_id == seed_experiment_id)
    if agent_id:
        q = q.where(ImprovementLoop.agent_id == agent_id)
    auth = _auth(request)
    from app.auth.scope import restrict

    q = restrict(q, auth, ImprovementLoop.source)  # P4-C
    return {"items": [{"id": lp.id, "status": lp.status, "stop_reason": lp.stop_reason, "agent_id": lp.agent_id,
                       "seed_experiment_id": lp.seed_experiment_id, "budget": lp.budget, "used": lp.used,
                       "best": lp.best, "created_by": lp.created_by, "created_at": lp.created_at,
                       "finished_at": lp.finished_at}
                      for lp in db.scalars(q) if loops.visible(db, auth, lp)]}


@router.get("/{loop_id}")
def get_loop(loop_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    auth = _auth(request)
    try:
        loops.get(db, auth, loop_id)  # 404 before anything is advanced for someone who may not see it
    except loops.LoopError as exc:
        raise _fail(exc) from exc
    db.rollback()
    loops.reconcile_in(_factory(request), loop_id)  # advance from persisted facts (wall clock, ended experiments)
    loop = loops.get(db, auth, loop_id)
    return loops.runner_view(db, auth, loop) if auth.get("key_type") == "runner" else loops.to_json(db, loop)


@router.get("/{loop_id}/iterations/{index}/feedback")
def get_feedback(loop_id: str, index: int, request: Request,
                 db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        loop = loops.get(db, _auth(request), loop_id)
    except loops.LoopError as exc:
        raise _fail(exc) from exc
    it = db.scalar(select(ImprovementLoopIteration).where(ImprovementLoopIteration.loop_id == loop.id,
                                                          ImprovementLoopIteration.index == index))
    if it is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "iteration not found"})
    return {"loop_id": loop.id, "iteration": it.index, "feedback_version": it.feedback_version,
            "feedback_hash": it.feedback_hash, "source_experiment_ids": it.source_experiment_ids,
            "feedback": it.feedback}


@router.post("/{loop_id}/cancel")
def cancel(loop_id: str, body: NoteIn, request: Request,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        loop, changed = loops.cancel(db, _auth(request), loop_id, actor=_actor(request), note=body.note)
    except loops.LoopError as exc:
        raise _fail(exc) from exc
    return {**loops.to_json(db, loop), "changed": changed}
