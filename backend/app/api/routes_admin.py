"""S1.3a: the administration API (members, invitations, API keys, audit). OIDC mode only; signed-in admins only.

Authorization is layered and every layer is server-side:

1. ``required_scope`` maps every ``/api/admin`` path (reads included) to the ``admin`` scope, which only the human
   ``admin`` role holds; API keys can never hold it, and cookie-authenticated writes pass the same-origin (CSRF)
   check first (S1.1).
2. ``require_admin`` (this router) refuses anything but oidc mode and a signed-in admin session.
3. ``app.auth.admin_service`` re-checks, inside its lock, that the actor is still an active admin, and enforces
   fresh authentication, self-protection and the last-admin rule.

A refused operation is rolled back, then audited in its own transaction. Responses are ``Cache-Control: no-store``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import admin_service as svc
from app.auth.audit import ACTIONS, record_refusal
from app.core.config import get_settings
from app.db.models import AdminAuditEvent


def require_admin(request: Request) -> None:
    if get_settings().auth_mode != "oidc":
        raise HTTPException(404, detail={"code": "admin_requires_oidc", "message": "the administration API is only "
                                         "available in oidc auth mode; use python -m app.admin / app.keys"})
    auth = getattr(request.state, "auth", None) or {}
    if auth.get("mode") != "oidc" or auth.get("role") != "admin" or not auth.get("user_id"):
        raise HTTPException(403, detail={"code": "forbidden", "message": "administrators only"})


router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _actor(request: Request) -> svc.Actor:
    a = request.state.auth
    return svc.Actor(name=a["actor"], user_id=a["user_id"], auth_time=a.get("auth_time"))


def _run(request: Request, db: Session, fn: Any) -> Any:
    try:
        return fn()
    except svc.AdminRefused as exc:
        db.rollback()  # nothing the refused operation touched is committed
        record_refusal(request.app.state.session_factory, actor=request.state.auth["actor"], action=exc.action,
                       code=exc.code, message=exc.message, target_type=exc.target_type, target_id=exc.target_id,
                       details={k: v for k, v in exc.details.items() if k != "reauth_url"})
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                "details": exc.details or None}) from exc


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- members ---------------------------------------------------------------------------------------------------

class RoleChange(_Body):
    role: str = Field(max_length=16)
    expected_role: str | None = Field(default=None, max_length=16)


@router.get("/members")
def members(db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return {"items": svc.list_members(db)}


@router.patch("/members/{user_id}")
def change_role(user_id: str, body: RoleChange, request: Request,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _run(request, db, lambda: svc.change_role(db, _actor(request), user_id=user_id, role=body.role,
                                                     expected_role=body.expected_role))


@router.post("/members/{user_id}/disable")
def disable(user_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _run(request, db, lambda: svc.disable_user(db, _actor(request), user_id=user_id))


@router.post("/members/{user_id}/enable")
def enable(user_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _run(request, db, lambda: svc.enable_user(db, _actor(request), user_id=user_id))


# ---- invitations -----------------------------------------------------------------------------------------------

class InvitationIn(_Body):
    email: str = Field(max_length=320)
    role: str = Field(max_length=16)
    days: int = Field(default=7, ge=1, le=30)
    confirm_admin: bool = False


@router.get("/invitations")
def invitations(db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return {"items": svc.list_invitations(db)}


@router.post("/invitations", status_code=201)
def invite(body: InvitationIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _run(request, db, lambda: svc.create_invitation(db, _actor(request), email=body.email, role=body.role,
                                                           days=body.days, confirm_admin=body.confirm_admin))


@router.post("/invitations/{invitation_id}/revoke")
def revoke_invitation(invitation_id: str, request: Request,
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _run(request, db, lambda: svc.revoke_invitation(db, _actor(request), invitation_id=invitation_id))


# ---- API keys --------------------------------------------------------------------------------------------------

class KeyIn(_Body):
    name: str = Field(max_length=64)
    type: str = Field(max_length=16)
    sources: list[str] = Field(default_factory=list, max_length=50)
    agents: list[str] | None = Field(default=None, max_length=50)
    scopes: list[str] | None = Field(default=None, max_length=8)
    expires_days: int | None = None
    no_expiry_reason: str | None = Field(default=None, max_length=500)


class RotateIn(_Body):
    grace_hours: float = 24


def _secret_response(r: svc.KeyResult) -> dict[str, Any]:
    return {"key": r.key, "secret": r.secret,
            "secret_notice": "shown once; it cannot be retrieved again. Store it now."}


@router.get("/keys")
def keys(db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return {"items": svc.list_keys(db)}


@router.post("/keys", status_code=201)
def create_key(body: KeyIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _secret_response(_run(request, db, lambda: svc.create_api_key(
        db, _actor(request), name=body.name, key_type=body.type, sources=body.sources, agents=body.agents,
        scopes=body.scopes, expires_days=body.expires_days, no_expiry_reason=body.no_expiry_reason)))


@router.post("/keys/{key_id}/rotate")
def rotate_key(key_id: str, request: Request, body: RotateIn | None = None,
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    grace = body.grace_hours if body else 24
    return _secret_response(_run(request, db, lambda: svc.rotate_api_key(db, _actor(request), key_id=key_id,
                                                                         grace_hours=grace)))


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _run(request, db, lambda: svc.revoke_api_key(db, _actor(request), key_id=key_id))


@router.get("/sources")
def sources(db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return {"items": svc.known_sources(db)}


# ---- audit -----------------------------------------------------------------------------------------------------

@router.get("/audit")
def audit_log(action: str | None = None, actor: str | None = Query(default=None, max_length=64),
              target_id: str | None = Query(default=None, max_length=64), outcome: str | None = None,
              before: datetime | None = None, limit: int = Query(default=50, ge=1, le=200),
              db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if action is not None and action not in ACTIONS:
        raise HTTPException(422, detail={"code": "validation_error", "message": f"unknown action {action!r}"})
    q = select(AdminAuditEvent)
    if action:
        q = q.where(AdminAuditEvent.action == action)
    if actor:
        q = q.where(AdminAuditEvent.actor == actor)
    if target_id:
        q = q.where(AdminAuditEvent.target_id == target_id)
    if outcome in ("ok", "refused"):
        q = q.where(AdminAuditEvent.outcome == outcome)
    if before:
        q = q.where(AdminAuditEvent.at < before)
    rows = list(db.scalars(q.order_by(AdminAuditEvent.at.desc(), AdminAuditEvent.id.desc()).limit(limit + 1)))
    items = [{"id": e.id, "at": e.at, "actor": e.actor, "action": e.action, "outcome": e.outcome,
              "target_type": e.target_type, "target_id": e.target_id, "details": e.details} for e in rows[:limit]]
    return {"items": items, "next_before": items[-1]["at"] if len(rows) > limit else None}
