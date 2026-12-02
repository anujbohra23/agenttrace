"""P4-C: what a source-scoped member manages themselves: their assigned sources (read) and the SDK and runner keys of
those sources (``app.auth.member_keys``). Sessions only (oidc mode); API keys and administrators are refused."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import admin_service as svc
from app.auth import member_keys as mk
from app.auth.audit import record_refusal

router = APIRouter(prefix="/v3/member", tags=["member"])


def _auth(request: Request) -> dict[str, Any]:
    a = getattr(request.state, "auth", None) or {}
    if a.get("mode") != "oidc" or not a.get("user_id"):
        raise HTTPException(403, detail={"code": "forbidden", "message": "signed-in members only"})
    return a


def _actor(a: dict[str, Any]) -> svc.Actor:
    return svc.Actor(name=a["actor"], user_id=a["user_id"], auth_time=a.get("auth_time"))


def _run(request: Request, db: Session, fn: Any) -> Any:
    try:
        return fn()
    except svc.AdminRefused as exc:
        db.rollback()
        record_refusal(request.app.state.session_factory, actor=request.state.auth["actor"], action=exc.action,
                       code=exc.code, message=exc.message, target_type=exc.target_type, target_id=exc.target_id,
                       details={k: v for k, v in exc.details.items() if k != "reauth_url"})
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                "details": exc.details or None}) from exc


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64)
    type: str = Field(max_length=16)
    sources: list[str] = Field(min_length=1, max_length=20)
    agents: list[str] | None = Field(default=None, max_length=50)
    expires_days: int | None = None


class RotateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grace_hours: float = 24


def _secret(r: svc.KeyResult) -> dict[str, Any]:
    return {"key": r.key, "secret": r.secret, "secret_notice": "shown once; it cannot be retrieved again. Store it now."}


@router.get("/sources")
def my_sources(request: Request) -> dict[str, Any]:
    a = _auth(request)
    return {"sources": a.get("member_sources"), "scoped": a.get("member_sources") is not None}


@router.get("/keys")
def list_keys(request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    a = _auth(request)
    return {"items": _run(request, db, lambda: mk.list_keys(db, a))}


@router.post("/keys", status_code=201)
def create_key(body: KeyIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    a = _auth(request)
    return _secret(_run(request, db, lambda: mk.create(db, a, _actor(a), name=body.name, key_type=body.type,
                                                       sources=body.sources, agents=body.agents,
                                                       expires_days=body.expires_days)))


@router.post("/keys/{key_id}/rotate")
def rotate_key(key_id: str, request: Request, body: RotateIn | None = None,
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    a = _auth(request)
    grace = body.grace_hours if body else 24
    return _secret(_run(request, db, lambda: mk.rotate(db, a, _actor(a), key_id=key_id, grace_hours=grace)))


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    a = _auth(request)
    return _run(request, db, lambda: mk.revoke(db, a, _actor(a), key_id=key_id))
