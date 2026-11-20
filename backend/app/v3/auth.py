"""Local authentication and scope checks.

Modes (``AGENTTRACE_AUTH_MODE``):
* ``local`` (default): no keys; requests are accepted **only from loopback**. Suitable for a single developer
  machine; never expose port 8000 in this mode.
* ``token``: every /api request needs ``Authorization: Bearer <key>`` whose scopes cover the operation.

Scopes: ``read`` (GET), ``ingest`` (telemetry writes), ``operate`` (start runs/replays/evals/optimizations),
``approve`` (promotions and rollbacks). Observe-only SDK keys get ``ingest`` and therefore cannot approve,
replay or optimize. Single workspace (``default``): this is not multi-tenant isolation.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import ApiKey

LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}
SCOPES = ("read", "ingest", "operate", "approve")
# /api/auth/* handle their own authentication (login flow, logout, "who am I").
PUBLIC = {"/api/health", "/api/ready", "/api/auth/login", "/api/auth/callback", "/api/auth/logout", "/api/auth/me"}

# S1.1 roles for signed-in users. "ingest" is machine-only (API keys); approver is deliberately not a superset of
# operator, so running and approving can be separated.
ROLES = ("viewer", "operator", "approver", "admin")
ROLE_SCOPES: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "operator": frozenset({"read", "operate"}),
    "approver": frozenset({"read", "approve"}),
    "admin": frozenset({"read", "operate", "approve"}),
}
WEB_PROXY_KEY_NAME = "web-proxy"  # the shared development credential of the Compose web container (M1 PR 3)
# Set by the UI's server-side proxy on every request it forwards (and stripped from what browsers send). In oidc mode
# a browser request must be authenticated by the user's session, never by an API key the proxy holds.
PROXY_MARKER_HEADER = "x-agenttrace-client"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def required_scope(method: str, path: str) -> str | None:
    if path in PUBLIC:
        return None
    if method in ("GET", "HEAD", "OPTIONS"):
        return "read"
    if path.startswith("/api/ingest") or path.startswith("/api/v3/ingest") or path == "/api/v3/agents/register":
        return "ingest"
    if path.endswith("/promotions") or path.endswith("/rollback") or path.endswith("/approve"):
        return "approve"
    return "operate"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def create_key(session: Session, name: str, scopes: list[str]) -> str:
    bad = set(scopes) - set(SCOPES)
    if bad or not scopes:
        raise ValueError(f"scopes must be a non-empty subset of {SCOPES}")
    raw = "atk_" + secrets.token_urlsafe(32)
    session.add(ApiKey(id=new_id(), name=name, key_hash=hash_key(raw), scopes=sorted(set(scopes))))
    return raw


def attributed_actor(request: Request, declared: str, reason: str | None) -> tuple[str, str | None]:
    """Who an approval-type action (promotion, rollback, rejection) is recorded as (M1 PR 3).

    In ``local`` mode the self-declared ``actor`` is kept, as before (one developer on loopback). In ``token`` mode
    the action is attributed to the **authenticated key** (``key:<name>``), never to a client-supplied name: a shared
    key such as the web container's ``web-proxy`` is a service credential, not a user identity. The declared name is
    kept in the reason, explicitly labelled as unauthenticated."""
    auth = getattr(request.state, "auth", None) or {}
    if auth.get("mode") not in ("token", "oidc"):  # oidc: a signed-in user (user:<id>)
        return declared, reason
    principal = str(auth.get("actor") or "key:unknown")[:64]
    note = f"[self-declared actor {declared!r}: not authenticated; recorded principal {principal}]"
    return principal, f"{reason}\n{note}" if reason else note


def _forbid(code: str, message: str, status: int = 403) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _key_principal(request: Request, session_factory: Any, scope: str) -> dict[str, str]:
    header = request.headers.get("authorization", "")
    with session_factory() as s:
        key = s.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(header[7:].strip()), ApiKey.revoked_at.is_(None)))
    if key is None:
        raise _forbid("unauthenticated", "invalid or revoked API key", 401)
    if scope not in key.scopes:
        raise _forbid("forbidden", f"API key lacks the '{scope}' scope")
    return {"mode": "token", "scope": scope, "actor": f"key:{key.name}", "scopes": " ".join(key.scopes),
            "key_name": key.name}


def same_origin_violation(request: Request, public_url: str | None) -> str | None:
    """CSRF / cross-origin check for cookie-authenticated, state-changing requests. Browsers send ``Origin`` on every
    cross-origin and same-origin POST/PUT/PATCH/DELETE; it must equal the deployment's public origin."""
    if request.method.upper() in _SAFE_METHODS:
        return None
    site = (request.headers.get("sec-fetch-site") or "").lower()
    if site in ("cross-site", "same-site"):
        return "cross-site request"
    origin = request.headers.get("origin")
    if not origin:
        return "missing Origin header"
    want = urlparse(public_url or "")
    got = urlparse(origin)
    if (got.scheme, got.hostname, got.port) != (want.scheme, want.hostname, want.port):
        return "foreign Origin"
    return None


def _session_principal(request: Request, session_factory: Any, scope: str) -> dict[str, str]:
    from app.auth.sessions import SESSION_COOKIE, resolve_session

    settings = get_settings()
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise _forbid("unauthenticated", "sign in required (or send an API key)", 401)
    with session_factory() as s:
        resolved = resolve_session(s, settings, token)
        s.commit()
    if resolved is None:
        raise _forbid("unauthenticated", "session expired or revoked; sign in again", 401)
    if resolved.rotated_token:
        request.state.rotated_session_token = resolved.rotated_token  # set as the new cookie by middleware
    violation = same_origin_violation(request, settings.public_url)
    if violation:
        raise _forbid("csrf_rejected", f"request refused: {violation}")
    if scope == "ingest":
        raise _forbid("forbidden", "telemetry ingestion requires an API key, not a user session")
    if scope not in ROLE_SCOPES.get(resolved.role, frozenset()):
        raise _forbid("forbidden", f"role '{resolved.role}' does not allow '{scope}'")
    return {"mode": "oidc", "scope": scope, "actor": f"user:{resolved.user.id}", "role": resolved.role,
            "workspace_id": resolved.workspace_id, "user_email": resolved.user.email or ""}


def authorize(request: Request, session_factory: Any) -> dict[str, str]:
    scope = required_scope(request.method, request.url.path)
    if scope is None:
        return {"mode": "public"}
    mode = get_settings().auth_mode
    host = request.client.host if request.client else ""
    if mode == "local":
        if host not in LOOPBACK:
            raise HTTPException(403, detail={"code": "forbidden", "message":
                                             "local auth mode accepts loopback requests only; use token mode"})
        return {"mode": "local", "scope": scope, "actor": "local-user"}
    header = request.headers.get("authorization", "")
    has_key = header.lower().startswith("bearer ")
    if mode == "token":
        if not has_key:
            raise HTTPException(401, detail={"code": "unauthenticated", "message": "missing bearer API key"})
        return _key_principal(request, session_factory, scope)
    # oidc: machine clients authenticate with API keys, people with a session
    if has_key:
        if request.headers.get(PROXY_MARKER_HEADER) == "web":
            raise _forbid("forbidden", "browser requests through the UI must use a signed-in session, not an API key")
        p = _key_principal(request, session_factory, scope)
        if p["key_name"] == WEB_PROXY_KEY_NAME:
            raise _forbid("forbidden", "the shared development web key is not accepted in oidc mode; sign in")
        if scope == "approve":
            raise _forbid("forbidden", "approvals require a signed-in user in oidc mode")
        return p
    return _session_principal(request, session_factory, scope)
