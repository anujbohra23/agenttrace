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

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import ApiKey

LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}
SCOPES = ("read", "ingest", "operate", "approve")
PUBLIC = {"/api/health", "/api/ready"}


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
    if auth.get("mode") != "token":
        return declared, reason
    principal = str(auth.get("actor") or "key:unknown")[:64]
    note = f"[self-declared actor {declared!r}: not authenticated; recorded principal {principal}]"
    return principal, f"{reason}\n{note}" if reason else note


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
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, detail={"code": "unauthenticated", "message": "missing bearer API key"})
    with session_factory() as s:
        key = s.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(header[7:].strip()), ApiKey.revoked_at.is_(None)))
    if key is None:
        raise HTTPException(401, detail={"code": "unauthenticated", "message": "invalid or revoked API key"})
    if scope not in key.scopes:
        raise HTTPException(403, detail={"code": "forbidden", "message": f"API key lacks the '{scope}' scope"})
    return {"mode": "token", "scope": scope, "actor": f"key:{key.name}", "scopes": " ".join(key.scopes)}
