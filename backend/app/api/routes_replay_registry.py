from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_agents import request_error
from app.db.models import AgentConfigVersion, Replay
from app.execution.service import ExecutionRequestError
from app.registry import service as registry
from app.replay.service import create_replay, reconstruct, replay_json
from app.v3.auth import attributed_actor

router = APIRouter(tags=["replay", "configuration registry"])

# ---- replay ---------------------------------------------------------------------------------


class ReplayCreate(BaseModel):
    trace_id: str = Field(max_length=32)
    mode: str = Field(pattern="^(reconstruction|full|stage_synthesis)$")
    config_overrides: dict[str, Any] = Field(default_factory=dict)
    acknowledge_unverified_corpus: bool = False
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/replays", status_code=202)
def start_replay(body: ReplayCreate, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Reconstruction completes immediately (no execution). Full / stage replays are queued."""
    try:
        rp, created = create_replay(db, body.trace_id, mode=body.mode, overrides=body.config_overrides,
                                    acknowledge_unverified_corpus=body.acknowledge_unverified_corpus,
                                    idempotency_key=body.idempotency_key)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {**replay_json(rp, full=True), "created": created}


@router.get("/replays")
def list_replays(source_trace_id: str | None = None, limit: int = Query(50, ge=1, le=200),
                 offset: int = Query(0, ge=0), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(Replay)
    if source_trace_id:
        q = q.where(Replay.source_trace_id == source_trace_id)
    rows = list(db.scalars(q.order_by(Replay.created_at.desc()).limit(limit).offset(offset)))
    return {"items": [replay_json(r) for r in rows], "limit": limit, "offset": offset}


@router.get("/replays/{replay_id}")
def get_replay(replay_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rp = db.get(Replay, replay_id)
    if rp is None:
        raise not_found("replay")
    return replay_json(rp, full=True)


@router.get("/replays/{replay_id}/comparison")
def replay_comparison(replay_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rp = db.get(Replay, replay_id)
    if rp is None:
        raise not_found("replay")
    if rp.mode == "reconstruction":
        return {"mode": "reconstruction", "reconstruction": rp.reconstruction}
    return {"mode": rp.mode, "status": rp.status, "comparison": rp.comparison, "provenance": rp.provenance}


@router.get("/traces/{trace_id}/reconstruction")
def trace_reconstruction(trace_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Read-only reconstruction without creating a replay record."""
    try:
        return reconstruct(db, trace_id)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc


# ---- configuration registry ------------------------------------------------------------------------


@router.get("/agents/{agent_id}/configurations")
def configurations(agent_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return registry.history(db, agent_id)


@router.get("/agents/{agent_id}/configurations/{version}")
def configuration(agent_id: str, version: int, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    v = db.scalar(select(AgentConfigVersion).where(AgentConfigVersion.agent_id == agent_id,
                                                   AgentConfigVersion.version == version))
    if v is None:
        raise not_found("configuration version")
    parent = db.get(AgentConfigVersion, v.parent_id) if v.parent_id else None
    active = registry.get_active(db, agent_id)
    return {**registry.version_json(v, active_id=active[0].version_id if active else None),
            "diff_from_parent": registry.config_diff(parent.config, v.config) if parent else None}


@router.get("/agents/{agent_id}/active-configuration")
def active_configuration(agent_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    active = registry.get_active(db, agent_id)
    if active is None:
        raise not_found("active configuration")
    act, v = active
    return {**registry.version_json(v, active_id=act.version_id), "revision": act.revision,
            "activated_at": act.updated_at}


class PromotionRequest(BaseModel):
    version_id: str | None = None
    autopilot_job_id: str | None = None   # promote the job's recommended candidate (policy-checked)
    expected_revision: int = Field(ge=1)
    actor: str = Field(default="local-user", max_length=64)
    reason: str | None = Field(default=None, max_length=2000)


@router.post("/agents/{agent_id}/promotions")
def promote(agent_id: str, body: PromotionRequest, request: Request,
            db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Explicit human approval. In local mode `actor` is self-declared; in token mode the action is recorded as the
    authenticated key (`attributed_actor`)."""
    actor, reason = attributed_actor(request, body.actor, body.reason)
    try:
        if body.autopilot_job_id:
            from app.autopilot.review import approve_job

            act = approve_job(db, body.autopilot_job_id, expected_revision=body.expected_revision,
                              actor=actor, reason=reason)
        elif body.version_id:
            act = registry.promote(db, agent_id, body.version_id, expected_revision=body.expected_revision,
                                   actor=actor, reason=reason)
        else:
            raise ExecutionRequestError("version_id or autopilot_job_id is required")
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {"agent_id": agent_id, "active_version_id": act.version_id, "revision": act.revision}


class RollbackRequest(BaseModel):
    to_version_id: str
    expected_revision: int = Field(ge=1)
    actor: str = Field(default="local-user", max_length=64)
    reason: str | None = Field(default=None, max_length=2000)


@router.post("/agents/{agent_id}/rollback")
def rollback(agent_id: str, body: RollbackRequest, request: Request,
             db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    actor, reason = attributed_actor(request, body.actor, body.reason)
    try:
        act = registry.rollback(db, agent_id, body.to_version_id, expected_revision=body.expected_revision,
                                actor=actor, reason=reason)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {"agent_id": agent_id, "active_version_id": act.version_id, "revision": act.revision}


@router.get("/agents/{agent_id}/prompt-library")
def prompt_library(agent_id: str) -> dict[str, Any]:
    if agent_id != "research_agent":
        raise not_found("prompt library")
    from research_agent.prompts import SYNTHESIS_INSTRUCTIONS, _h

    return {"items": [{"id": k, "text": v, "hash": _h(v)} for k, v in SYNTHESIS_INSTRUCTIONS.items()]}
