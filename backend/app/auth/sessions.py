"""Server-side sessions and login attempts (S1.1), stored in PostgreSQL.

* Session tokens are 256-bit random values from ``secrets``; only their SHA-256 is stored.
* Cookies use the ``__Host-`` prefix: Secure, Path=/, no Domain, plus HttpOnly and SameSite=Lax.
* A session ends at its absolute lifetime, after the idle timeout, on logout, or when the user is disabled.
* Sessions rotate periodically (new token; the absolute expiry is kept). The previous token stays valid for a short
  grace window, so concurrent requests already in flight are not logged out.
* A login attempt (state, nonce, PKCE verifier) is bound to the browser by a separate short-lived cookie and is
  consumed on first use, whatever the outcome.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from authlib.common.security import generate_token
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import AuthSession, LoginAttempt, Membership, User

SESSION_COOKIE = "__Host-agenttrace_session"
LOGIN_COOKIE = "__Host-agenttrace_login"
AUTH_COOKIES = (SESSION_COOKIE, LOGIN_COOKIE)
ROTATION_GRACE_S = 30
_TOUCH_EVERY_S = 60


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cookie_options(max_age: int) -> dict[str, object]:
    return {"max_age": max_age, "httponly": True, "secure": True, "samesite": "lax", "path": "/"}


def _now() -> datetime:
    return datetime.now(UTC)


# ---- login attempts --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PendingLogin:
    state: str
    nonce: str
    code_verifier: str
    return_to: str
    max_age: int | None = None  # S1.3a: a re-authentication asks the provider for max_age (0 = authenticate now)
    started_at: datetime | None = None


def start_login(s: Session, settings: Settings, return_to: str, *, max_age: int | None = None) -> tuple[str, PendingLogin]:
    """Returns (browser binding token for the login cookie, pending login)."""
    now = _now()
    s.execute(delete(LoginAttempt).where(LoginAttempt.expires_at < now))
    binding = secrets.token_urlsafe(32)
    p = PendingLogin(state=generate_token(48), nonce=generate_token(48), code_verifier=generate_token(64),
                     return_to=return_to, max_age=max_age, started_at=now)
    s.add(LoginAttempt(binding_hash=token_hash(binding), state=p.state, nonce=p.nonce, code_verifier=p.code_verifier,
                       return_to=return_to, created_at=now, max_age=max_age,
                       expires_at=now + timedelta(seconds=settings.login_attempt_ttl_s)))
    return binding, p


class LoginError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def consume_login(s: Session, binding: str | None, state: str | None) -> PendingLogin:
    """Single use: the attempt is deleted before any check, so a replayed callback always fails."""
    if not binding:
        raise LoginError("login_not_bound", "no login in progress in this browser (missing login cookie)")
    row = s.scalar(select(LoginAttempt).where(LoginAttempt.binding_hash == token_hash(binding)).with_for_update())
    if row is None:
        raise LoginError("login_not_found", "unknown or already used login attempt")
    pending = PendingLogin(row.state, row.nonce, row.code_verifier, row.return_to, row.max_age, row.created_at)
    expired = row.expires_at < _now()
    s.delete(row)
    s.flush()
    if expired:
        raise LoginError("login_expired", "the login attempt expired; start again")
    if not state or not hmac.compare_digest(pending.state, state):
        raise LoginError("state_mismatch", "the state parameter does not match this browser's login attempt")
    return pending


# ---- sessions --------------------------------------------------------------------------------------------------

def create_session(s: Session, settings: Settings, *, user_id: str, workspace_id: str, user_agent: str | None,
                   expires_at: datetime | None = None, family_id: str | None = None,
                   auth_time: datetime | None = None) -> str:
    """A new session token. ``family_id`` is set when rotating; a sign-in starts a new family. ``auth_time`` is the
    provider's authentication time (rotation carries it over: rotating never makes a session "fresh")."""
    token = secrets.token_urlsafe(32)
    now = _now()
    s.add(AuthSession(token_hash=token_hash(token), family_id=family_id or secrets.token_hex(16), user_id=user_id,
                      workspace_id=workspace_id, created_at=now,
                      last_seen_at=now, expires_at=expires_at or now + timedelta(seconds=settings.session_absolute_ttl_s),
                      user_agent=(user_agent or "")[:200] or None, auth_time=auth_time))
    return token


@dataclass(frozen=True)
class ResolvedSession:
    user: User
    role: str
    workspace_id: str
    session_hash: str
    rotated_token: str | None = None  # set when this request rotated the session: send it as the new cookie
    expires_at: datetime | None = None  # S1.3a: absolute expiry
    idle_expires_at: datetime | None = None
    auth_time: datetime | None = None  # the provider's authentication time (None: unknown, never fresh)
    allowed_sources: tuple[str, ...] | None = None  # P4-C: a source-scoped member (None: the whole workspace)


def resolve_session(s: Session, settings: Settings, token: str | None) -> ResolvedSession | None:
    """The session's user and role, or None if the token is unknown, expired, idle, revoked or the user lost access."""
    if not token:
        return None
    now = _now()
    sess = s.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash(token)))
    if sess is None or sess.expires_at <= now:
        return None
    # a token just rotated away stays usable briefly (concurrent requests); never after logout or disable
    in_grace = sess.revoked_reason == "rotated" and sess.revoked_at is not None and \
        now - sess.revoked_at <= timedelta(seconds=ROTATION_GRACE_S)
    if sess.revoked_at is not None and not in_grace:
        return None
    if now - sess.last_seen_at > timedelta(seconds=settings.session_idle_ttl_s):
        return None
    user = s.get(User, sess.user_id)
    if user is None or user.disabled_at is not None:
        return None
    m = s.get(Membership, (sess.user_id, sess.workspace_id))
    if m is None:
        return None
    rotated: str | None = None
    if sess.revoked_at is None and now - sess.created_at > timedelta(seconds=settings.session_rotate_after_s):
        # Rotate exactly once: concurrent requests serialize on the row lock and re-check, so a session never forks
        # into two live tokens. The loser of the race sees "rotated" and uses the grace window instead.
        locked = s.scalar(select(AuthSession).where(AuthSession.token_hash == sess.token_hash).with_for_update()
                          .execution_options(populate_existing=True))
        if locked is not None and locked.revoked_at is None:
            rotated = create_session(s, settings, user_id=locked.user_id, workspace_id=locked.workspace_id,
                                     user_agent=locked.user_agent, expires_at=locked.expires_at,
                                     family_id=locked.family_id, auth_time=locked.auth_time)
            locked.revoked_at, locked.revoked_reason, locked.rotated_to = now, "rotated", token_hash(rotated)
        elif locked is not None and not (locked.revoked_reason == "rotated" and locked.revoked_at is not None
                                         and now - locked.revoked_at <= timedelta(seconds=ROTATION_GRACE_S)):
            return None  # revoked meanwhile (logout / disable)
    elif sess.revoked_at is None and now - sess.last_seen_at > timedelta(seconds=_TOUCH_EVERY_S):
        sess.last_seen_at = now
    seen = sess.last_seen_at if sess.last_seen_at > now - timedelta(seconds=_TOUCH_EVERY_S) else now
    sources = tuple(str(x) for x in m.allowed_sources) if m.allowed_sources is not None and m.role != "admin" else None
    return ResolvedSession(user=user, role=m.role, workspace_id=sess.workspace_id, session_hash=sess.token_hash,
                           rotated_token=rotated, expires_at=sess.expires_at, auth_time=sess.auth_time,
                           allowed_sources=sources,
                           idle_expires_at=min(sess.expires_at, seen + timedelta(seconds=settings.session_idle_ttl_s)))


def is_fresh(auth_time: datetime | None, window_s: int, now: datetime | None = None) -> bool:
    """S1.3a: did the provider authenticate the user within ``window_s``? Unknown is never fresh."""
    if auth_time is None:
        return False
    return (now or _now()) - auth_time <= timedelta(seconds=window_s)


def revoke_session(s: Session, token: str | None, reason: str = "logout") -> bool:
    """Revoke every token of this session's family (the sign-in and all its rotations), including any still in a
    rotation grace window."""
    if not token:
        return False
    row = s.get(AuthSession, token_hash(token))
    if row is None:
        return False
    s.execute(update(AuthSession).where(AuthSession.family_id == row.family_id)
              .where((AuthSession.revoked_at.is_(None)) | (AuthSession.revoked_reason == "rotated"))
              .values(revoked_at=_now(), revoked_reason=reason))
    return True


def revoke_user_sessions(s: Session, user_id: str, reason: str) -> int:
    rows = s.execute(update(AuthSession).where(AuthSession.user_id == user_id)
                     .where((AuthSession.revoked_at.is_(None)) | (AuthSession.revoked_reason == "rotated"))
                     .values(revoked_at=_now(), revoked_reason=reason).returning(AuthSession.token_hash)).all()
    return len(rows)
