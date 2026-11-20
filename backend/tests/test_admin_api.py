"""S1.3a administration API: adversarial tests.

Unauthorized users and machine keys, CSRF, fresh authentication (OIDC auth_time), self-protection, the last active
admin under concurrency, session revocation on disable, API key secret leakage, and audit consistency (atomic with
the change; durable for refusals; append-only). The provider is the S1.1 fake (real PKCE, RS256, JWKS).
"""

# ruff: noqa: F811  (the S1.1 fixtures imported below are used as test parameters)
from __future__ import annotations

import contextlib
import logging
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app import admin
from app import keys as key_admin
from app.auth import admin_service as svc
from app.auth import audit
from app.core.config import get_settings
from app.db.models import AdminAuditEvent, AdminDenialCount, ApiKey, AuthSession, Invitation, Membership, User
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import create_key as create_legacy_key
from tests.test_auth_oidc import PUBLIC, SAME_ORIGIN, idp, sign_in, workspace  # noqa: F401  (fixtures)

pytestmark = pytest.mark.db
ADMIN_ROUTES = [("GET", "/api/admin/members"), ("GET", "/api/admin/invitations"), ("GET", "/api/admin/keys"),
                ("GET", "/api/admin/sources"), ("GET", "/api/admin/audit"),
                ("PATCH", "/api/admin/members/u1"), ("POST", "/api/admin/members/u1/disable"),
                ("POST", "/api/admin/members/u1/enable"), ("POST", "/api/admin/invitations"),
                ("POST", "/api/admin/invitations/i1/revoke"), ("POST", "/api/admin/keys"),
                ("POST", "/api/admin/keys/k1/rotate"), ("POST", "/api/admin/keys/k1/revoke")]


@pytest.fixture
def people(idp, workspace, factory, migrated):
    """people(email, role) -> a TestClient signed in as that person (invited through the audited CLI path)."""
    stack = contextlib.ExitStack()

    def make(email: str, role: str, *, invite: bool = True, **claims: Any) -> TestClient:
        if invite:
            with session_scope(factory) as s:
                admin.invite(s, email=email, role=role)
        c = stack.enter_context(TestClient(create_app(start_worker=False, warm=False, database_url=migrated),
                                           base_url=PUBLIC))
        cb, _ = sign_in(c, idp, sub=f"sub-{email}", email=email, **claims)
        assert cb.status_code == 302, cb.text
        return c
    with stack:
        yield make


def uid(factory, email: str) -> str:
    with session_scope(factory) as s:
        return s.scalar(select(User.id).where(User.email == email))  # type: ignore[return-value]


def call(c: TestClient, method: str, path: str, json: Any = None, headers: dict[str, str] | None = None):
    h = dict(SAME_ORIGIN) if headers is None else headers
    if method == "GET":
        return c.get(path, headers=h)
    return c.request(method, path, json=json if json is not None else {}, headers=h)


def events(factory, **where: Any) -> list[AdminAuditEvent]:
    with session_scope(factory) as s:
        q = select(AdminAuditEvent)
        for k, v in where.items():
            q = q.where(getattr(AdminAuditEvent, k) == v)
        return list(s.scalars(q.order_by(AdminAuditEvent.at)))


def make_stale(factory, email: str, minutes: int = 20) -> None:
    with session_scope(factory) as s:
        s.execute(update(AuthSession).where(AuthSession.user_id == uid(factory, email))
                  .values(auth_time=datetime.now(UTC) - timedelta(minutes=minutes)))


def role_of(factory, email: str) -> str | None:
    with session_scope(factory) as s:
        return s.scalar(select(Membership.role).where(Membership.user_id == uid(factory, email)))


# ---- 1. unauthorized users and machine keys -----------------------------------------------------------------------

@pytest.mark.parametrize("role", ["viewer", "operator", "approver"])
def test_non_admin_users_are_refused_everywhere_and_audited(people, factory, role) -> None:
    c = people(f"{role}@example.com", role)
    for method, path in ADMIN_ROUTES:
        r = call(c, method, path)
        assert r.status_code == 403, (method, path, r.text)
    denied = events(factory, action="admin.access_denied")
    who = f"user:{uid(factory, f'{role}@example.com')}"
    # 13 denials: the first 10 in full, then one throttle marker; the exact count is kept (flood bound, nothing lost)
    assert len(denied) == audit.DENIALS_IN_FULL + 1 and denied[-1].details["throttled"] is True
    assert {e.actor for e in denied} == {who} and all(e.outcome == "refused" for e in denied)
    with session_scope(factory) as s:
        assert s.scalar(select(func.sum(AdminDenialCount.count)).where(AdminDenialCount.actor == who)) == len(ADMIN_ROUTES)


def test_machine_keys_can_never_administer(people, factory, migrated) -> None:
    people("root@example.com", "admin")
    with session_scope(factory) as s:
        legacy = create_legacy_key(s, "all-scopes", ["read", "ingest", "operate", "approve", "read_own"])
        sdk = key_admin.create_key(s, name="sdk", key_type="sdk", sources=["src"]).secret
        service = key_admin.create_key(s, name="svc", key_type="service", sources=[], scopes=["read", "operate"]).secret
        s.execute(update(ApiKey).values(scopes=["read", "ingest", "operate", "approve", "read_own", "admin"]))
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated), base_url=PUBLIC) as c:
        for key in (legacy, sdk, service):
            for method, path in ADMIN_ROUTES:
                r = call(c, method, path, headers={"Authorization": f"Bearer {key}"})
                assert r.status_code == 403, (method, path, r.text)
        for method, path in ADMIN_ROUTES[:3]:  # unauthenticated: 401, and no audit noise
            assert call(c, method, path, headers={}).status_code == 401
    actors = {e.actor for e in events(factory, action="admin.access_denied")}
    assert actors == {"key:all-scopes", "key:sdk", "key:svc"}


def test_local_and_token_modes_have_no_admin_api(factory, migrated, monkeypatch) -> None:
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:  # local
        assert c.get("/api/admin/keys").status_code == 404
        assert c.post("/api/admin/keys", json={}).json()["error"]["code"] == "admin_requires_oidc"
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with session_scope(factory) as s:
        k = create_legacy_key(s, "dev", ["read", "ingest", "operate", "approve"])
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        assert c.get("/api/admin/keys", headers={"Authorization": f"Bearer {k}"}).status_code == 403


# ---- 2. CSRF and cross-origin ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"},
                                     {"Origin": PUBLIC, "Sec-Fetch-Site": "cross-site"},
                                     {"Origin": "https://testserver.evil.example"}])
def test_cross_origin_admin_writes_are_refused(people, factory, headers) -> None:
    c = people("root@example.com", "admin")
    people("bob@example.com", "operator")
    bob = uid(factory, "bob@example.com")
    for method, path, body in [("PATCH", f"/api/admin/members/{bob}", {"role": "admin"}),
                               ("POST", f"/api/admin/members/{bob}/disable", {}),
                               ("POST", "/api/admin/keys", {"name": "x", "type": "sdk", "sources": ["s"]}),
                               ("POST", "/api/admin/invitations", {"email": "e@example.com", "role": "viewer"})]:
        r = call(c, method, path, json=body, headers=headers)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_rejected", (path, r.text)
    assert role_of(factory, "bob@example.com") == "operator"
    with session_scope(factory) as s:
        assert s.get(User, bob).disabled_at is None  # type: ignore[union-attr]
        assert s.scalar(select(func.count()).select_from(ApiKey)) == 0
    assert len(events(factory, action="admin.access_denied")) == 4
    assert call(c, "GET", "/api/admin/members", headers={}).status_code == 200  # safe reads need no Origin


# ---- 3. fresh authentication ---------------------------------------------------------------------------------------

def test_sensitive_actions_need_a_fresh_provider_authentication(people, factory, idp) -> None:
    c = people("root@example.com", "admin")
    people("bob@example.com", "operator")
    bob = uid(factory, "bob@example.com")
    make_stale(factory, "root@example.com")
    sensitive = [("POST", "/api/admin/keys", {"name": "k", "type": "sdk", "sources": ["src-a"]}),
                 ("PATCH", f"/api/admin/members/{bob}", {"role": "viewer"}),
                 ("POST", "/api/admin/invitations", {"email": "boss@example.com", "role": "admin", "confirm_admin": True})]
    for method, path, body in sensitive:
        r = call(c, method, path, json=body)
        assert r.status_code == 403 and r.json()["error"]["code"] == "reauth_required", (path, r.text)
        assert r.json()["error"]["details"]["reauth_url"] == "/api/auth/login?reauth=1"
    # protective or low-risk actions don't need it
    assert call(c, "POST", "/api/admin/invitations", json={"email": "v@example.com", "role": "viewer"}).status_code == 201
    assert call(c, "POST", f"/api/admin/members/{bob}/disable").status_code == 200
    r = call(c, "POST", f"/api/admin/members/{bob}/enable")  # re-enabling restores access: needs freshness
    assert r.status_code == 403 and r.json()["error"]["code"] == "reauth_required"
    assert len(events(factory, outcome="refused", action="key.created")) == 1
    assert c.get("/api/auth/me").json()["session"]["fresh"] is False
    # re-authentication: the provider is asked to authenticate again now, and its auth_time is checked
    r = c.get("/api/auth/login", params={"reauth": "1", "next": "/admin/keys"}, follow_redirects=False)
    code, state = idp.authorize(r.headers["location"], sub="sub-root@example.com", email="root@example.com")
    assert idp.last_request["max_age"] == "0" and idp.last_request["prompt"] == "login"
    cb = c.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert cb.status_code == 302 and cb.headers["location"] == "/admin/keys"
    assert c.get("/api/auth/me").json()["session"]["fresh"] is True
    assert call(c, *sensitive[0][:2], json=sensitive[0][2]).status_code == 201
    assert call(c, "POST", f"/api/admin/members/{bob}/enable").status_code == 200


@pytest.mark.parametrize("claims,code", [({"auth_time": None}, "reauth_failed"),
                                         ({"auth_time": int(time.time()) - 3600}, "reauth_not_fresh")])
def test_a_reauthentication_the_provider_did_not_perform_is_rejected(people, factory, idp, claims, code) -> None:
    c = people("root@example.com", "admin")
    make_stale(factory, "root@example.com")
    r = c.get("/api/auth/login", params={"reauth": "1"}, follow_redirects=False)
    code_, state = idp.authorize(r.headers["location"], sub="sub-root@example.com", email="root@example.com", **claims)
    cb = c.get("/api/auth/callback", params={"code": code_, "state": state}, follow_redirects=False)
    assert cb.status_code == 401 and cb.json()["error"]["code"] == code
    assert c.get("/api/auth/me").json()["session"]["fresh"] is False  # the existing session is still not fresh
    r = call(c, "POST", "/api/admin/keys", json={"name": "k", "type": "sdk", "sources": ["s"]})
    assert r.json()["error"]["code"] == "reauth_required"


def test_auth_time_is_validated_and_never_assumed(people, factory, idp) -> None:
    # a provider that sends no auth_time: signed in, but never fresh for sensitive administration
    c = people("root@example.com", "admin", auth_time=None)
    with session_scope(factory) as s:
        assert s.scalar(select(AuthSession.auth_time)) is None
    assert call(c, "POST", "/api/admin/keys", json={"name": "k", "type": "sdk", "sources": ["s"]}).status_code == 403
    # an auth_time in the future is an invalid ID token
    with session_scope(factory) as s:
        admin.invite(s, email="f@example.com", role="viewer")
    r = c.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"], sub="sub-f", email="f@example.com",
                                auth_time=int(time.time()) + 3600)
    cb = c.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert cb.status_code == 401 and "future" in cb.json()["error"]["message"]


def test_session_rotation_never_refreshes_auth_time(people, factory, monkeypatch) -> None:
    c = people("root@example.com", "admin")
    make_stale(factory, "root@example.com")
    with session_scope(factory) as s:
        s.execute(update(AuthSession).values(created_at=datetime.now(UTC) - timedelta(hours=2)))
        old_auth = s.scalar(select(AuthSession.auth_time))
    assert c.get("/api/auth/me").status_code == 200  # rotates
    with session_scope(factory) as s:
        rows = list(s.scalars(select(AuthSession)))
    assert len(rows) == 2 and {r.auth_time for r in rows} == {old_auth}
    assert c.get("/api/auth/me").json()["session"]["fresh"] is False


# ---- 4. self-protection and the last active admin -----------------------------------------------------------------

def test_admins_cannot_change_or_disable_themselves(people, factory) -> None:
    c = people("root@example.com", "admin")
    me = uid(factory, "root@example.com")
    r = call(c, "PATCH", f"/api/admin/members/{me}", json={"role": "viewer"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_change"
    assert call(c, "POST", f"/api/admin/members/{me}/disable").json()["error"]["code"] == "self_change"
    assert role_of(factory, "root@example.com") == "admin"
    assert {e.action for e in events(factory, outcome="refused")} == {"member.role_changed", "user.disabled"}


def test_the_last_active_admin_is_protected_from_the_cli_too(people, factory) -> None:
    people("root@example.com", "admin")
    for cmd in (["set-role", "--email", "root@example.com", "--role", "viewer"],
                ["disable-user", "--email", "root@example.com"]):
        assert _cli(factory, admin.main, cmd) == 2
    assert role_of(factory, "root@example.com") == "admin"
    refused = events(factory, outcome="refused")
    assert [e.details["code"] for e in refused] == ["last_admin", "last_admin"]
    assert all(e.actor.startswith("cli:") for e in refused)


def _cli(factory, main, argv: list[str]) -> int:
    import app.db.session as dbs

    real = dbs.get_session_factory
    dbs.get_session_factory = lambda *a, **k: factory  # type: ignore[assignment]  # the CLI must use the test DB
    try:
        return main(argv)
    finally:
        dbs.get_session_factory = real  # type: ignore[assignment]


def _race(fns: list[Any]) -> list[Any]:
    barrier, out, errs = threading.Barrier(len(fns)), [None] * len(fns), []

    def go(i: int, fn: Any) -> None:
        try:
            barrier.wait(timeout=10)
            out[i] = fn()
        except Exception as exc:  # pragma: no cover
            errs.append(exc)
    ts = [threading.Thread(target=go, args=(i, f)) for i, f in enumerate(fns)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert not errs, errs
    return out


@pytest.mark.parametrize("op", ["demote", "disable"])
def test_two_admins_acting_on_each_other_concurrently_always_leave_an_admin(people, factory, op) -> None:
    a = people("a@example.com", "admin")
    b = people("b@example.com", "admin")
    ua, ub = uid(factory, "a@example.com"), uid(factory, "b@example.com")

    def act(c: TestClient, target: str):
        if op == "demote":
            return call(c, "PATCH", f"/api/admin/members/{target}", json={"role": "operator"})
        return call(c, "POST", f"/api/admin/members/{target}/disable")
    seen: set[str] = set()
    for _ in range(8):
        ra, rb = _race([lambda a=a: act(a, ub), lambda b=b: act(b, ua)])
        assert sorted([ra.status_code == 200, rb.status_code == 200]) == [False, True], (ra.text, rb.text)
        loser = rb if ra.status_code == 200 else ra
        # refused inside the lock (actor_not_admin), or, if the winner committed first, already at authorization:
        # no admin scope any more (forbidden) or, after a disable, no session any more (401)
        assert (loser.status_code, loser.json()["error"]["code"]) in {
            (403, "actor_not_admin"), (403, "forbidden"), (401, "unauthenticated")}, loser.text
        seen.add(loser.json()["error"]["code"])
        with session_scope(factory) as s:
            assert len(svc._active_admins(s, "acme")) == 1
            assert s.scalar(select(func.count()).select_from(AdminAuditEvent)
                            .where(AdminAuditEvent.outcome == "ok",
                                   AdminAuditEvent.action.in_(["member.role_changed", "user.disabled"]))) >= 1
            # reset for the next round (both admins again, fresh sessions untouched for demote)
            s.execute(update(Membership).values(role="admin"))
            s.execute(update(User).values(disabled_at=None, disabled_by=None))
        if op == "disable":  # the disabled admin's sessions were revoked: sign them in again
            a = people("a@example.com", "admin", invite=False)
            b = people("b@example.com", "admin", invite=False)


def test_an_admin_demoted_while_waiting_for_the_lock_is_refused(people, factory) -> None:
    a = people("a@example.com", "admin")
    people("c@example.com", "admin")
    ua, uc = uid(factory, "a@example.com"), uid(factory, "c@example.com")
    hold = factory()
    svc.lock_memberships(hold, "acme")  # another admin's change is in progress
    out: dict[str, Any] = {}
    t = threading.Thread(target=lambda: out.setdefault("r", call(a, "PATCH", f"/api/admin/members/{uc}",
                                                                 json={"role": "viewer"})))
    t.start()
    waited = False
    for _ in range(200):
        with factory() as s:
            if s.scalar(text("select count(*) from pg_stat_activity where datname = current_database() "
                             "and wait_event_type = 'Lock' and wait_event = 'advisory'")):
                waited = True
                break
        time.sleep(0.05)
    assert waited, "the request never waited for the membership lock"
    hold.execute(update(Membership).where(Membership.user_id == ua).values(role="operator"))  # A loses admin meanwhile
    hold.commit()
    hold.close()
    t.join(timeout=30)
    assert out["r"].status_code == 403 and out["r"].json()["error"]["code"] == "actor_not_admin"
    assert role_of(factory, "c@example.com") == "admin"


# ---- 5. disabling, enabling and role changes take effect immediately -----------------------------------------------

def test_disabling_revokes_every_session_and_role_changes_apply_on_the_next_request(people, factory, idp) -> None:
    root = people("root@example.com", "admin")
    u1 = people("ops@example.com", "operator")
    u2 = people("ops@example.com", "operator", invite=False)  # a second browser
    ops = uid(factory, "ops@example.com")
    operate = f"/api/v3/traces/{secrets.token_hex(16)}/evaluate-policies"  # an operate-scope route
    assert u1.post(operate, json={}, headers=SAME_ORIGIN).status_code == 404  # authorized (trace doesn't exist)
    assert call(root, "PATCH", f"/api/admin/members/{ops}", json={"role": "viewer",
                                                                  "expected_role": "operator"}).status_code == 200
    assert u1.post(operate, json={}, headers=SAME_ORIGIN).status_code == 403  # the very next request
    assert u1.get("/api/auth/me").json()["role"] == "viewer"
    r = call(root, "POST", f"/api/admin/members/{ops}/disable")
    assert r.status_code == 200 and r.json()["sessions_revoked"] == 2
    for c in (u1, u2):
        assert c.get("/api/traces").status_code == 401
    ev = events(factory, action="user.disabled", outcome="ok")[0]
    assert ev.details["sessions_revoked"] == 2 and ev.actor == f"user:{uid(factory, 'root@example.com')}"
    assert call(root, "POST", f"/api/admin/members/{ops}/enable").status_code == 200
    assert u1.get("/api/traces").status_code == 401  # old sessions stay revoked; a new sign-in is needed
    assert people("ops@example.com", "viewer", invite=False).get("/api/traces").status_code == 200


def test_stale_expected_role_is_refused(people, factory) -> None:
    root = people("root@example.com", "admin")
    people("ops@example.com", "operator")
    ops = uid(factory, "ops@example.com")
    r = call(root, "PATCH", f"/api/admin/members/{ops}", json={"role": "admin", "expected_role": "viewer"})
    assert r.status_code == 409 and r.json()["error"]["details"]["current_role"] == "operator"
    assert role_of(factory, "ops@example.com") == "operator"


# ---- 6. API keys: S1.2 validation, one-time secrets, no leakage ----------------------------------------------------

def test_key_secrets_are_shown_once_and_never_leak(people, factory, migrated, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    root = people("root@example.com", "admin")
    r = call(root, "POST", "/api/admin/keys", json={"name": "orders", "type": "sdk", "sources": ["orders-prod"]})
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    secret, key = r.json()["secret"], r.json()["key"]
    assert secret.startswith("atk_") and key["bound"] and key["sources"] == ["orders-prod"] and key["expires_at"]
    rot = call(root, "POST", f"/api/admin/keys/{key['id']}/rotate", json={"grace_hours": 1})
    assert rot.status_code == 200 and rot.headers["cache-control"] == "no-store"
    secret2 = rot.json()["secret"]
    with session_scope(factory) as s:
        hashes = [k.key_hash for k in s.scalars(select(ApiKey))]
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated), base_url=PUBLIC) as m:
        def ingest(sec: str, src: str = "orders-prod") -> int:
            return m.post("/api/v3/ingest", headers={"Authorization": f"Bearer {sec}"},
                          json={"schema_version": "3.0", "source": src, "agent_id": "orders", "events": []}).status_code
        assert ingest(secret) == 202 and ingest(secret2) == 202  # rotation grace: both work
        assert ingest(secret2, "other-src") == 403  # S1.2 source binding applies to UI-created keys
        assert call(root, "POST", f"/api/admin/keys/{key['id']}/revoke").status_code == 200
        assert ingest(secret) == 401  # revocation is immediate
    reads = [root.get(p) for p in ("/api/admin/keys", "/api/admin/audit?limit=200", "/api/admin/members",
                                   "/api/admin/sources", "/api/auth/me")]
    rows = events(factory)
    for value in (secret, secret2, *hashes):
        assert all(value not in x.text for x in reads), "a later response leaks a secret or hash"
        assert value not in caplog.text, "logs leak a secret or hash"
        assert all(value not in str(e.details) for e in rows), "the audit log leaks a secret or hash"
    assert [e.action for e in rows if e.outcome == "ok"] == ["invitation.created", "invitation.accepted",
                                                             "key.created", "key.rotated", "key.revoked"]


@pytest.mark.parametrize("body,code", [
    ({"name": "k", "type": "sdk", "sources": ["in_process"]}, "invalid_key"),  # reserved source
    ({"name": "k", "type": "sdk", "sources": []}, "invalid_key"),
    ({"name": "k", "type": "sdk", "sources": ["s"], "scopes": ["ingest", "read"]}, "invalid_key"),  # type ceiling
    ({"name": "k", "type": "service", "sources": [], "scopes": ["read", "approve"]}, "keys_cannot_approve"),
    ({"name": "k", "type": "sdk", "sources": ["s"], "no_expiry_reason": " "}, "invalid_key"),
    ({"name": "k", "type": "legacy", "sources": ["s"]}, "invalid_key"),
])
def test_key_creation_uses_the_s12_validation(people, factory, body, code) -> None:
    root = people("root@example.com", "admin")
    r = call(root, "POST", "/api/admin/keys", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text
    assert "secret" not in r.json()
    with session_scope(factory) as s:
        assert s.scalar(select(func.count()).select_from(ApiKey)) == 0
    assert events(factory, action="key.created")[0].outcome == "refused"


def test_non_expiring_keys_are_explicit_in_listing_and_audit(people, factory) -> None:
    root = people("root@example.com", "admin")
    r = call(root, "POST", "/api/admin/keys", json={"name": "pilot", "type": "runner", "sources": ["ci"],
                                                    "no_expiry_reason": "pilot runner, reviewed monthly"})
    assert r.status_code == 201
    listed = root.get("/api/admin/keys").json()["items"][0]
    assert listed["non_expiring"] and listed["expiry_override"] == "pilot runner, reviewed monthly"
    ev = events(factory, action="key.created")[0]
    assert ev.details["non_expiring"] is True and ev.details["expiry_override"] == "pilot runner, reviewed monthly"


# ---- 7. invitations ------------------------------------------------------------------------------------------------

def test_invitation_lifecycle(people, factory, idp, migrated) -> None:
    root = people("root@example.com", "admin")
    r = call(root, "POST", "/api/admin/invitations", json={"email": "Dev@Example.com", "role": "operator"})
    assert r.status_code == 201 and r.json()["email"] == "dev@example.com" and r.json()["state"] == "pending"
    first = r.json()["id"]
    second = call(root, "POST", "/api/admin/invitations", json={"email": "dev@example.com", "role": "viewer"}).json()
    states = {i["id"]: i["state"] for i in root.get("/api/admin/invitations").json()["items"]}
    assert states[first] == "revoked" and states[second["id"]] == "pending"  # one pending invitation per email
    r = call(root, "POST", "/api/admin/invitations", json={"email": "boss@example.com", "role": "admin"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "confirmation_required"
    assert call(root, "POST", "/api/admin/invitations", json={"email": "root@example.com", "role": "viewer"}) \
        .json()["error"]["code"] == "already_member"
    dev = people("dev@example.com", "viewer", invite=False)  # accepts the pending (viewer) invitation
    assert dev.get("/api/auth/me").json()["role"] == "viewer"
    accepted = events(factory, action="invitation.accepted")
    assert accepted[-1].target_id == second["id"] and accepted[-1].actor == f"user:{uid(factory, 'dev@example.com')}"
    gone = call(root, "POST", "/api/admin/invitations", json={"email": "late@example.com", "role": "viewer"}).json()
    assert call(root, "POST", f"/api/admin/invitations/{gone['id']}/revoke").status_code == 200
    assert call(root, "POST", f"/api/admin/invitations/{gone['id']}/revoke").json()["error"]["code"] == "not_pending"
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated), base_url=PUBLIC) as c:
        cb, _ = sign_in(c, idp, sub="sub-late", email="late@example.com")
        assert cb.status_code == 403 and cb.json()["error"]["code"] == "no_access"  # revoked: not accepted
    ok = call(root, "POST", "/api/admin/invitations", json={"email": "boss@example.com", "role": "admin",
                                                            "confirm_admin": True})
    assert ok.status_code == 201
    assert events(factory, action="invitation.created", target_id=ok.json()["id"])[0].details["admin_confirmed"]


# ---- 8. audit consistency ------------------------------------------------------------------------------------------

def test_a_change_and_its_audit_event_commit_together(people, factory, monkeypatch) -> None:
    root = people("root@example.com", "admin")
    people("ops@example.com", "operator")
    ops = uid(factory, "ops@example.com")
    real = audit.record

    def failing(s, **kw):
        if kw.get("action") == "member.role_changed":
            raise RuntimeError("audit storage failed")
        return real(s, **kw)
    monkeypatch.setattr(audit, "record", failing)
    with pytest.raises(RuntimeError):
        call(root, "PATCH", f"/api/admin/members/{ops}", json={"role": "viewer"})
    assert role_of(factory, "ops@example.com") == "operator"  # no audit, no change
    assert not events(factory, action="member.role_changed")


def test_a_refusal_after_partial_work_commits_nothing_but_the_refusal(people, factory, monkeypatch) -> None:
    root = people("root@example.com", "admin")
    pending = call(root, "POST", "/api/admin/invitations", json={"email": "x@example.com", "role": "viewer"}).json()
    real = audit.record

    def refuse_late(s, **kw):
        if kw.get("action") == "invitation.created" and kw.get("outcome", "ok") == "ok":  # after the supersede
            raise svc.AdminRefused("injected", "refused after partial work", action="invitation.created")
        return real(s, **kw)
    monkeypatch.setattr(audit, "record", refuse_late)
    r = call(root, "POST", "/api/admin/invitations", json={"email": "x@example.com", "role": "operator"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "injected"
    with session_scope(factory) as s:
        invs = list(s.scalars(select(Invitation).where(Invitation.email == "x@example.com")))
    assert [(i.id, i.revoked_at) for i in invs] == [(pending["id"], None)]  # the supersede was rolled back
    assert not [e for e in events(factory, action="invitation.revoked")]
    refused = events(factory, outcome="refused", action="invitation.created")
    assert len(refused) == 1 and refused[0].details["code"] == "injected"


def test_the_audit_log_is_append_only_and_secret_free(factory, workspace) -> None:
    with session_scope(factory) as s:
        admin.invite(s, email="a@example.com", role="viewer")
    for sql in ("UPDATE admin_audit_events SET actor = 'someone-else'", "DELETE FROM admin_audit_events"):
        with factory() as s, pytest.raises(DBAPIError, match="append-only"):
            s.execute(text(sql))
            s.commit()
    assert len(events(factory)) == 1
    with session_scope(factory) as s:
        for bad in ({"secret": "x"}, {"nested": {"key_hash": "x"}}, {"value": "atk_" + "x" * 40}):
            with pytest.raises(audit.AuditDetailsError):
                audit.record(s, actor="t", action="key.created", details=bad)
        with pytest.raises(ValueError, match="unknown audit action"):
            audit.record(s, actor="t", action="something.else")


def test_cli_changes_are_audited_with_the_cli_actor(people, factory, capsys) -> None:
    people("root@example.com", "admin")
    assert _cli(factory, key_admin.main, ["create", "--name", "ci", "--type", "runner", "--sources", "ci"]) == 0
    secret = capsys.readouterr().out.split("store it now): ")[1].strip()
    assert _cli(factory, key_admin.main, ["create", "--name", "bad", "--type", "sdk", "--sources", "in_process"]) == 2
    ok = events(factory, action="key.created", outcome="ok")
    assert len(ok) == 1 and ok[0].actor.startswith("cli:") and secret not in str(ok[0].details)
    assert events(factory, action="key.created", outcome="refused")[0].details["code"] == "invalid_key"
    assert _cli(factory, admin.main, ["audit", "--limit", "5"]) == 0
    assert "key.created" in capsys.readouterr().out


# ---- 9. /me and the audit endpoint --------------------------------------------------------------------------------

def test_me_reports_scopes_and_session_freshness(people, factory) -> None:
    c = people("op@example.com", "operator")
    r = c.get("/api/auth/me")
    me = r.json()
    assert r.headers["cache-control"] == "no-store"
    assert me["scopes"] == ["operate", "read"] and me["can_admin"] is False
    sess = me["session"]
    assert sess["fresh"] is True and sess["reauth_window_s"] == 900 and sess["reauth_url"] == "/api/auth/login?reauth=1"
    assert sess["auth_time"] and sess["fresh_until"] and sess["expires_at"] and sess["idle_expires_at"]
    root = people("root@example.com", "admin")
    assert root.get("/api/auth/me").json()["scopes"] == ["admin", "approve", "operate", "read"]


def test_audit_endpoint_filters_and_pages(people, factory) -> None:
    root = people("root@example.com", "admin")
    for i in range(5):
        call(root, "POST", "/api/admin/invitations", json={"email": f"p{i}@example.com", "role": "viewer"})
    page = root.get("/api/admin/audit", params={"action": "invitation.created", "limit": 3}).json()
    assert len(page["items"]) == 3 and page["next_cursor"]
    rest = root.get("/api/admin/audit", params={"action": "invitation.created", "cursor": page["next_cursor"]}).json()
    assert len(rest["items"]) == 3 and rest["next_cursor"] is None  # 5 here + the CLI invitation of root
    assert root.get("/api/admin/audit", params={"action": "nope"}).status_code == 422
    for bad in ("not-base64!!", "aGVsbG8", "MjAyNi0xMS0yMFQxMDowMDowMHw="):
        assert root.get("/api/admin/audit", params={"cursor": bad}).status_code == 422


def test_sources_lists_known_sources_without_server_ones(people, factory, migrated) -> None:
    root = people("root@example.com", "admin")
    call(root, "POST", "/api/admin/keys", json={"name": "k", "type": "sdk", "sources": ["orders-prod"]})
    names = [x["source"] for x in root.get("/api/admin/sources").json()["items"]]
    assert "orders-prod" in names and not [n for n in names if n.startswith("in_process")]


def test_random_ids_return_not_found(people) -> None:
    root = people("root@example.com", "admin")
    r = call(root, "POST", f"/api/admin/keys/{secrets.token_hex(16)}/revoke")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


# ---- 10. pre-push review fixes --------------------------------------------------------------------------------------

@pytest.mark.parametrize("limit", [1, 2, 3, 4, 7])
def test_audit_cursor_is_stable_across_identical_timestamps(people, factory, limit) -> None:
    from app.core.ids import new_id

    root = people("root@example.com", "admin")
    same = datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC)
    with session_scope(factory) as s:  # 7 events sharing one timestamp, around 2 others: boundaries fall inside the tie
        for at in [same + timedelta(seconds=1)] + [same] * 7 + [same - timedelta(seconds=1)]:
            s.add(AdminAuditEvent(id=new_id(), at=at, actor="cli:t", action="user.enabled", outcome="ok", details={}))
    expected = [e.id for e in sorted(events(factory, action="user.enabled"), key=lambda e: (e.at, e.id), reverse=True)]
    seen: list[str] = []
    cursor = None
    for _ in range(20):
        params: dict[str, Any] = {"action": "user.enabled", "limit": limit, **({"cursor": cursor} if cursor else {})}
        page = root.get("/api/admin/audit", params=params).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == expected  # every event exactly once, in (at, id) order, whatever the page size


def test_denial_flooding_is_bounded_but_every_denial_is_counted(people, factory) -> None:
    viewer = people("v@example.com", "viewer")
    who = f"user:{uid(factory, 'v@example.com')}"
    res = _race([lambda: viewer.get("/api/admin/keys") for _ in range(12)])  # concurrent denials
    res += [viewer.get("/api/admin/members") for _ in range(18)]
    assert {r.status_code for r in res} == {403}
    for _ in range(3):  # a different code (cross-site, riding the same signed-in browser) is counted separately
        call(viewer, "POST", "/api/admin/keys", headers={"Origin": "https://evil.example"})
    by_code: dict[str, list[AdminAuditEvent]] = {}
    for e in events(factory, action="admin.access_denied", actor=who):
        by_code.setdefault(e.details["code"], []).append(e)
    assert len(by_code["forbidden"]) == audit.DENIALS_IN_FULL + 1  # bounded: 10 full + 1 throttle marker
    assert sorted(e.details["window_count"] for e in by_code["forbidden"]) == list(range(1, audit.DENIALS_IN_FULL + 2))
    assert next(e for e in by_code["forbidden"] if e.details.get("throttled")).details["window_count"] == 11
    assert len(by_code["csrf_rejected"]) == 3  # below the bound: all in full
    root = people("root@example.com", "admin")
    counts = {(c["actor"], c["code"]): c["count"] for c in root.get("/api/admin/audit/denials").json()["items"]}
    assert counts[(who, "forbidden")] == 30 and counts[(who, "csrf_rejected")] == 3  # exact, nothing dropped
    with factory() as s, pytest.raises(DBAPIError, match="cannot be deleted"):
        s.execute(text("DELETE FROM admin_denial_counts"))
        s.commit()
    with factory() as s, pytest.raises(DBAPIError, match="only grow"):
        s.execute(text("UPDATE admin_denial_counts SET count = 0"))
        s.commit()


@pytest.mark.parametrize("action", ["create_key", "revoke_key", "revoke_invitation"])
def test_a_demoted_admin_cannot_complete_a_privileged_action(people, factory, action) -> None:
    a = people("a@example.com", "admin")
    people("c@example.com", "admin")
    ua = uid(factory, "a@example.com")
    with session_scope(factory) as s:
        target_key = key_admin.create_key(s, name="t", key_type="sdk", sources=["s"]).key.id
    inv = call(a, "POST", "/api/admin/invitations", json={"email": "z@example.com", "role": "viewer"}).json()["id"]
    req = {"create_key": ("POST", "/api/admin/keys", {"name": "late", "type": "sdk", "sources": ["s"]}),
           "revoke_key": ("POST", f"/api/admin/keys/{target_key}/revoke", {}),
           "revoke_invitation": ("POST", f"/api/admin/invitations/{inv}/revoke", {})}[action]
    hold = factory()
    svc.lock_memberships(hold, "acme")  # another admin is committing the demotion of A
    out: dict[str, Any] = {}
    t = threading.Thread(target=lambda: out.setdefault("r", call(a, req[0], req[1], json=req[2])))
    t.start()
    for _ in range(200):
        with factory() as s:
            if s.scalar(text("select count(*) from pg_stat_activity where datname = current_database() "
                             "and wait_event_type = 'Lock' and wait_event = 'advisory'")):
                break
        time.sleep(0.05)
    else:
        pytest.fail("the privileged action never waited for the membership lock")
    hold.execute(update(Membership).where(Membership.user_id == ua).values(role="viewer"))
    hold.commit()
    hold.close()
    t.join(timeout=30)
    assert out["r"].status_code == 403 and out["r"].json()["error"]["code"] == "actor_not_admin"
    with session_scope(factory) as s:
        assert s.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.name == "late")) == 0
        assert s.get(ApiKey, target_key).revoked_at is None  # type: ignore[union-attr]
        assert s.get(Invitation, inv).revoked_at is None  # type: ignore[union-attr]


def test_reauthentication_issues_a_new_session_and_cannot_be_replayed(people, factory, idp) -> None:
    c = people("root@example.com", "admin")
    make_stale(factory, "root@example.com")
    old = c.cookies.get("__Host-agenttrace_session")
    r = c.get("/api/auth/login", params={"reauth": "1"}, follow_redirects=False)
    code, state = idp.authorize(r.headers["location"], sub="sub-root@example.com", email="root@example.com")
    login_cookie = c.cookies.get("__Host-agenttrace_login")
    cb = c.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    new = c.cookies.get("__Host-agenttrace_session")
    assert cb.status_code == 302 and new and new != old  # no session fixation: a new token for the fresh session
    with TestClient(c.app, base_url=PUBLIC) as other:
        other.cookies.set("__Host-agenttrace_session", old)  # type: ignore[arg-type]
        assert other.get("/api/traces").status_code == 401  # the stale session ended with the re-authentication
        other.cookies.clear()
        other.cookies.set("__Host-agenttrace_login", login_cookie)  # type: ignore[arg-type]
        replay = other.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert replay.status_code == 400 and replay.json()["error"]["code"] == "login_not_found"  # single use
    assert c.get("/api/auth/me").json()["session"]["fresh"] is True


def test_the_freshness_window_can_never_exceed_15_minutes() -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    assert Settings(admin_reauth_window_s=900).admin_reauth_window_s == 900
    with pytest.raises(ValidationError):
        Settings(admin_reauth_window_s=901)


def test_secret_shaped_values_are_refused_everywhere_in_audit_details(people, factory) -> None:
    root = people("root@example.com", "admin")
    fake_secret = "atk_" + "A" * 43
    with session_scope(factory) as s:
        for bad in ({"sources": [fake_secret]}, {"x": {"y": [f"prefix {fake_secret}"]}}):
            with pytest.raises(audit.AuditDetailsError):
                audit.record(s, actor="t", action="key.created", details=bad)
        audit.record(s, actor="t", action="key.created", details={"sources": ["atk_short"]})  # not a secret: fine
    for body in ({"name": "atk_x", "type": "sdk", "sources": ["s"]}, {"name": "k", "type": "sdk", "sources": ["atk_s"]}):
        r = call(root, "POST", "/api/admin/keys", json=body)
        assert r.status_code == 422 and "reserved for key secrets" in r.json()["error"]["message"]
