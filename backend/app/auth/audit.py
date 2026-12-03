"""S1.3a: the administrative audit log (``admin_audit_events``).

* ``record`` adds an event to the caller's transaction: a change and its audit row commit together or not at all.
* ``record_refusal`` writes a refused attempt in its **own** transaction, after the caller has rolled back, so a refusal
  is durable but nothing the refused operation touched is committed.
* ``details`` is checked before it is stored: secrets, secret hashes and session tokens can never be audited.
* ``record_denial`` bounds flooding by authenticated callers refused at admin endpoints (including cross-site requests
  riding a signed-in browser): every denial is **counted exactly** in ``admin_denial_counts`` per (actor, code,
  10-minute window); the first ``DENIALS_IN_FULL`` per window are also written in full, then one marker event says
  that further ones are only counted. Nothing is dropped: the count is exact and only grows.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import AdminAuditEvent, AdminDenialCount, Workspace

log = logging.getLogger(__name__)

ACTIONS = frozenset({
    "key.created", "key.rotated", "key.revoked",
    "invitation.created", "invitation.revoked", "invitation.accepted",
    "member.role_changed", "user.disabled", "user.enabled",
    "admin.access_denied",  # an authenticated non-admin (or a key) reached an admin endpoint
    "dataset.created", "dataset.version_created",  # E2
    "evaluation.created", "evaluation.finalized", "evaluation.abandoned", "evaluation.upload_refused",  # E3
    "suite.created", "suite.version_published", "evaluation.scored",  # E4
    "gate.created", "gate.version_published", "verdict.decided",  # E5
    "dataset.role_assigned", "diagnosis.requested",  # I1
    "surface.created", "surface.version_published", "proposals.requested", "proposal.approved",
    "proposal.rejected",  # I2
    "experiment.created", "experiment.approved", "experiment.cancelled", "experiment.claimed",
    "experiment.evaluation_attached", "experiment.concluded", "experiment.approve_refused", "experiment.claim_refused",
    "experiment.attach_refused",  # I3
    "loop.started", "loop.cancelled", "loop.stopped", "loop.iteration_started", "loop.experiment_created",
    "loop.start_refused",  # I4
    "validation.created", "validation.cancelled", "release.proposed", "release.approved", "release.rejected",
    "release.approve_refused", "release.reject_refused", "release.recorded", "release.withdrawn",
    "release.rollback_recorded",  # I5
    "member.sources_changed", "member_key.created", "member_key.rotated", "member_key.revoked",
    "member_key.listed",  # P4-C (listed: refusals only)
})
DENIAL_WINDOW_S = 600
DENIALS_IN_FULL = 10
_SECRET_SHAPE = re.compile(r"atk_[A-Za-z0-9_-]{40,}")  # an API key secret (atk_ + token_urlsafe(32))
_FORBIDDEN_KEYS = frozenset({"secret", "key_hash", "token", "token_hash", "password", "session", "cookie",
                             "authorization", "code_verifier", "nonce", "state"})


class AuditDetailsError(ValueError):
    pass


def _check(value: Any, path: str = "details") -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if str(k).lower() in _FORBIDDEN_KEYS:
                raise AuditDetailsError(f"{path}.{k} may not be audited")
            _check(v, f"{path}.{k}")
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            _check(v, f"{path}[{i}]")
    elif isinstance(value, str) and _SECRET_SHAPE.search(value):
        raise AuditDetailsError(f"{path} contains what looks like an API key secret")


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


def record_denial(session_factory: Any, *, actor: str, code: str, message: str, method: str, path: str) -> None:
    """An authenticated caller refused at an admin endpoint. Exact count always; full event for the first
    ``DENIALS_IN_FULL`` per (actor, code, window), then one marker; never raises."""
    from app.db.session import session_scope

    now = datetime.now(UTC)
    window = datetime.fromtimestamp(int(now.timestamp()) // DENIAL_WINDOW_S * DENIAL_WINDOW_S, UTC)
    actor, code, path = actor[:64], code[:48], path[:200]
    try:
        with session_scope(session_factory) as s:
            n = s.scalar(insert(AdminDenialCount)
                         .values(actor=actor, code=code, window_start=window, count=1, first_at=now, last_at=now,
                                 last_path=path)
                         .on_conflict_do_update(index_elements=["actor", "code", "window_start"],
                                                set_={"count": AdminDenialCount.count + 1, "last_at": now,
                                                      "last_path": path})
                         .returning(AdminDenialCount.count))
            n = int(n or 0)
            base = {"code": code, "message": message[:300], "method": method, "path": path,
                    "window_start": window.isoformat(), "window_count": n}
            if n <= DENIALS_IN_FULL:
                record(s, actor=actor, action="admin.access_denied", outcome="refused", details=base)
            elif n == DENIALS_IN_FULL + 1:
                record(s, actor=actor, action="admin.access_denied", outcome="refused",
                       details={**base, "throttled": True,
                                "note": "further denials for this actor and code until the window ends are counted "
                                        "exactly in admin_denial_counts, not written individually"})
    except Exception:
        log.exception("could not record a refused admin access", extra={"code": code})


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
