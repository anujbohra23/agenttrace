"""E3: durable evaluations (``/api/v3/evaluations``).

Writes (scope ``evaluate``: runner keys only):
* ``POST /``: create, or return the evaluation of a retried request (same runner key and ``idempotency_key``).
* ``PUT /{id}/runs/{config}/{case}/{repeat}``: record one run (201), or confirm an identical one (200).
* ``POST /{id}/heartbeat``: extend the lease while a long case runs.
* ``POST /{id}/finalize``: close the evaluation as completed or incomplete (idempotent).

Reads (scope ``read``: everyone with read access; a runner key sees only its own evaluations, others are 404):
``GET /``, ``GET /{id}``, ``GET /{id}/runs``.

No route computes a score or a verdict (E4/E5).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.auth import audit
from app.db.models import AgentEvaluation
from app.v3 import evaluations as evals

router = APIRouter(prefix="/v3/evaluations", tags=["evaluations"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _factory(request: Request) -> Any:
    from app.db.session import get_session_factory

    return getattr(request.app.state, "session_factory", None) or get_session_factory()


def _fail(request: Request, exc: evals.EvaluationError, *, evaluation_id: str | None = None,
          slot: dict[str, Any] | None = None) -> HTTPException:
    if exc.audit:
        audit.record_refusal(_factory(request), actor=str(_auth(request).get("actor") or "unknown"),
                             action="evaluation.upload_refused", code=exc.audit, message=exc.message,
                             target_type="evaluation", target_id=evaluation_id,
                             details={"key_id": _auth(request).get("key_id"), **(slot or {})})
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


@router.post("", status_code=201)
def create(body: evals.EvaluationIn, request: Request, response: Response,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """201 for a new evaluation; 200 when this runner key already created it with the same request (a resume)."""
    evals.sweep(_factory(request))
    try:
        ev, created = evals.create(db, _auth(request), body)
    except evals.EvaluationError as exc:
        raise _fail(request, exc, slot={"idempotency_key": body.idempotency_key}) from exc
    response.status_code = 201 if created else 200
    return {**evals.evaluation_json(db, ev), "created": created}


@router.get("")
def list_evaluations(request: Request, dataset_id: str | None = None, agent_id: str | None = None,
                     status: str | None = None, git_sha: str | None = None, pull_request: int | None = None,
                     source: str | None = None, limit: int = 50, offset: int = 0,
                     db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Newest first. W2: ``offset`` pages through the same ordering and ``total`` counts every match (so a page is
    never mistaken for the whole history); ``dataset_role`` says whether the dataset is held out."""
    from sqlalchemy import func

    from app.db.models import AgentDatasetRole

    evals.sweep(_factory(request))
    auth = _auth(request)
    q = select(AgentEvaluation)
    if auth.get("evaluate_only"):
        q = q.where(AgentEvaluation.runner_key_id == auth.get("key_id"))
    if auth.get("member_sources") is not None:  # P4-C: a scoped member's sources only (page and total)
        q = q.where(AgentEvaluation.source.in_(auth["member_sources"]))
    if dataset_id:
        q = q.where(AgentEvaluation.dataset_id == dataset_id)
    if agent_id:
        q = q.where(AgentEvaluation.agent_id == agent_id)
    if status:
        q = q.where(AgentEvaluation.status == status)
    if git_sha:  # E7: a prefix of the runner-reported commit
        q = q.where(AgentEvaluation.git["sha"].as_string().startswith(git_sha.lower()[:64]))
    if pull_request is not None:
        q = q.where(AgentEvaluation.git["pull_request"].as_integer() == pull_request)
    if source:
        q = q.where(AgentEvaluation.source == source)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    page = list(db.scalars(q.order_by(AgentEvaluation.created_at.desc(), AgentEvaluation.id)
                           .limit(max(1, min(limit, 200))).offset(max(0, offset))))
    roles = {r.dataset_id: r.role for r in db.scalars(select(AgentDatasetRole).where(
        AgentDatasetRole.dataset_id.in_({ev.dataset_id for ev in page})))} if page else {}
    return {"items": [{**evals.evaluation_json(db, ev), "dataset_role": roles.get(ev.dataset_id)} for ev in page],
            "total": total, "limit": max(1, min(limit, 200)), "offset": max(0, offset)}


def _readable(request: Request, db: Session, evaluation_id: str) -> AgentEvaluation:
    ev = db.get(AgentEvaluation, evaluation_id)
    if not evals.readable(db, _auth(request), ev):
        raise not_found("evaluation")
    assert ev is not None
    return ev


@router.get("/{evaluation_id}")
def get_evaluation(evaluation_id: str, request: Request,
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.db.models import AgentDatasetRole

    evals.sweep(_factory(request), evaluation_id)
    ev = _readable(request, db, evaluation_id)
    role = db.get(AgentDatasetRole, ev.dataset_id)
    return {**evals.evaluation_json(db, ev), "dataset_role": role.role if role else None}


@router.get("/{evaluation_id}/runs")
def list_runs(evaluation_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ev = _readable(request, db, evaluation_id)
    return {"evaluation_id": ev.id, "status": ev.status,
            "items": [evals.run_json(r) for r in evals.list_runs(db, ev)]}


@router.put("/{evaluation_id}/runs/{config_name}/{case_id}/{repeat_index}")
def record_run(evaluation_id: str, config_name: str, case_id: str, repeat_index: int, request: Request,
               response: Response, raw: dict[str, Any] = Body(), db: Session = Depends(get_db, scope="function"),
               ) -> dict[str, Any]:
    """201 for a newly accepted run; 200 when the identical record was already accepted; 409 for anything else."""
    slot = {"config": config_name[:64], "case": case_id[:64], "repeat": repeat_index}
    try:
        body = evals.RunIn.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(422, detail={"code": "invalid_run", "message": "invalid run record",
                                         "details": exc.errors(include_url=False, include_context=False)[:10]}) from exc
    evals.sweep(_factory(request), evaluation_id)
    try:
        run, created = evals.record_run(db, _auth(request), evaluation_id, config_name, case_id, repeat_index, body, raw)
    except evals.EvaluationError as exc:
        raise _fail(request, exc, evaluation_id=evaluation_id, slot=slot) from exc
    response.status_code = 201 if created else 200
    return {**evals.run_json(run), "created": created}


@router.post("/{evaluation_id}/heartbeat")
def heartbeat(evaluation_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    evals.sweep(_factory(request), evaluation_id)
    try:
        ev = evals.heartbeat(db, _auth(request), evaluation_id)
    except evals.EvaluationError as exc:
        raise _fail(request, exc, evaluation_id=evaluation_id) from exc
    return {"id": ev.id, "status": ev.status, "lease_expires_at": ev.lease_expires_at}


@router.post("/{evaluation_id}/finalize")
def finalize(evaluation_id: str, body: evals.FinalizeIn, request: Request,
             db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    evals.sweep(_factory(request), evaluation_id)
    try:
        ev = evals.finalize(db, _auth(request), evaluation_id, body)
    except evals.EvaluationError as exc:
        raise _fail(request, exc, evaluation_id=evaluation_id) from exc
    return evals.evaluation_json(db, ev)
