"""P4-C: SDK and runner keys that a source-scoped member manages for their own sources.

Administrators assign sources (never members). Within them, a member with ``operate`` may create, rotate and revoke
``sdk`` and ``runner`` keys, so a pilot developer can connect an agent without asking an administrator for a secret.

Rules (all enforced here; the route only maps errors):

* only source-scoped members (``member_sources`` in the principal), never admins or keys (admins use /api/admin/keys);
* key types ``sdk`` and ``runner`` only; never ``service``; scopes are the type defaults (never ``approve``);
* the key's sources: a non-empty subset of the member's sources; a key listed, rotated or revoked here must have
  *all* its sources inside the member's sources;
* keys always expire (1 to 90 days, default 30); never a non-expiring key;
* creating and rotating need a recent sign-in (the same re-authentication window as administration), revoking does
  not (revoking only removes access);
* every change is written to the administrative audit log; the secret is returned once and never stored or logged.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import keys as key_admin
from app.auth import audit
from app.auth.admin_service import Actor, AdminRefused, KeyResult, _key_audit, key_json, require_fresh
from app.db.models import ApiKey

MAX_DAYS = 90
DEFAULT_DAYS = 30


def _sources(auth: dict[str, Any], action: str) -> list[str]:
    ms = auth.get("member_sources")
    if ms is None:
        raise AdminRefused("not_a_scoped_member", "these keys are managed by members limited to their own sources; "
                                                  "administrators use Administration → API keys", action=action,
                           status=403)
    return list(ms)


def _owned(k: ApiKey, sources: list[str]) -> bool:
    return k.key_type in ("sdk", "runner") and bool(k.allowed_sources) and set(k.allowed_sources or ()) <= set(sources)


def list_keys(s: Session, auth: dict[str, Any]) -> list[dict[str, Any]]:
    sources = _sources(auth, "member_key.listed")
    rows = s.scalars(select(ApiKey).where(ApiKey.key_type.in_(["sdk", "runner"])).order_by(ApiKey.created_at.desc()))
    return [key_json(k) for k in rows if _owned(k, sources)]


def create(s: Session, auth: dict[str, Any], actor: Actor, *, name: str, key_type: str, sources: list[str],
           agents: list[str] | None, expires_days: int | None) -> KeyResult:
    act = "member_key.created"
    mine = _sources(auth, act)
    if key_type not in ("sdk", "runner"):
        raise AdminRefused("invalid_key", "members create sdk or runner keys only", action=act, status=422)
    if not sources or not set(sources) <= set(mine):
        raise AdminRefused("source_not_assigned", "a key must name one or more of your assigned sources", action=act,
                           status=403, details={"assigned": mine})
    days = DEFAULT_DAYS if expires_days is None else expires_days
    if not 1 <= days <= MAX_DAYS:
        raise AdminRefused("invalid_key", f"expires_days must be between 1 and {MAX_DAYS}", action=act, status=422)
    if any(str(n).lower().startswith("atk_") for n in [name, *sources, *(agents or [])]):
        raise AdminRefused("invalid_key", "names may not start with 'atk_' (reserved for key secrets)", action=act,
                           status=422)
    require_fresh(actor, act)
    try:
        ck = key_admin.create_key(s, name=name, key_type=key_type, sources=sources, agents=agents,
                                  expires_days=days, created_by=actor.name)
    except ValueError as exc:
        raise AdminRefused("invalid_key", str(exc), action=act, status=422) from exc
    audit.record(s, actor=actor.name, action=act, target_type="api_key", target_id=ck.key.id, details=_key_audit(ck.key))
    return KeyResult(key_json(ck.key), ck.secret)


def _get(s: Session, auth: dict[str, Any], key_id: str, act: str) -> ApiKey:
    mine = _sources(auth, act)
    k = s.get(ApiKey, key_id, with_for_update=True, populate_existing=True)
    if k is None or not _owned(k, mine):  # another source's key is answered like a missing one
        raise AdminRefused("not_found", "no such API key", action=act, status=404, target_type="api_key",
                           target_id=key_id)
    return k


def rotate(s: Session, auth: dict[str, Any], actor: Actor, *, key_id: str, grace_hours: float = 24) -> KeyResult:
    act = "member_key.rotated"
    old = _get(s, auth, key_id, act)
    if not 0 <= grace_hours <= 168:
        raise AdminRefused("invalid_grace", "grace_hours must be between 0 and 168", action=act, status=422)
    if old.revoked_at is not None or (old.expires_at is not None and old.expires_at <= datetime.now(UTC)):
        raise AdminRefused("not_active", "only an active key can be rotated", action=act, target_type="api_key",
                           target_id=key_id)
    require_fresh(actor, act, target_type="api_key", target_id=key_id)
    ck = key_admin.rotate_key(s, old.id, grace_hours=grace_hours, created_by=actor.name)
    audit.record(s, actor=actor.name, action=act, target_type="api_key", target_id=old.id,
                 details={**_key_audit(ck.key), "new_key_id": ck.key.id, "grace_hours": grace_hours})
    return KeyResult(key_json(ck.key), ck.secret)


def revoke(s: Session, auth: dict[str, Any], actor: Actor, *, key_id: str) -> dict[str, Any]:
    act = "member_key.revoked"
    k = _get(s, auth, key_id, act)
    if k.revoked_at is not None:
        raise AdminRefused("already_revoked", "the key is already revoked", action=act, target_type="api_key",
                           target_id=key_id)
    k.revoked_at = datetime.now(UTC)
    audit.record(s, actor=actor.name, action=act, target_type="api_key", target_id=k.id, details=_key_audit(k))
    return key_json(k)
