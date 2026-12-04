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
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings, source_binding_required
from app.core.ids import new_id
from app.db.models import ApiKey

LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}
SCOPES = ("read", "ingest", "operate", "approve", "read_own", "evaluate")
# S1.2 key types and the scopes each may hold (least privilege). "legacy" = created before S1.2 or the Compose
# development key: any scope, no source binding (refused for ingest/read_own wherever binding is required).
KEY_TYPES = ("sdk", "runner", "service", "legacy")
KEY_TYPE_SCOPES: dict[str, frozenset[str]] = {
    "sdk": frozenset({"ingest", "read_own"}),
    # E1: `evaluate` (runner keys only) lets a runner confirm its own identity and bindings before executing
    # anything; later evaluation endpoints (E3) use it too. SDK, service and legacy keys can never hold it.
    "runner": frozenset({"ingest", "read_own", "evaluate"}),
    "service": frozenset({"read", "operate", "approve"}),  # never ingest; approve is refused in oidc mode anyway
    "legacy": frozenset(SCOPES) - {"evaluate"},
}
# The only reads `read_own` allows: one trace, its causal events, its findings (what a runner reads back). Anything
# not owned by the key's sources is answered exactly like a trace that does not exist (404).
READ_OWN_PATHS = (re.compile(r"^/api/traces/[0-9a-f]{32}$"), re.compile(r"^/api/v3/traces/[0-9a-f]{32}/events$"),
                  re.compile(r"^/api/v3/traces/[0-9a-f]{32}/findings$"))
# E2/E3: what a runner key (scope `evaluate`) may read without `read`: datasets and versions bound to its sources and
# agents (the routes answer 404 for anything else, exactly like a dataset that does not exist).
EVALUATE_READ_PATHS = (re.compile(r"^/api/v3/datasets$"), re.compile(r"^/api/v3/datasets/[0-9a-f]{32}$"),
                       re.compile(r"^/api/v3/datasets/[0-9a-f]{32}/versions$"),
                       re.compile(r"^/api/v3/datasets/[0-9a-f]{32}/versions/[0-9]{1,9}$"),
                       re.compile(r"^/api/v3/evaluations$"), re.compile(r"^/api/v3/evaluations/[0-9a-f]{32}$"),
                       re.compile(r"^/api/v3/evaluations/[0-9a-f]{32}/runs$"),
                       re.compile(r"^/api/v3/suites$"), re.compile(r"^/api/v3/suites/[0-9a-f]{32}$"),
                       re.compile(r"^/api/v3/suites/[0-9a-f]{32}/versions(?:/[0-9]{1,9})?$"),
                       re.compile(r"^/api/v3/evaluations/[0-9a-f]{32}/scores(?:/[0-9a-f]{32})?$"),
                       re.compile(r"^/api/v3/gates$"), re.compile(r"^/api/v3/gates/[0-9a-f]{32}$"),
                       re.compile(r"^/api/v3/gates/[0-9a-f]{32}/versions(?:/[0-9]{1,9})?$"),
                       re.compile(r"^/api/v3/verdicts$"), re.compile(r"^/api/v3/verdicts/[0-9a-f]{32}$"),
                       re.compile(r"^/api/v3/verdicts/[0-9a-f]{32}/cases$"),
                       re.compile(r"^/api/v3/improvement-experiments/[0-9a-f]{32}$"),
                       re.compile(r"^/api/v3/improvement-experiments$"),  # I4: filtered to the key's own source
                       re.compile(r"^/api/v3/improvement-loops/[0-9a-f]{32}$"))  # I4: a reduced view (status, ids)
# E4/E5: writes that need `evaluate` (runner keys) but that people and service keys with `operate` may also make:
# computing scores and verdicts from evidence that already exists (never creating evaluations or uploading runs).
OPERATE_ALSO_PATHS = (re.compile(r"^/api/v3/evaluations/[0-9a-f]{32}/scores$"), re.compile(r"^/api/v3/verdicts$"),
                      re.compile(r"^/api/v3/improvement-experiments/[0-9a-f]{32}/conclude$"))
# I3: what a runner does with an approved experiment (claim, keep the lease, attach its evaluation, conclude).
RUNNER_EXPERIMENT_PATH = re.compile(r"^/api/v3/improvement-experiments/[0-9a-f]{32}/(claim|heartbeat|attach|conclude)$")
_LAST_USED_EVERY = timedelta(seconds=60)
# /api/auth/* handle their own authentication (login flow, logout, "who am I").
PUBLIC = {"/api/health", "/api/ready", "/api/auth/login", "/api/auth/callback", "/api/auth/logout", "/api/auth/me"}

# S1.1 roles for signed-in users. "ingest" is machine-only (API keys); approver is deliberately not a superset of
# operator, so running and approving can be separated.
ROLES = ("viewer", "operator", "approver", "admin")
ROLE_SCOPES: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "operator": frozenset({"read", "operate"}),
    "approver": frozenset({"read", "approve"}),
    "admin": frozenset({"read", "operate", "approve", "admin"}),
}
# S1.3a: "admin" (members, invitations, API keys, audit) is held only by the human admin role. It is deliberately not
# in SCOPES, so no API key of any type (including legacy keys) can ever hold it.
WEB_PROXY_KEY_NAME = "web-proxy"  # the shared development credential of the Compose web container (M1 PR 3)
# Set by the UI's server-side proxy on every request it forwards (and stripped from what browsers send). In oidc mode
# a browser request must be authenticated by the user's session, never by an API key the proxy holds.
PROXY_MARKER_HEADER = "x-agenttrace-client"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def required_scope(method: str, path: str) -> str | None:
    if path in PUBLIC:
        return None
    if path == "/api/admin" or path.startswith("/api/admin/"):
        return "admin"  # S1.3a: every method, reads included
    if path == "/api/v3/runner/identity":
        return "evaluate"  # E1: a runner key introspecting itself (never a session, never another key type)
    if (path == "/api/v3/evaluations" or path.startswith("/api/v3/evaluations/")) and method not in ("GET", "HEAD",
                                                                                                     "OPTIONS"):
        return "evaluate"  # E3: only runner keys create evaluations and upload runs (never a person or SDK key)
    if path == "/api/v3/verdicts" and method not in ("GET", "HEAD", "OPTIONS"):
        return "evaluate"  # E5: runner keys (for their own evaluations), or `operate` (OPERATE_ALSO_PATHS)
    if method not in ("GET", "HEAD", "OPTIONS") and RUNNER_EXPERIMENT_PATH.match(path):
        return "evaluate"  # I3: runner keys (their own source and agent); `conclude` also `operate`
    if method in ("GET", "HEAD", "OPTIONS"):
        return "read"
    if path.startswith("/api/ingest") or path.startswith("/api/v3/ingest") or path == "/api/v3/agents/register":
        return "ingest"
    if path.endswith("/promotions") or path.endswith("/rollback") or path.endswith("/approve"):
        return "approve"
    if re.match(r"^/api/v3/(proposals|release-proposals)/[0-9a-f]{32}/reject$", path):
        return "approve"  # I2, I5: a review decision either way (approving is `/approve`, above)
    return "operate"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def create_key(session: Session, name: str, scopes: list[str]) -> str:
    """A legacy (unbound) key: development and tests. Customer keys: ``app.keys create`` (source-bound)."""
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


def _operate_also(scope: str, scopes: set[str], request: Request) -> bool:
    return (scope == "evaluate" and "operate" in scopes and request.method == "POST"
            and any(p.match(request.url.path) for p in OPERATE_ALSO_PATHS))


def _key_principal(request: Request, session_factory: Any, scope: str) -> dict[str, Any]:
    header = request.headers.get("authorization", "")
    now = datetime.now(UTC)
    with session_factory() as s:
        key = s.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(header[7:].strip()), ApiKey.revoked_at.is_(None)))
        if key is None:
            raise _forbid("unauthenticated", "invalid or revoked API key", 401)
        if key.expires_at is not None and key.expires_at <= now:
            raise _forbid("unauthenticated", "API key expired", 401)
        request.state.auth_identity = f"key:{key.name}"[:64]  # for auditing refused admin attempts (S1.3a)
        if key.last_used_at is None or now - key.last_used_at > _LAST_USED_EVERY:
            key.last_used_at = now
            s.commit()
        key_type = key.key_type or "legacy"
        scopes = set(key.scopes) & KEY_TYPE_SCOPES.get(key_type, frozenset())  # a type's ceiling, whatever is stored
        sources = list(key.allowed_sources) if key.allowed_sources is not None else None
        agents = list(key.allowed_agents) if key.allowed_agents is not None else None
        key_id, key_name = key.id, key.name
    read_own_only = evaluate_only = False
    if scope == "admin":
        raise _forbid("forbidden", "administration requires a signed-in administrator; API keys cannot administer")
    if scope not in scopes:
        if scope == "read" and "read_own" in scopes and any(p.match(request.url.path) for p in READ_OWN_PATHS):
            read_own_only = True  # the route checks ownership and answers 404 for anything not owned
        elif scope == "read" and "evaluate" in scopes and any(p.match(request.url.path) for p in EVALUATE_READ_PATHS):
            evaluate_only = True  # the route filters by the key's sources and agents (404 otherwise)
        elif _operate_also(scope, scopes, request):
            pass
        else:
            raise _forbid("forbidden", f"API key lacks the '{scope}' scope")
    if sources is None and (scope == "ingest" or read_own_only or evaluate_only) and source_binding_required(get_settings()):
        raise _forbid("forbidden", "this API key is not bound to any source; create a source-bound key "
                                   "(python -m app.keys create --type sdk --sources ...)")
    return {"mode": "token", "scope": scope, "actor": f"key:{key_name}", "scopes": " ".join(sorted(scopes)),
            "key_name": key_name, "key_id": key_id, "key_type": key_type, "allowed_sources": sources,
            "allowed_agents": agents, "read_own_only": read_own_only,
            "evaluate_only": evaluate_only}


UI_SCOPES = frozenset({"read", "operate", "approve"})  # what the UI can offer; admin is oidc-only


def presented_key_scopes(request: Request, session_factory: Any) -> tuple[str, list[str]] | None:
    """Token mode, for display only (``GET /api/auth/me``): the name and UI-relevant scopes of the bearer key presented
    with this request (the web proxy's key, server-side), or None when it is missing, unknown, revoked or expired.

    It authorizes nothing and has no side effects (``last_used_at`` is not touched): every action is still authorized
    by ``authorize`` on its own request."""
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    with session_factory() as s:
        key = s.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(header[7:].strip()), ApiKey.revoked_at.is_(None)))
        if key is None or (key.expires_at is not None and key.expires_at <= datetime.now(UTC)):
            return None
        held = set(key.scopes) & KEY_TYPE_SCOPES.get(key.key_type or "legacy", frozenset())
        return f"key:{key.name}"[:64], sorted(held & UI_SCOPES)


# Headers that mean a request was relayed (the edge, the UI's API proxy or a tunnel), so its loopback client address
# says nothing about who sent it.
_RELAY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", PROXY_MARKER_HEADER)


def readiness_detail(request: Request, session_factory: Any) -> str:
    """How much ``GET /api/ready`` may reveal to this caller: ``full``, ``member`` or ``public``.

    ``/api/ready`` is public (monitoring needs an answer without credentials), but its full report names the model
    provider, the models installed on the host, the schema revision and worker ids. That goes only to operators:
    ``local`` mode (loopback only), a direct in-container loopback call with no relay header (health checks,
    ``docker compose exec``), a signed-in administrator, or an unbound service/legacy key with ``read``. Signed-in
    members and source-bound keys get booleans only; anyone else gets ``ready`` alone (same status code).

    It authorizes nothing and changes nothing: the session lookup is rolled back, so a polling UI neither extends the
    idle timeout nor rotates the session; ``last_used_at`` of keys is not touched."""
    settings = get_settings()
    host = request.client.host if request.client else ""
    direct = host in LOOPBACK and not any(request.headers.get(h) for h in _RELAY_HEADERS)
    if (settings.auth_mode == "local" and host in LOOPBACK) or direct:
        return "full"
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        if settings.auth_mode == "oidc" and request.headers.get(PROXY_MARKER_HEADER) == "web":
            return "public"  # the UI's proxy must not lend its key to a browser (same rule as ``authorize``)
        with session_factory() as s:
            key = s.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(header[7:].strip()),
                                                ApiKey.revoked_at.is_(None)))
            if key is None or (key.expires_at is not None and key.expires_at <= datetime.now(UTC)):
                return "public"
            key_type = key.key_type or "legacy"
            held = set(key.scopes) & KEY_TYPE_SCOPES.get(key_type, frozenset())
            unbound = key.allowed_sources is None and key_type in ("service", "legacy")
            if settings.auth_mode == "oidc" and key.name == WEB_PROXY_KEY_NAME:
                return "public"
            return "full" if unbound and "read" in held else "member"
    if settings.auth_mode != "oidc":
        return "public"
    from app.auth.sessions import SESSION_COOKIE, resolve_session

    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return "public"
    with session_factory() as s:
        try:
            resolved = resolve_session(s, settings, token)
        finally:
            s.rollback()  # read-only: no idle-timer touch, no rotation
    if resolved is None:
        return "public"
    return "full" if resolved.role == "admin" else "member"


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


def _session_principal(request: Request, session_factory: Any, scope: str) -> dict[str, Any]:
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
    request.state.auth_identity = f"user:{resolved.user.id}"  # for auditing refused admin attempts (S1.3a)
    if resolved.rotated_token:
        request.state.rotated_session_token = resolved.rotated_token  # set as the new cookie by middleware
    violation = same_origin_violation(request, settings.public_url)
    if violation:
        raise _forbid("csrf_rejected", f"request refused: {violation}")
    if scope == "ingest":
        raise _forbid("forbidden", "telemetry ingestion requires an API key, not a user session")
    role_scopes = ROLE_SCOPES.get(resolved.role, frozenset())
    if scope not in role_scopes and not _operate_also(scope, set(role_scopes), request):
        raise _forbid("forbidden", f"role '{resolved.role}' does not allow '{scope}'")
    from app.auth.scope import scope_member

    return scope_member(request, {"mode": "oidc", "scope": scope, "actor": f"user:{resolved.user.id}",
                                  "role": resolved.role, "workspace_id": resolved.workspace_id,
                                  "user_email": resolved.user.email or "", "user_id": resolved.user.id,
                                  "auth_time": resolved.auth_time},
                        resolved.allowed_sources, settings.member_isolation)


def authorize(request: Request, session_factory: Any) -> dict[str, Any]:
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
