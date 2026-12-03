"""I3 API: real-agent experiments of approved proposals (``/api/v3/improvement-experiments``).

People and service keys:
* ``POST /`` (operate): create from an APPROVED_FOR_EXPERIMENT proposal (201; idempotent with ``idempotency_key``);
* ``POST /{id}/approve`` (approve): authorize execution; separate from the proposal review;
* ``POST /{id}/cancel`` (operate);
* ``GET /``, ``GET /{id}`` (read).

Runner keys (scope ``evaluate``; only for their own source and agent):
* ``GET /{id}``;
* ``POST /{id}/claim``, ``/heartbeat``, ``/attach``, ``/conclude``.
``conclude`` is also open to ``operate`` (a runner that died after its evaluation finished).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import audit
from app.db.models import ImprovementExperiment
from app.improve import experiments as xp
from app.improve import loops

router = APIRouter(prefix="/v3/improvement-experiments", tags=["improve"])
_ID = r"^[0-9a-f]{32}$"


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def _fail(exc: xp.ExperimentError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


def _factory(request: Request) -> Any:
    from app.db.session import get_session_factory

    return getattr(request.app.state, "session_factory", None) or get_session_factory()


def _sweep(request: Request, experiment_id: str) -> None:
    """Fail an expired lease (own transaction), then let the experiment's loop (if any) advance from the facts before
    this request acts on it. The loop's budgets, notably its wall clock, are thus applied before an approval, claim,
    heartbeat, attach or conclusion: an experiment of a loop that has run out of time is cancelled, not run."""
    xp.sweep(_factory(request), experiment_id)
    loops.after_experiment(_factory(request), experiment_id)


def _loop_after(request: Request, db: Session, experiment_id: str) -> None:
    """I4: an experiment of a loop ended. Commit it first, then advance the loop in its own transaction (the loop's
    row lock is always taken before an experiment's, so this ordering cannot deadlock with a loop cancellation)."""
    db.commit()
    loops.after_experiment(_factory(request), experiment_id)


def _refused(request: Request, action: str, exc: xp.ExperimentError, experiment_id: str | None) -> None:
    if exc.status in (403, 409):
        audit.record_refusal(_factory(request), actor=_actor(request), action=action, code=exc.code,
                             message=exc.message, target_type="improvement_experiment", target_id=experiment_id,
                             details={"key_id": _auth(request).get("key_id")})


class CreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str = Field(pattern=_ID)
    gate_id: str = Field(pattern=_ID)
    gate_version: int | None = Field(default=None, ge=1)
    dataset_id: str | None = Field(default=None, pattern=_ID)
    dataset_version: int | None = Field(default=None, ge=1)
    repeats: int = Field(default=3, ge=1, le=10)
    deadline_s: float = Field(default=120.0, ge=5, le=900)
    max_runs: int | None = Field(default=None, ge=1, le=10_000)
    runner_key_id: str | None = Field(default=None, pattern=_ID)
    idempotency_key: str = Field(min_length=8, max_length=128)


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=2000)


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runner_version: str | None = Field(default=None, max_length=32)
    sdk_version: str | None = Field(default=None, max_length=32)
    python_version: str | None = Field(default=None, max_length=32)
    platform: str | None = Field(default=None, max_length=64)
    isolation: dict[str, Any] | None = None
    baseline_config_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    candidate_config_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class AttachIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluation_id: str = Field(pattern=_ID)


@router.post("", status_code=201)
def create(body: CreateIn, request: Request, response: Response,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if _auth(request).get("key_type") == "runner":
        raise HTTPException(403, detail={"code": "forbidden", "message": "runner keys cannot create experiments"})
    try:
        x, created = xp.create(db, _auth(request), proposal_id=body.proposal_id, gate_id=body.gate_id,
                               gate_version=body.gate_version, dataset_id=body.dataset_id,
                               dataset_version=body.dataset_version, repeats=body.repeats, deadline_s=body.deadline_s,
                               max_runs=body.max_runs, runner_key_id=body.runner_key_id,
                               idempotency_key=body.idempotency_key, actor=_actor(request))
    except xp.ExperimentError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="experiment.created", target_type="improvement_experiment",
                     target_id=x.id, details={"proposal_id": x.proposal_id, "author": x.proposal_author,
                                              "dataset_version_id": x.dataset_version_id, "gate_version_id":
                                              x.gate_version_id, "repeats": x.repeats, "max_runs": x.max_runs})
    response.status_code = 201 if created else 200
    return {**xp.to_json(db, x), "created": created}


@router.get("")
def list_experiments(request: Request, proposal_id: str | None = Query(default=None, pattern=_ID),
                     diagnosis_id: str | None = Query(default=None, pattern=_ID),
                     loop_id: str | None = Query(default=None, pattern=_ID),
                     evaluation_id: str | None = Query(default=None, pattern=_ID),
                     status: str | None = Query(default=None, pattern=r"^(CREATED|APPROVED|RUNNING|COMPLETED|FAILED|CANCELLED)$"),
                     limit: int = Query(default=50, ge=1, le=200),
                     db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(ImprovementExperiment).order_by(ImprovementExperiment.created_at.desc()).limit(limit)
    if loop_id:  # I4: a loop's experiments (a runner key sees only its own source's, like every experiment)
        from app.db.models import ImprovementLoopIteration

        q = q.join(ImprovementLoopIteration, ImprovementLoopIteration.id == ImprovementExperiment.loop_iteration_id
                   ).where(ImprovementLoopIteration.loop_id == loop_id)
    if status:
        q = q.where(ImprovementExperiment.status == status)
    if proposal_id:
        q = q.where(ImprovementExperiment.proposal_id == proposal_id)
    if diagnosis_id:
        q = q.where(ImprovementExperiment.diagnosis_id == diagnosis_id)
    if evaluation_id:  # W2: the experiment whose execution produced this evaluation
        q = q.where(ImprovementExperiment.evaluation_id == evaluation_id)
    auth = _auth(request)
    from app.auth.scope import restrict

    q = restrict(q, auth, ImprovementExperiment.source)  # P4-C: the page holds the member's own experiments
    return {"items": [xp.to_json(db, x) for x in db.scalars(q) if xp.visible(db, auth, x)]}


@router.get("/{experiment_id}")
def get_experiment(experiment_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _sweep(request, experiment_id)
    try:
        x = xp.get(db, _auth(request), experiment_id)
    except xp.ExperimentError as exc:
        raise _fail(exc) from exc
    return xp.to_json(db, x)


@router.post("/{experiment_id}/approve")
def approve(experiment_id: str, body: NoteIn, request: Request,
            db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    # The body has no client-declared actor, so the authenticated principal is recorded and the note is kept verbatim
    # (attributed_actor would label the principal itself as an unauthenticated self-declared name).
    actor, note = _actor(request), body.note
    _sweep(request, experiment_id)
    try:
        x, changed = xp.approve(db, _auth(request), experiment_id, actor=actor, note=note)
    except xp.ExperimentError as exc:
        _refused(request, "experiment.approve_refused", exc, experiment_id)
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=actor, action="experiment.approved", target_type="improvement_experiment",
                     target_id=x.id, details=(x.authorization or {}).get("experiment"))
    return {**xp.to_json(db, x), "changed": changed}


@router.post("/{experiment_id}/cancel")
def cancel(experiment_id: str, body: NoteIn, request: Request,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if _auth(request).get("key_type") == "runner":
        raise HTTPException(403, detail={"code": "forbidden", "message": "runner keys cannot cancel experiments"})
    try:
        x, changed = xp.cancel(db, _auth(request), experiment_id, actor=_actor(request), reason=body.note)
    except xp.ExperimentError as exc:
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=_actor(request), action="experiment.cancelled", target_type="improvement_experiment",
                     target_id=x.id, details={"reason": body.note})
        _loop_after(request, db, x.id)
    return {**xp.to_json(db, x), "changed": changed}


@router.post("/{experiment_id}/claim")
def claim(experiment_id: str, body: ClaimIn, request: Request,
          db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _sweep(request, experiment_id)
    try:
        x, created = xp.claim(db, _auth(request), experiment_id, body.model_dump(exclude_none=True))
    except xp.ExperimentError as exc:
        _refused(request, "experiment.claim_refused", exc, experiment_id)
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="experiment.claimed", target_type="improvement_experiment",
                     target_id=x.id, details={"runner_key_id": x.runner_key_id})
    return {**xp.to_json(db, x), "claimed": created}


@router.post("/{experiment_id}/heartbeat")
def heartbeat(experiment_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _sweep(request, experiment_id)
    try:
        x = xp.heartbeat(db, _auth(request), experiment_id)
    except xp.ExperimentError as exc:
        raise _fail(exc) from exc
    return {"id": x.id, "status": x.status, "lease_expires_at": x.lease_expires_at}


@router.post("/{experiment_id}/attach")
def attach(experiment_id: str, body: AttachIn, request: Request,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _sweep(request, experiment_id)
    try:
        x, created = xp.attach(db, _auth(request), experiment_id, body.evaluation_id)
    except xp.ExperimentError as exc:
        _refused(request, "experiment.attach_refused", exc, experiment_id)
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="experiment.evaluation_attached",
                     target_type="improvement_experiment", target_id=x.id, details={"evaluation_id": x.evaluation_id})
    return {**xp.to_json(db, x), "attached": created}


@router.post("/{experiment_id}/conclude")
def conclude(experiment_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _sweep(request, experiment_id)
    try:
        x, created = xp.conclude(db, _auth(request), experiment_id, actor=_actor(request))
    except xp.ExperimentError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="experiment.concluded", target_type="improvement_experiment",
                     target_id=x.id, details={"status": x.status, "gate_verdict": x.gate_verdict,
                                              "measured_outcome": x.measured_outcome, "verdict_id": x.verdict_id})
        _loop_after(request, db, x.id)
    return {**xp.to_json(db, x), "concluded": created}
