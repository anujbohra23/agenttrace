"""I5 API: held-out validations, release proposals, released configurations and production signals.

* ``/api/v3/heldout-validations``: ``POST`` (operate) creates a validation of one improvement-set PASS on one holdout
  dataset version, with its experiment in CREATED state; a different person approves that experiment
  (``POST /api/v3/improvement-experiments/{id}/approve``) and a runner executes it. ``GET`` (read). ``POST
  /{id}/cancel`` (operate).
* ``/api/v3/release-proposals``: ``POST`` (operate) for a PASS validation; ``/approve`` and ``/reject`` (approve, by
  someone else); ``/released`` and ``/withdraw`` (operate; a person's record, nothing is deployed); ``/bundle``.
* ``/api/v3/released-configurations``: ``GET`` (read), ``/{id}/signals`` (read), ``/{id}/rollback`` (approve; a
  person's record of a rollback they performed).

Runner keys can use none of these. Every change is audited with the authenticated principal.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import audit
from app.db.models import HeldoutValidation, ReleasedConfiguration, ReleaseProposal
from app.improve import releases as rel
from app.improve import validation as val

router = APIRouter(prefix="/v3", tags=["improve"])
_ID = r"^[0-9a-f]{32}$"


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def _fail(exc: val.ValidationError | rel.ReleaseError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


def _no_runner(request: Request) -> None:
    a = _auth(request)
    if a.get("key_type") == "runner" or a.get("evaluate_only"):
        raise HTTPException(403, detail={"code": "forbidden", "message": "runner keys cannot use this endpoint"})


class ValidationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_experiment_id: str = Field(pattern=_ID)
    dataset_id: str = Field(pattern=_ID)
    dataset_version: int | None = Field(default=None, ge=1)
    idempotency_key: str = Field(min_length=8, max_length=128)


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=2000)


class ProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    validation_id: str = Field(pattern=_ID)
    idempotency_key: str = Field(min_length=8, max_length=128)


class ReleasedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str | None = Field(default=None, max_length=2000)


# ---- held-out validations ---------------------------------------------------------------------------------------

@router.post("/heldout-validations", status_code=201)
def create_validation(body: ValidationIn, request: Request, response: Response,
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        v, created = val.create(db, _auth(request), source_experiment_id=body.source_experiment_id,
                                dataset_id=body.dataset_id, dataset_version=body.dataset_version,
                                idempotency_key=body.idempotency_key, actor=_actor(request))
    except val.ValidationError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="validation.created", target_type="heldout_validation",
                     target_id=v.id, details={"source_experiment_id": v.source_experiment_id,
                                              "experiment_id": v.experiment_id, "dataset_version_id": v.dataset_version_id,
                                              "candidate_hash": v.candidate_hash})
    response.status_code = 201 if created else 200
    return {**val.to_json(db, v), "created": created}


@router.get("/heldout-validations")
def list_validations(request: Request, source_experiment_id: str | None = Query(default=None, pattern=_ID),
                     agent_id: str | None = Query(default=None, max_length=64),
                     db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _no_runner(request)
    q = select(HeldoutValidation).order_by(HeldoutValidation.created_at.desc()).limit(100)
    if source_experiment_id:
        q = q.where(HeldoutValidation.source_experiment_id == source_experiment_id)
    if agent_id:
        q = q.where(HeldoutValidation.agent_id == agent_id)
    auth = _auth(request)
    from app.auth.scope import restrict

    q = restrict(q, auth, HeldoutValidation.source)  # P4-C
    return {"items": [val.to_json(db, v) for v in db.scalars(q) if val.visible(db, auth, v)]}


@router.get("/heldout-validations/{validation_id}")
def get_validation(validation_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        return val.to_json(db, val.get(db, _auth(request), validation_id))
    except val.ValidationError as exc:
        raise _fail(exc) from exc


@router.post("/heldout-validations/{validation_id}/cancel")
def cancel_validation(validation_id: str, body: NoteIn, request: Request,
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        v, changed = val.cancel(db, _auth(request), validation_id, actor=_actor(request), note=body.note)
    except val.ValidationError as exc:
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=_actor(request), action="validation.cancelled", target_type="heldout_validation",
                     target_id=v.id, details={"status": v.status, "consumed": v.consumed_at is not None})
    return {**val.to_json(db, v), "changed": changed}


# ---- release proposals ------------------------------------------------------------------------------------------

@router.post("/release-proposals", status_code=201)
def create_proposal(body: ProposalIn, request: Request, response: Response,
                    db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        rp, created = rel.create(db, _auth(request), validation_id=body.validation_id,
                                 idempotency_key=body.idempotency_key, actor=_actor(request))
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="release.proposed", target_type="release_proposal",
                     target_id=rp.id, details={"validation_id": rp.validation_id, "candidate_hash": rp.candidate_hash,
                                               "bundle_hash": rp.bundle_hash})
    response.status_code = 201 if created else 200
    return {**rel.to_json(db, rp), "created": created}


@router.get("/release-proposals")
def list_proposals(request: Request, agent_id: str | None = Query(default=None, max_length=64),
                   validation_id: str | None = Query(default=None, pattern=_ID),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _no_runner(request)
    q = select(ReleaseProposal).order_by(ReleaseProposal.created_at.desc()).limit(100)
    if agent_id:
        q = q.where(ReleaseProposal.agent_id == agent_id)
    if validation_id:
        q = q.where(ReleaseProposal.validation_id == validation_id)
    auth = _auth(request)
    from app.auth.scope import restrict

    q = restrict(q, auth, ReleaseProposal.source)  # P4-C
    return {"items": [_with_review(db, rp, rel.to_json(db, rp)) for rp in db.scalars(q) if rel.visible(db, auth, rp)]}


def _with_review(db: Session, rp: ReleaseProposal, out: dict[str, Any]) -> dict[str, Any]:
    """W4: who reviewed the release relative to who proposed it, derived at read time (never stored or rewritten)."""
    from app.auth.principals import review_authorization

    return {**out, "review_authorization": review_authorization(db, rp.created_by, rp.reviewed_by)}


@router.get("/release-proposals/{proposal_id}")
def get_proposal(proposal_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        rp = rel.get(db, _auth(request), proposal_id)
        return _with_review(db, rp, rel.to_json(db, rp))
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc


@router.get("/agents/{agent_id}/configurations")
def configuration_history(agent_id: str, request: Request, source: str | None = Query(default=None, max_length=64),
                          db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """W4 (plan G3): the configurations an agent has been evaluated, proposed, compared or released with, by content
    hash, from existing records only (see ``app.improve.config_history``). Read-only."""
    import re

    from app.improve import config_history

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", agent_id):
        raise HTTPException(404, detail={"code": "not_found", "message": "agent not found"})
    return config_history.history(db, _auth(request), agent_id, source)


@router.get("/release-proposals/{proposal_id}/bundle")
def get_bundle(proposal_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> Response:
    try:
        rp = rel.get(db, _auth(request), proposal_id)
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc
    body = json.dumps(rel.bundle(db, rp), sort_keys=True, indent=2, default=str) + "\n"
    return Response(body, media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="agenttrace-release-{rp.id[:12]}.json"'})


def _review(proposal_id: str, decision: str, body: NoteIn, request: Request, db: Session) -> dict[str, Any]:
    try:
        rp, changed = rel.review(db, _auth(request), proposal_id, decision=decision, actor=_actor(request), note=body.note)
    except rel.ReleaseError as exc:
        if exc.status in (403, 409):
            from app.db.session import get_session_factory

            audit.record_refusal(getattr(request.app.state, "session_factory", None) or get_session_factory(),
                                 actor=_actor(request), action=f"release.{decision}_refused", code=exc.code,
                                 message=exc.message, target_type="release_proposal", target_id=proposal_id)
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=_actor(request), action=f"release.{'approved' if decision == 'approve' else 'rejected'}",
                     target_type="release_proposal", target_id=rp.id,
                     details={"candidate_hash": rp.candidate_hash, "bundle_hash": rp.bundle_hash, "note": rp.review_note})
    return {**rel.to_json(db, rp), "changed": changed}


@router.post("/release-proposals/{proposal_id}/approve")
def approve_proposal(proposal_id: str, body: NoteIn, request: Request,
                     db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _review(proposal_id, "approve", body, request, db)


@router.post("/release-proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: str, body: NoteIn, request: Request,
                    db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _review(proposal_id, "reject", body, request, db)


@router.post("/release-proposals/{proposal_id}/released")
def record_released(proposal_id: str, body: ReleasedIn, request: Request,
                    db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        rp, rc, changed = rel.record_released(db, _auth(request), proposal_id, config_hash=body.config_hash,
                                              actor=_actor(request), note=body.note)
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=_actor(request), action="release.recorded", target_type="released_configuration",
                     target_id=rc.id, details={"release_proposal_id": rp.id, "config_hash": rc.config_hash,
                                               "previous_config_hash": rc.previous_config_hash})
    return {**rel.to_json(db, rp), "released_configuration": rel.released_json(rc), "changed": changed}


@router.post("/release-proposals/{proposal_id}/withdraw")
def withdraw_proposal(proposal_id: str, body: NoteIn, request: Request,
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        rp, changed = rel.withdraw(db, _auth(request), proposal_id, actor=_actor(request), note=body.note)
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=_actor(request), action="release.withdrawn", target_type="release_proposal",
                     target_id=rp.id, details={"note": rp.close_note})
    return {**rel.to_json(db, rp), "changed": changed}


# ---- released configurations and production signals -------------------------------------------------------------

@router.get("/released-configurations")
def list_released(request: Request, agent_id: str = Query(max_length=64), source: str = Query(max_length=64),
                  db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _no_runner(request)
    auth = _auth(request)
    from app.auth.scope import require_source

    require_source(auth, source, "source")  # P4-C
    rows = db.scalars(select(ReleasedConfiguration).where(ReleasedConfiguration.agent_id == agent_id,
                                                         ReleasedConfiguration.source == source)
                      .order_by(ReleasedConfiguration.released_at.desc()).limit(100))
    return {"items": [rel.released_json(rc) for rc in rows if rel.released_visible(db, auth, rc)]}


@router.get("/released-configurations/{released_id}/signals")
def get_signals(released_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        return rel.signals(db, _auth(request), released_id)
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc


@router.post("/released-configurations/{released_id}/rollback")
def record_rollback(released_id: str, body: NoteIn, request: Request,
                    db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        rc, changed = rel.record_rollback(db, _auth(request), released_id, actor=_actor(request), note=body.note)
    except rel.ReleaseError as exc:
        raise _fail(exc) from exc
    if changed:
        audit.record(db, actor=_actor(request), action="release.rollback_recorded",
                     target_type="released_configuration", target_id=rc.id,
                     details={"rolled_back_id": rc.rolled_back_id, "config_hash": rc.config_hash})
    return {**rel.released_json(rc), "changed": changed}
