"""Sign-in, sign-out and "who am I" (S1.1). Active only in ``oidc`` auth mode; ``local`` and ``token`` are unchanged.

The browser reaches these through the UI's same-origin ``/api`` proxy, so cookies belong to the UI's origin
(``AGENTTRACE_PUBLIC_URL``), and the provider redirects back to ``<public_url>/api/auth/callback``.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select

from app.auth import oidc
from app.auth.sessions import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    LoginError,
    consume_login,
    cookie_options,
    create_session,
    resolve_session,
    revoke_session,
    start_login,
)
from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import Invitation, Membership, User, Workspace
from app.db.session import session_scope
from app.v3.auth import same_origin_violation

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

_SAFE_RETURN = re.compile(r"^/(?!/)[A-Za-z0-9\-._~/?#\[\]@!$&'()*+,;=%]{0,500}$")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": None}})


def _safe_return_to(value: str | None) -> str:
    """Only same-origin relative paths: never an absolute URL, a scheme-relative //host or a backslash trick."""
    if not value or "\\" in value or not _SAFE_RETURN.match(value):
        return "/"
    return value


def _oidc_enabled() -> bool:
    return get_settings().auth_mode == "oidc"


@router.get("/login")
def login(request: Request, next: str | None = None) -> Any:
    if not _oidc_enabled():
        return _error(404, "oidc_disabled", "sign-in is only available in oidc auth mode")
    settings = get_settings()
    try:
        client = oidc.get_client()
        with session_scope(request.app.state.session_factory) as s:
            binding, pending = start_login(s, settings, _safe_return_to(next))
        url = client.authorization_url(state=pending.state, nonce=pending.nonce, code_verifier=pending.code_verifier)
    except oidc.OIDCError as exc:
        log.warning("sign-in could not start", extra={"code": exc.code})
        return _error(503, exc.code, exc.message)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(LOGIN_COOKIE, binding, **cookie_options(settings.login_attempt_ttl_s))  # type: ignore[arg-type]
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _access(s: Any, user: User, workspace: Workspace) -> str | None:
    """The user's role in this workspace: an existing membership, or a pending invitation for their *verified* email."""
    m = s.get(Membership, (user.id, workspace.id))
    if m is not None:
        return str(m.role)
    if not (user.email and user.email_verified):
        return None
    now = datetime.now(UTC)
    inv = s.scalar(select(Invitation).where(Invitation.workspace_id == workspace.id,
                                            Invitation.email == user.email.lower(), Invitation.accepted_at.is_(None),
                                            Invitation.revoked_at.is_(None), Invitation.expires_at > now)
                   .order_by(Invitation.created_at).with_for_update())
    if inv is None:
        return None
    inv.accepted_by, inv.accepted_at = user.id, now
    s.add(Membership(user_id=user.id, workspace_id=workspace.id, role=inv.role, created_by=f"invitation:{inv.id}"))
    return str(inv.role)


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None) -> Any:
    if not _oidc_enabled():
        return _error(404, "oidc_disabled", "sign-in is only available in oidc auth mode")
    settings = get_settings()
    factory = request.app.state.session_factory

    def fail(status: int, code_: str, message: str) -> JSONResponse:
        resp = _error(status, code_, message)
        resp.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        log.warning("sign-in refused", extra={"code": code_})
        return resp

    try:
        with session_scope(factory) as s:  # consumed in its own transaction: a failed callback cannot be replayed
            pending = consume_login(s, request.cookies.get(LOGIN_COOKIE), state)
    except LoginError as exc:
        return fail(400, exc.code, exc.message)
    if error:
        return fail(400, "provider_error", f"the identity provider returned an error: {error[:64]}")
    if not code:
        return fail(400, "missing_code", "the callback carried no authorization code")
    client = oidc.get_client()
    try:
        tokens = client.exchange_code(code=code, code_verifier=pending.code_verifier)
        claims = client.validate_id_token(str(tokens["id_token"]), nonce=pending.nonce)
    except oidc.OIDCError as exc:
        return fail(401 if exc.code == "invalid_id_token" else 502, exc.code, exc.message)
    issuer, subject = str(claims["iss"]), str(claims["sub"])
    email = claims.get("email")
    with session_scope(factory) as s:
        workspace = s.scalar(select(Workspace).order_by(Workspace.created_at))
        if workspace is None:
            return fail(503, "not_bootstrapped", "no workspace exists; run python -m app.admin bootstrap")
        user = s.scalar(select(User).where(User.issuer == issuer, User.subject == subject).with_for_update())
        if user is None:
            user = User(id=new_id(), issuer=issuer, subject=subject)
            s.add(user)
        user.email = str(email).lower()[:320] if isinstance(email, str) else None
        user.email_verified = claims.get("email_verified") is True
        user.name = str(claims.get("name") or "")[:200] or None
        s.flush()
        if user.disabled_at is not None:
            return fail(403, "user_disabled", "this account is disabled")
        role = _access(s, user, workspace)
        if role is None:
            return fail(403, "no_access", "signed in, but this account has no access to this workspace; ask an admin")
        user.last_login_at = datetime.now(UTC)
        # a session this browser already held (another account, or a planted cookie) ends here: one per sign-in
        revoke_session(s, request.cookies.get(SESSION_COOKIE), reason="replaced")
        token = create_session(s, settings, user_id=user.id, workspace_id=workspace.id,
                               user_agent=request.headers.get("user-agent"))
    resp = RedirectResponse(pending.return_to, status_code=302)
    resp.set_cookie(SESSION_COOKIE, token, **cookie_options(settings.session_absolute_ttl_s))  # type: ignore[arg-type]
    resp.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    resp.headers["Cache-Control"] = "no-store"
    log.info("signed in", extra={"user_id": user.id, "role": role})
    return resp


@router.post("/logout")
def logout(request: Request) -> Any:
    settings = get_settings()
    if settings.auth_mode == "oidc":
        violation = same_origin_violation(request, settings.public_url)
        if violation:
            return _error(403, "csrf_rejected", f"request refused: {violation}")
    with session_scope(request.app.state.session_factory) as s:
        revoked = revoke_session(s, request.cookies.get(SESSION_COOKIE))
    resp = JSONResponse({"logged_out": True, "session_revoked": revoked})
    resp.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return resp


@router.get("/me")
def me(request: Request) -> Any:
    settings = get_settings()
    if settings.auth_mode != "oidc":
        return {"mode": settings.auth_mode, "authenticated": settings.auth_mode == "local",
                "user": None, "role": None, "workspace_id": "default" if settings.auth_mode == "local" else None}
    with session_scope(request.app.state.session_factory) as s:
        r = resolve_session(s, settings, request.cookies.get(SESSION_COOKIE))
        n_ws = s.scalar(select(func.count()).select_from(Workspace)) or 0
    if r is None:
        return {"mode": "oidc", "authenticated": False, "bootstrapped": n_ws > 0, "user": None, "role": None,
                "workspace_id": None}
    if r.rotated_token:
        request.state.rotated_session_token = r.rotated_token
    return {"mode": "oidc", "authenticated": True, "bootstrapped": True, "role": r.role, "workspace_id": r.workspace_id,
            "user": {"id": r.user.id, "email": r.user.email, "name": r.user.name}}
