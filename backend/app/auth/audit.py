"""S1.3a: the administrative audit log (``admin_audit_events``).

* ``record`` adds an event to the caller's transaction: a change and its audit row commit together or not at all.
* ``record_refusal`` writes a refused attempt in its **own** transaction, after the caller has rolled back, so a refusal
  is durable but nothing the refused operation touched is committed.
* ``details`` is checked before it is stored: secrets, secret hashes and session tokens can never be audited.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import AdminAuditEvent, Workspace

log = logging.getLogger(__name__)

ACTIONS = frozenset({
    "key.created", "key.rotated", "key.revoked",
    "invitation.created", "invitation.revoked", "invitation.accepted",
    "member.role_changed", "user.disabled", "user.enabled",
    "admin.access_denied",  # an authenticated non-admin (or a key) reached an admin endpoint
})
_FORBIDDEN_KEYS = frozenset({"secret", "key_hash", "token", "token_hash", "password", "session", "cookie",
                             "authorization", "code_verifier", "nonce", "state"})


class AuditDetailsError(ValueError):
    pass


def _check(details: dict[str, Any], path: str = "details") -> None:
    for k, v in details.items():
        if str(k).lower() in _FORBIDDEN_KEYS:
            raise AuditDetailsError(f"{path}.{k} may not be audited")
        if isinstance(v, str) and v.startswith("atk_") and len(v) > 16:
            raise AuditDetailsError(f"{path}.{k} looks like an API key secret")
        if isinstance(v, dict):
            _check(v, f"{path}.{k}")


def workspace_id(s: Session) -> str | None:
    return s.scalar(select(Workspace.id).order_by(Workspace.created_at).limit(1))


def record(s: Session, *, actor: str, action: str, target_type: str | None = None, target_id: str | None = None,
           details: dict[str, Any] | None = None, outcome: str = "ok", workspace: str | None = None) -> AdminAuditEvent:
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action {action!r}")
    if outcome not in ("ok", "refused"):
        raise ValueError("outcome must be ok or refused")
    d = dict(details or {})
    _check(d)
    ev = AdminAuditEvent(id=new_id(), workspace_id=workspace or workspace_id(s), actor=actor[:64], action=action,
                         outcome=outcome, target_type=target_type, target_id=(target_id or None) and target_id[:64],
                         details=d)
    s.add(ev)
    s.flush()
    return ev


def record_refusal(session_factory: Any, *, actor: str, action: str, code: str, message: str,
                   target_type: str | None = None, target_id: str | None = None,
                   details: dict[str, Any] | None = None) -> None:
    """Durable refusal in a separate transaction. Never raises: a failure to audit a refusal must not turn the refusal
    into something else (it is logged instead)."""
    from app.db.session import session_scope

    try:
        with session_scope(session_factory) as s:
            record(s, actor=actor, action=action, target_type=target_type, target_id=target_id, outcome="refused",
                   details={**(details or {}), "code": code, "message": message[:300]})
    except Exception:
        log.exception("could not audit a refused administrative operation", extra={"action": action, "code": code})
