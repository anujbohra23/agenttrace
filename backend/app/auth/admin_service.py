"""S1.3a: administration of members, invitations and API keys, shared by the admin API and the CLI.

Every function here enforces its rules itself (the API and the CLI are only transports):

* **Audit:** each successful change adds its audit event to the caller's transaction (they commit together). A refusal
  raises ``AdminRefused``; the caller rolls back and records the refusal in a separate transaction
  (``audit.record_refusal``).
* **Membership changes are serialized** by a per-workspace advisory transaction lock, and inside it the actor must
  still be an active admin. Two admins demoting or disabling each other at the same time therefore cannot leave the
  workspace without an active admin, whichever targets they pick.
* **No self-service escalation:** nobody changes their own role or disables or enables themselves through this
  module; only admins call it (enforced by the API's ``admin`` scope and re-checked here).
* **Fresh authentication:** creating/rotating keys, changing roles, re-enabling users and inviting admins need a
  provider authentication (``auth_time``) within ``admin_reauth_window_s``. The CLI runs with shell access to the
  server, which already implies database access, so it is exempt (and audited as ``cli:<name>``).
* **Keys** go through the S1.2 validation in ``app.keys`` (types, scope ceilings, reserved sources, expiry). A secret
  is returned once, to the caller, and never audited, listed or logged.
"""

from __future__ import annotations

import getpass
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import keys as key_admin
from app.auth import audit
from app.auth.sessions import is_fresh, revoke_user_sessions
from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import ApiKey, Invitation, Membership, User, Workspace

ROLES = ("viewer", "operator", "approver", "admin")
REAUTH_URL = "/api/auth/login?reauth=1"
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")


class AdminRefused(Exception):
    def __init__(self, code: str, message: str, *, action: str, status: int = 409, target_type: str | None = None,
                 target_id: str | None = None, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.action, self.status = code, message, action, status
        self.target_type, self.target_id, self.details = target_type, target_id, details or {}


@dataclass(frozen=True)
class Actor:
    name: str  # user:<id> | cli:<os user>
    user_id: str | None = None  # a signed-in admin: enables self-protection and the live admin re-check
    auth_time: datetime | None = None
    cli: bool = False

    @classmethod
    def for_cli(cls, name: str | None = None) -> Actor:
        try:
            who = name or getpass.getuser()
        except Exception:  # no login name (some containers)
            who = "unknown"
        return cls(name=f"cli:{who}"[:64], cli=True)


@dataclass
class KeyResult:
    key: dict[str, Any]
    secret: str = field(repr=False)  # shown once by the caller; never stored, audited or logged


# ---- helpers ---------------------------------------------------------------------------------------------------

def _workspace(s: Session, action: str) -> str:
    ws = s.scalar(select(Workspace.id).order_by(Workspace.created_at).limit(1))
    if ws is None:
        raise AdminRefused("not_bootstrapped", "no workspace exists; run python -m app.admin bootstrap",
                           action=action, status=503)
    return ws


def lock_memberships(s: Session, ws: str) -> None:
    """Serializes every membership change in this workspace until the transaction ends."""
    s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"agenttrace.memberships:{ws}"})


def _active_admins(s: Session, ws: str) -> set[str]:
    rows = s.scalars(select(Membership.user_id).join(User, User.id == Membership.user_id)
                     .where(Membership.workspace_id == ws, Membership.role == "admin", User.disabled_at.is_(None)))
    return set(rows)


def _require_live_admin(s: Session, actor: Actor, ws: str, action: str) -> None:
    """Inside the lock: the actor's admin role is re-read (it may have been removed since the request began)."""
    if actor.cli:
        return
    if actor.user_id is None or actor.user_id not in _active_admins(s, ws):
        raise AdminRefused("actor_not_admin", "you are no longer an active administrator", action=action, status=403)


def _authorize(s: Session, actor: Actor, action: str) -> str:
    """Every privileged mutation: take the membership lock, then re-read the actor as an active admin. A demotion or
    disable of this admin either committed before (and is seen here: refused) or waits until this change commits;
    a just-demoted admin can therefore never complete a privileged change afterwards."""
    ws = _workspace(s, action)
    lock_memberships(s, ws)
    _require_live_admin(s, actor, ws, action)
    return ws


def require_fresh(actor: Actor, action: str, *, target_type: str | None = None, target_id: str | None = None) -> None:
    if actor.cli:
        return
    window = get_settings().admin_reauth_window_s
    if not is_fresh(actor.auth_time, window):
        raise AdminRefused("reauth_required", f"sign in again to do this (an authentication within the last "
                                              f"{window // 60} minutes is required)", action=action, status=403,
                           target_type=target_type, target_id=target_id,
                           details={"reauth_url": REAUTH_URL, "reauth_window_s": window})


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


# ---- members ---------------------------------------------------------------------------------------------------

def member_json(m: Membership, u: User) -> dict[str, Any]:
    return {"user_id": u.id, "email": u.email, "name": u.name, "role": m.role, "disabled": u.disabled_at is not None,
            "disabled_at": u.disabled_at, "disabled_by": u.disabled_by, "last_login_at": u.last_login_at,
            "member_since": m.created_at, "added_by": m.created_by, "role_updated_at": m.updated_at,
            "role_updated_by": m.updated_by,
            "sources": m.allowed_sources if m.role != "admin" else None}  # P4-C (None: the whole workspace)


def list_members(s: Session) -> list[dict[str, Any]]:
    ws = s.scalar(select(Workspace.id).order_by(Workspace.created_at).limit(1))
    if ws is None:
        return []
    rows = s.execute(select(Membership, User).join(User, User.id == Membership.user_id)
                     .where(Membership.workspace_id == ws).order_by(User.email, User.id))
    return [member_json(m, u) for m, u in rows]


def change_role(s: Session, actor: Actor, *, user_id: str, role: str, expected_role: str | None) -> dict[str, Any]:
    act = "member.role_changed"
    if role not in ROLES:
        raise AdminRefused("invalid_role", f"role must be one of {', '.join(ROLES)}", action=act, status=422,
                           target_type="user", target_id=user_id)
    require_fresh(actor, act, target_type="user", target_id=user_id)
    ws = _authorize(s, actor, act)
    if actor.user_id == user_id:
        raise AdminRefused("self_change", "you cannot change your own role", action=act, status=403,
                           target_type="user", target_id=user_id)
    m = s.get(Membership, (user_id, ws), populate_existing=True)
    u = s.get(User, user_id)
    if m is None or u is None:
        raise AdminRefused("not_found", "no such member", action=act, status=404, target_type="user", target_id=user_id)
    if expected_role is not None and m.role != expected_role:
        raise AdminRefused("stale_role", f"the member's role changed meanwhile (now {m.role!r}); reload and retry",
                           action=act, target_type="user", target_id=user_id, details={"current_role": m.role})
    if m.role == role:
        return member_json(m, u)
    if m.role == "admin" and u.disabled_at is None and not (_active_admins(s, ws) - {user_id}):
        raise AdminRefused("last_admin", "this is the last active administrator", action=act,
                           target_type="user", target_id=user_id)
    before = m.role
    m.role, m.updated_at, m.updated_by = role, datetime.now(UTC), actor.name
    audit.record(s, actor=actor.name, action=act, target_type="user", target_id=user_id, workspace=ws,
                 details={"from": before, "to": role, "email": u.email})
    return member_json(m, u)


def _set_disabled(s: Session, actor: Actor, *, user_id: str, disable: bool) -> dict[str, Any]:
    act = "user.disabled" if disable else "user.enabled"
    if not disable:
        require_fresh(actor, act, target_type="user", target_id=user_id)  # re-enabling restores access
    ws = _authorize(s, actor, act)
    if actor.user_id == user_id:
        raise AdminRefused("self_change", f"you cannot {'disable' if disable else 'enable'} yourself", action=act,
                           status=403, target_type="user", target_id=user_id)
    u = s.get(User, user_id, populate_existing=True)
    if u is None:
        raise AdminRefused("not_found", "no such user", action=act, status=404, target_type="user", target_id=user_id)
    m = s.get(Membership, (user_id, ws))
    out = {"user_id": u.id, "email": u.email, "disabled": u.disabled_at is not None, "sessions_revoked": 0}
    if (u.disabled_at is not None) == disable:
        return out  # already in that state: nothing changes, nothing is audited
    if disable:
        if m is not None and m.role == "admin" and not (_active_admins(s, ws) - {user_id}):
            raise AdminRefused("last_admin", "this is the last active administrator", action=act,
                               target_type="user", target_id=user_id)
        u.disabled_at, u.disabled_by = datetime.now(UTC), actor.name
        out["sessions_revoked"] = revoke_user_sessions(s, u.id, "user_disabled")  # same transaction
    else:
        u.disabled_at, u.disabled_by = None, None
    out["disabled"] = disable
    audit.record(s, actor=actor.name, action=act, target_type="user", target_id=user_id, workspace=ws,
                 details={"email": u.email, "role": m.role if m else None,
                          **({"sessions_revoked": out["sessions_revoked"]} if disable else {})})
    return out


def disable_user(s: Session, actor: Actor, *, user_id: str) -> dict[str, Any]:
    return _set_disabled(s, actor, user_id=user_id, disable=True)


def enable_user(s: Session, actor: Actor, *, user_id: str) -> dict[str, Any]:
    return _set_disabled(s, actor, user_id=user_id, disable=False)


# ---- invitations -----------------------------------------------------------------------------------------------

def invitation_state(inv: Invitation, now: datetime | None = None) -> str:
    if inv.accepted_at is not None:
        return "accepted"
    if inv.revoked_at is not None:
        return "revoked"
    return "expired" if inv.expires_at <= (now or datetime.now(UTC)) else "pending"


def invitation_json(inv: Invitation) -> dict[str, Any]:
    return {"id": inv.id, "email": inv.email, "role": inv.role, "state": invitation_state(inv),
            "created_by": inv.created_by, "created_at": inv.created_at, "expires_at": inv.expires_at,
            "accepted_by": inv.accepted_by, "accepted_at": inv.accepted_at, "revoked_at": inv.revoked_at,
            "revoked_by": inv.revoked_by, "sources": inv.allowed_sources}


def list_invitations(s: Session) -> list[dict[str, Any]]:
    return [invitation_json(i) for i in s.scalars(select(Invitation).order_by(Invitation.created_at.desc()))]


def member_sources_for(role: str, sources: list[str] | None, action: str) -> list[str] | None:
    """P4-C: validate the sources a (non-admin) member is limited to. Admins are never scoped; with member isolation
    "source" every other role must have at least one source (fail closed, never the whole workspace)."""
    if role == "admin":
        if sources:
            raise AdminRefused("admin_not_scoped", "administrators see the whole workspace; do not assign sources",
                               action=action, status=422)
        return None
    if sources is None or not sources:
        if get_settings().member_isolation == "source":
            raise AdminRefused("sources_required", "member isolation is 'source': assign one or more sources "
                                                   "(for example --sources pilot-alice)", action=action, status=422)
        return None
    if any(str(x).lower().startswith("atk_") for x in sources):
        raise AdminRefused("invalid_sources", "source names may not start with 'atk_'", action=action, status=422)
    try:
        return key_admin._check_names("source", list(sources))
    except ValueError as exc:
        raise AdminRefused("invalid_sources", str(exc), action=action, status=422) from exc


def set_member_sources(s: Session, actor: Actor, *, user_id: str, sources: list[str]) -> dict[str, Any]:
    """Replace a non-admin member's sources. Widening grants access to more records, so it needs a recent sign-in."""
    act = "member.sources_changed"
    require_fresh(actor, act, target_type="user", target_id=user_id)
    ws = _authorize(s, actor, act)
    m = s.get(Membership, (user_id, ws), populate_existing=True)
    u = s.get(User, user_id)
    if m is None or u is None:
        raise AdminRefused("not_found", "no such member", action=act, status=404, target_type="user", target_id=user_id)
    new = member_sources_for(m.role, sources, act)
    if new is None:
        raise AdminRefused("sources_required", "assign one or more sources", action=act, status=422,
                           target_type="user", target_id=user_id)
    before = m.allowed_sources
    if before == new:
        return member_json(m, u)
    m.allowed_sources, m.updated_at, m.updated_by = new, datetime.now(UTC), actor.name
    audit.record(s, actor=actor.name, action=act, target_type="user", target_id=user_id, workspace=ws,
                 details={"from": before, "to": new, "email": u.email})
    return member_json(m, u)


def create_invitation(s: Session, actor: Actor, *, email: str, role: str, days: int = 7,
                      confirm_admin: bool = False, sources: list[str] | None = None) -> dict[str, Any]:
    act = "invitation.created"
    email = (email or "").strip().lower()
    if role not in ROLES:
        raise AdminRefused("invalid_role", f"role must be one of {', '.join(ROLES)}", action=act, status=422)
    scoped = member_sources_for(role, sources, act)
    if not _EMAIL.match(email) or len(email) > 320:
        raise AdminRefused("invalid_email", "invalid email address", action=act, status=422)
    if not 1 <= days <= 30:
        raise AdminRefused("invalid_days", "an invitation is valid for 1 to 30 days", action=act, status=422)
    if role == "admin":
        if not confirm_admin:
            raise AdminRefused("confirmation_required", "inviting an administrator must be confirmed explicitly "
                                                        "(confirm_admin: true)", action=act, status=422,
                               details={"role": role})
        require_fresh(actor, act)
    ws = _authorize(s, actor, act)
    member = s.scalar(select(User.id).join(Membership, Membership.user_id == User.id)
                      .where(Membership.workspace_id == ws, func.lower(User.email) == email))
    if member is not None:
        raise AdminRefused("already_member", "this email already belongs to a member; change their role instead",
                           action=act, target_type="user", target_id=member)
    now = datetime.now(UTC)
    for old in s.scalars(select(Invitation).where(Invitation.workspace_id == ws, Invitation.email == email,
                                                  Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None),
                                                  Invitation.expires_at > now).with_for_update()):
        old.revoked_at, old.revoked_by = now, actor.name  # one pending invitation per email: the new one replaces it
        audit.record(s, actor=actor.name, action="invitation.revoked", target_type="invitation", target_id=old.id,
                     workspace=ws, details={"email": email, "role": old.role, "reason": "superseded"})
    inv = Invitation(id=new_id(), workspace_id=ws, email=email, role=role, created_by=actor.name, created_at=now,
                     expires_at=now + timedelta(days=days), allowed_sources=scoped)
    s.add(inv)
    s.flush()
    audit.record(s, actor=actor.name, action=act, target_type="invitation", target_id=inv.id, workspace=ws,
                 details={"email": email, "role": role, "expires_at": _iso(inv.expires_at),
                          **({"sources": scoped} if scoped else {}),
                          **({"admin_confirmed": True} if role == "admin" else {})})
    return invitation_json(inv)


def revoke_invitation(s: Session, actor: Actor, *, invitation_id: str) -> dict[str, Any]:
    act = "invitation.revoked"
    ws = _authorize(s, actor, act)
    inv = s.get(Invitation, invitation_id, with_for_update=True)
    if inv is None:
        raise AdminRefused("not_found", "no such invitation", action=act, status=404, target_type="invitation",
                           target_id=invitation_id)
    state = invitation_state(inv)
    if state != "pending":
        raise AdminRefused("not_pending", f"the invitation is {state}", action=act, target_type="invitation",
                           target_id=invitation_id)
    inv.revoked_at, inv.revoked_by = datetime.now(UTC), actor.name
    audit.record(s, actor=actor.name, action=act, target_type="invitation", target_id=inv.id, workspace=ws,
                 details={"email": inv.email, "role": inv.role, "reason": "revoked"})
    return invitation_json(inv)


# ---- API keys --------------------------------------------------------------------------------------------------

def key_json(k: ApiKey) -> dict[str, Any]:
    """Everything an administrator needs to see about a key, and never its secret or hash."""
    now = datetime.now(UTC)
    state = "revoked" if k.revoked_at else ("expired" if k.expires_at and k.expires_at <= now else "active")
    return {"id": k.id, "name": k.name, "prefix": k.key_prefix, "type": k.key_type or "legacy",
            "scopes": sorted(k.scopes), "sources": k.allowed_sources, "agents": k.allowed_agents,
            "bound": k.allowed_sources is not None, "expires_at": k.expires_at,
            "non_expiring": k.expires_at is None, "expiry_override": k.expiry_override,
            "last_used_at": k.last_used_at, "created_by": k.created_by, "created_at": k.created_at,
            "rotated_from": k.rotated_from, "revoked_at": k.revoked_at, "state": state}


def _key_audit(k: ApiKey) -> dict[str, Any]:
    return {"name": k.name, "prefix": k.key_prefix, "type": k.key_type, "scopes": sorted(k.scopes),
            "sources": k.allowed_sources, "agents": k.allowed_agents, "expires_at": _iso(k.expires_at),
            "non_expiring": k.expires_at is None, "expiry_override": k.expiry_override}


def list_keys(s: Session) -> list[dict[str, Any]]:
    return [key_json(k) for k in s.scalars(select(ApiKey).order_by(ApiKey.created_at.desc()))]


def create_api_key(s: Session, actor: Actor, *, name: str, key_type: str, sources: list[str],
                   agents: list[str] | None = None, scopes: list[str] | None = None, expires_days: int | None = None,
                   no_expiry_reason: str | None = None) -> KeyResult:
    act = "key.created"
    require_fresh(actor, act)
    if not actor.cli:  # (a token-mode CLI has no workspace; its access is shell access)
        _authorize(s, actor, act)
    if get_settings().auth_mode == "oidc" and "approve" in (scopes or []):
        raise AdminRefused("keys_cannot_approve", "in oidc mode approvals require a signed-in approver; an API key "
                                                  "can never approve", action=act, status=422)
    if any(str(n).lower().startswith("atk_") for n in [name, *sources, *(agents or [])]):
        raise AdminRefused("invalid_key", "names may not start with 'atk_' (reserved for key secrets)", action=act,
                           status=422)
    if expires_days is not None and not 1 <= expires_days <= 3650:
        raise AdminRefused("invalid_key", "expires_days must be between 1 and 3650", action=act, status=422)
    try:
        ck = key_admin.create_key(s, name=name, key_type=key_type, sources=sources, agents=agents, scopes=scopes,
                                  expires_days=expires_days, no_expiry_reason=no_expiry_reason,
                                  created_by=actor.name)
    except ValueError as exc:
        raise AdminRefused("invalid_key", str(exc), action=act, status=422) from exc
    audit.record(s, actor=actor.name, action=act, target_type="api_key", target_id=ck.key.id, details=_key_audit(ck.key))
    return KeyResult(key_json(ck.key), ck.secret)


def _get_key(s: Session, key_id: str, act: str) -> ApiKey:
    k = s.get(ApiKey, key_id, with_for_update=True, populate_existing=True)
    if k is None:
        raise AdminRefused("not_found", "no such API key", action=act, status=404, target_type="api_key",
                           target_id=key_id)
    return k


def rotate_api_key(s: Session, actor: Actor, *, key_id: str, grace_hours: float = 24) -> KeyResult:
    act = "key.rotated"
    require_fresh(actor, act, target_type="api_key", target_id=key_id)
    if not actor.cli:  # (a token-mode CLI has no workspace; its access is shell access)
        _authorize(s, actor, act)
    if not 0 <= grace_hours <= 168:
        raise AdminRefused("invalid_grace", "grace_hours must be between 0 and 168", action=act, status=422,
                           target_type="api_key", target_id=key_id)
    old = _get_key(s, key_id, act)
    if old.revoked_at is not None or (old.expires_at is not None and old.expires_at <= datetime.now(UTC)):
        raise AdminRefused("not_active", "only an active key can be rotated", action=act, target_type="api_key",
                           target_id=key_id)
    try:
        ck = key_admin.rotate_key(s, old.id, grace_hours=grace_hours, created_by=actor.name)
    except ValueError as exc:
        raise AdminRefused("invalid_key", str(exc), action=act, status=422, target_type="api_key",
                           target_id=key_id) from exc
    audit.record(s, actor=actor.name, action=act, target_type="api_key", target_id=old.id,
                 details={**_key_audit(ck.key), "new_key_id": ck.key.id, "grace_hours": grace_hours,
                          "old_key_expires_at": _iso(old.expires_at)})
    return KeyResult(key_json(ck.key), ck.secret)


def revoke_api_key(s: Session, actor: Actor, *, key_id: str) -> dict[str, Any]:
    act = "key.revoked"
    if not actor.cli:  # (a token-mode CLI has no workspace; its access is shell access)
        _authorize(s, actor, act)
    k = _get_key(s, key_id, act)
    if k.revoked_at is not None:
        raise AdminRefused("already_revoked", "the key is already revoked", action=act, target_type="api_key",
                           target_id=key_id)
    k.revoked_at = datetime.now(UTC)
    audit.record(s, actor=actor.name, action=act, target_type="api_key", target_id=k.id, details=_key_audit(k))
    return key_json(k)


# ---- read-only helpers for the admin API ------------------------------------------------------------------------

def known_sources(s: Session) -> list[dict[str, Any]]:
    """Sources seen in traces or bound to keys (to help choose bindings). Reserved server sources are excluded."""
    from app.db.models import Trace
    from app.v3.ingest import is_reserved_source

    counts: dict[str, int] = {src: int(n) for src, n in s.execute(
        select(Trace.source, func.count()).where(Trace.source.is_not(None)).group_by(Trace.source)).tuples()
        if src is not None}
    bound: dict[str, int] = {}
    for srcs in s.scalars(select(ApiKey.allowed_sources).where(ApiKey.allowed_sources.is_not(None),
                                                               ApiKey.revoked_at.is_(None))):
        for src in srcs or []:
            bound[src] = bound.get(src, 0) + 1
    names = sorted(n for n in set(counts) | set(bound) if not is_reserved_source(n))
    return [{"source": n, "traces": counts.get(n, 0), "active_keys": bound.get(n, 0)} for n in names]
