"""S1.1 identity and sessions: OIDC sign-in, session security, invalid provider responses, CSRF, roles, logout and
backward compatibility. The provider is tests/oidc_fake.py (real JWKS, PKCE and RS256 tokens over httpx)."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from joserfc.jwk import RSAKey
from pydantic import SecretStr
from sqlalchemy import func, select, update

from app import admin
from app.auth import oidc
from app.auth.sessions import LOGIN_COOKIE, ROTATION_GRACE_S, SESSION_COOKIE, token_hash
from app.core.config import Settings, get_settings, validate_auth_settings
from app.db.models import AuthSession, ConfigAuditEvent, LoginAttempt, Membership, User
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import create_key
from tests.oidc_fake import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeIdP

PUBLIC = "https://testserver"
SAME_ORIGIN = {"Origin": PUBLIC, "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def idp(monkeypatch) -> FakeIdP:
    s = get_settings()
    for k, v in {"auth_mode": "oidc", "oidc_issuer": ISSUER, "oidc_client_id": CLIENT_ID,
                 "oidc_client_secret": SecretStr(CLIENT_SECRET), "oidc_client_secret_file": None, "public_url": PUBLIC,
                 "oidc_allow_insecure_localhost": False}.items():
        monkeypatch.setattr(s, k, v)
    fake = FakeIdP()
    monkeypatch.setattr(oidc, "_CLIENT", oidc.OIDCClient(s, transport=fake.transport))
    return fake


@pytest.fixture
def workspace(factory) -> str:
    with session_scope(factory) as s:
        admin.bootstrap(s, org_name="Acme", workspace_id="acme", workspace_name="Acme")
    return "acme"


@pytest.fixture
def client(idp, workspace, factory, migrated):
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated), base_url=PUBLIC) as c:
        yield c


def invite(factory, email="alice@example.com", role="operator"):
    with session_scope(factory) as s:
        admin.invite(s, email=email, role=role)


def set_cookies(resp) -> dict[str, str]:
    """name -> raw Set-Cookie header, for attribute checks."""
    out = {}
    for raw in resp.headers.get_list("set-cookie"):
        out[raw.split("=", 1)[0]] = raw
    return out


def sign_in(c: TestClient, idp: FakeIdP, *, next_path: str = "/", **claims) -> tuple[object, str | None]:
    r = c.get("/api/auth/login", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 302, r.text
    code, state = idp.authorize(r.headers["location"], **claims)
    cb = c.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    return cb, c.cookies.get(SESSION_COOKIE)


def n_sessions(factory) -> int:
    with session_scope(factory) as s:
        return s.scalar(select(func.count()).select_from(AuthSession)) or 0


# ---- sign-in -------------------------------------------------------------------------------------------------------

def test_login_redirect_uses_pkce_state_nonce_and_a_browser_bound_cookie(client, idp) -> None:
    r = client.get("/api/auth/login", follow_redirects=False)
    assert r.status_code == 302 and r.headers["cache-control"] == "no-store"
    loc = urlparse(r.headers["location"])
    q = {k: v[0] for k, v in parse_qs(loc.query).items()}
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == f"{ISSUER}/authorize"
    assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID
    assert q["redirect_uri"] == f"{PUBLIC}/api/auth/callback"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) >= 43
    assert len(q["state"]) >= 32 and len(q["nonce"]) >= 32 and q["state"] != q["nonce"]
    raw = set_cookies(r)[LOGIN_COOKIE]
    for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age="):
        assert attr.lower() in raw.lower(), raw
    assert "domain=" not in raw.lower()


def test_sign_in_creates_a_hashed_server_side_session_with_a_secure_cookie(client, idp, factory) -> None:
    invite(factory, role="viewer")
    cb, token = sign_in(client, idp, next_path="/runs")
    assert cb.status_code == 302 and cb.headers["location"] == "/runs"
    raw = set_cookies(cb)[SESSION_COOKIE]
    assert raw.startswith(f"{SESSION_COOKIE}=") and SESSION_COOKIE.startswith("__Host-")
    for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert attr.lower() in raw.lower(), raw
    assert "domain=" not in raw.lower()
    assert LOGIN_COOKIE in set_cookies(cb) and 'Max-Age=0' in set_cookies(cb)[LOGIN_COOKIE]  # cleared
    assert token and len(token) >= 40
    with session_scope(factory) as s:
        rows = list(s.scalars(select(AuthSession)))
        assert [r.token_hash for r in rows] == [token_hash(token)]  # only the hash is stored
        assert s.scalar(select(func.count()).select_from(LoginAttempt)) == 0  # attempt consumed
    me = client.get("/api/auth/me").json()
    assert me["authenticated"] and me["role"] == "viewer" and me["user"]["email"] == "alice@example.com"
    assert client.get("/api/traces").status_code == 200


def test_each_sign_in_issues_a_new_session_token(client, idp, factory) -> None:
    invite(factory, role="viewer")
    _, t1 = sign_in(client, idp)
    client.cookies.clear()
    _, t2 = sign_in(client, idp)
    assert t1 and t2 and t1 != t2  # no session fixation: a session id is never reused across sign-ins


# ---- invalid provider responses and callbacks: never a session ----------------------------------------------------

@pytest.mark.parametrize("claims,code", [
    ({"iss": "https://evil.test"}, "invalid_id_token"),
    ({"aud": "someone-else"}, "invalid_id_token"),
    ({"aud": [CLIENT_ID, "other"]}, "invalid_id_token"),          # several audiences without azp
    ({"nonce": "not-the-nonce"}, "invalid_id_token"),
    ({"nonce": None}, "invalid_id_token"),                        # nonce missing
    ({"exp": 1_000_000}, "invalid_id_token"),                     # expired
    ({"nbf": 9_999_999_999}, "invalid_id_token"),                 # not yet valid
    ({"iat": None}, "invalid_id_token"),
    ({"sub": None}, "invalid_id_token"),
    ({"_alg": "none"}, "invalid_id_token"),
    ({"_signing_key": RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)}, "invalid_id_token"),
])
def test_invalid_id_tokens_are_rejected_without_a_session(client, idp, factory, claims, code) -> None:
    invite(factory)
    cb, token = sign_in(client, idp, **claims)
    assert cb.status_code == 401 and cb.json()["error"]["code"] == code, cb.text
    assert token is None and n_sessions(factory) == 0


def test_multiple_audiences_are_accepted_only_when_authorized_for_this_client(client, idp, factory) -> None:
    invite(factory, role="viewer")
    cb, token = sign_in(client, idp, aud=[CLIENT_ID, "other"], azp=CLIENT_ID)
    assert cb.status_code == 302 and token


def test_callback_state_binding_and_replay(client, idp, factory) -> None:
    invite(factory)
    r = client.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"])
    bad = client.get("/api/auth/callback", params={"code": code, "state": state + "x"}, follow_redirects=False)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "state_mismatch"
    # the attempt was consumed by the failed try: even the right state cannot be replayed now
    again = client.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert again.status_code == 400 and again.json()["error"]["code"] in ("login_not_found", "login_not_bound")
    assert n_sessions(factory) == 0


def test_login_csrf_callback_without_the_browser_binding_is_refused(client, idp, factory, migrated) -> None:
    """An attacker who completes a login and sends the victim the callback URL: the victim's browser has no
    matching login cookie, so no session (attacker's account) is planted."""
    invite(factory)
    r = client.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"])
    with TestClient(client.app, base_url=PUBLIC) as victim:
        cb = victim.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert cb.status_code == 400 and cb.json()["error"]["code"] == "login_not_bound"
    assert n_sessions(factory) == 0


def test_expired_login_attempt_is_refused(client, idp, factory) -> None:
    invite(factory)
    r = client.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"])
    with session_scope(factory) as s:
        s.execute(update(LoginAttempt).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    cb = client.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert cb.status_code == 400 and cb.json()["error"]["code"] == "login_expired" and n_sessions(factory) == 0


@pytest.mark.parametrize("setup,expect_status,expect_code", [
    ("provider_error", 400, "provider_error"),
    ("missing_code", 400, "missing_code"),
    ("token_endpoint_error", 502, "token_exchange_failed"),
    ("no_id_token", 502, "token_exchange_failed"),
    ("wrong_code_verifier", 502, "token_exchange_failed"),
])
def test_bad_callbacks_and_token_endpoint_failures(client, idp, factory, setup, expect_status, expect_code) -> None:
    invite(factory)
    r = client.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"])
    params = {"code": code, "state": state}
    if setup == "provider_error":
        params = {"error": "access_denied", "state": state}
    elif setup == "missing_code":
        params = {"state": state}
    elif setup == "token_endpoint_error":
        idp.fail_token_endpoint = True
    elif setup == "no_id_token":
        idp.omit_id_token = True
    elif setup == "wrong_code_verifier":  # the provider's PKCE check fails if the verifier does not match
        idp.codes[code]["challenge"] = "A" * 43
    cb = client.get("/api/auth/callback", params=params, follow_redirects=False)
    assert cb.status_code == expect_status and cb.json()["error"]["code"] == expect_code, cb.text
    assert n_sessions(factory) == 0


def test_discovery_issuer_mismatch_blocks_sign_in(client, idp) -> None:
    idp.discovery_issuer = "https://mix-up.test"
    r = client.get("/api/auth/login", follow_redirects=False)
    assert r.status_code == 503 and r.json()["error"]["code"] == "issuer_mismatch"


# ---- access: membership or verified-email invitation ----------------------------------------------------------

def test_no_invitation_means_no_access_and_no_session(client, idp, factory) -> None:
    cb, token = sign_in(client, idp)
    assert cb.status_code == 403 and cb.json()["error"]["code"] == "no_access" and token is None
    assert n_sessions(factory) == 0


def test_invitation_requires_a_verified_email_and_is_single_use(client, idp, factory) -> None:
    invite(factory, role="approver")
    cb, token = sign_in(client, idp, email_verified=False)
    assert cb.status_code == 403 and token is None
    client.cookies.clear()
    cb, token = sign_in(client, idp, sub="user-2")  # same verified email, another account: accepts the invitation
    assert cb.status_code == 302 and token
    client.cookies.clear()
    cb, token = sign_in(client, idp, sub="user-3")  # the invitation is used up
    assert cb.status_code == 403 and token is None
    with session_scope(factory) as s:
        roles = {m.user_id: m.role for m in s.scalars(select(Membership))}
        assert list(roles.values()) == ["approver"]


# ---- session lifecycle -----------------------------------------------------------------------------------------

@pytest.fixture
def viewer(client, idp, factory) -> str:
    invite(factory, role="viewer")
    _, token = sign_in(client, idp)
    assert token
    return token


def test_absolute_expiry_idle_timeout_and_revocation(client, factory, viewer) -> None:
    h = token_hash(viewer)
    assert client.get("/api/traces").status_code == 200
    for change in ({"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
                   {"last_seen_at": datetime.now(UTC) - timedelta(hours=3)},
                   {"revoked_at": datetime.now(UTC), "revoked_reason": "logout"}):
        with session_scope(factory) as s:
            s.execute(update(AuthSession).where(AuthSession.token_hash == h).values(
                expires_at=datetime.now(UTC) + timedelta(hours=1), last_seen_at=datetime.now(UTC), revoked_at=None,
                revoked_reason=None))
            s.execute(update(AuthSession).where(AuthSession.token_hash == h).values(**change))
        r = client.get("/api/traces")
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthenticated", change


def test_disabling_a_user_revokes_their_sessions_at_once(client, factory, viewer) -> None:
    with session_scope(factory) as s:
        assert admin.disable_user(s, email="alice@example.com") == 1
    assert client.get("/api/traces").status_code == 401


def test_rotation_issues_a_new_cookie_and_retires_the_old_token_after_the_grace_window(client, factory, viewer) -> None:
    old = viewer
    with session_scope(factory) as s:
        s.execute(update(AuthSession).values(created_at=datetime.now(UTC) - timedelta(hours=1)))
    r = client.get("/api/traces")
    assert r.status_code == 200
    new = SimpleCookie(set_cookies(r)[SESSION_COOKIE])[SESSION_COOKIE].value
    assert new and new != old
    with session_scope(factory) as s:
        old_row, new_row = s.get(AuthSession, token_hash(old)), s.get(AuthSession, token_hash(new))
        assert old_row.revoked_reason == "rotated" and old_row.rotated_to == token_hash(new)  # type: ignore[union-attr]
        assert new_row.expires_at == old_row.expires_at  # type: ignore[union-attr]  # absolute lifetime kept
    stale = TestClient(client.app, base_url=PUBLIC)
    stale.cookies.set(SESSION_COOKIE, old)
    assert stale.get("/api/traces").status_code == 200  # in-flight requests within the grace window
    with session_scope(factory) as s:
        s.execute(update(AuthSession).where(AuthSession.token_hash == token_hash(old))
                  .values(revoked_at=datetime.now(UTC) - timedelta(seconds=ROTATION_GRACE_S + 1)))
    assert stale.get("/api/traces").status_code == 401
    assert client.get("/api/traces").status_code == 200  # the new token works


def test_logout_revokes_server_side_clears_the_cookie_and_ends_the_rotation_chain(client, factory, viewer) -> None:
    with session_scope(factory) as s:
        s.execute(update(AuthSession).values(created_at=datetime.now(UTC) - timedelta(hours=1)))
    client.get("/api/traces")  # rotates: the old token is in its grace window
    old_client = TestClient(client.app, base_url=PUBLIC)
    old_client.cookies.set(SESSION_COOKIE, viewer)
    r = client.post("/api/auth/logout", headers=SAME_ORIGIN)
    assert r.status_code == 200 and r.json()["session_revoked"] is True
    assert "Max-Age=0" in set_cookies(r)[SESSION_COOKIE]
    assert old_client.get("/api/traces").status_code == 401  # grace ended by logout
    stolen = TestClient(client.app, base_url=PUBLIC)  # a copied cookie is useless after logout
    stolen.cookies.set(SESSION_COOKIE, SimpleCookie(set_cookies(r)[SESSION_COOKIE])[SESSION_COOKIE].value or "x")
    assert stolen.get("/api/traces").status_code == 401


def test_logout_with_a_token_in_its_grace_window_also_ends_the_newer_token(client, factory, viewer) -> None:
    """Regression: the rotation chain is revoked in both directions."""
    with session_scope(factory) as s:
        s.execute(update(AuthSession).values(created_at=datetime.now(UTC) - timedelta(hours=1)))
    r = client.get("/api/traces")
    new = SimpleCookie(set_cookies(r)[SESSION_COOKIE])[SESSION_COOKIE].value
    old_client = TestClient(client.app, base_url=PUBLIC)
    old_client.cookies.set(SESSION_COOKIE, viewer)
    assert old_client.post("/api/auth/logout", headers=SAME_ORIGIN).json()["session_revoked"] is True
    newer = TestClient(client.app, base_url=PUBLIC)
    newer.cookies.set(SESSION_COOKIE, new)
    assert newer.get("/api/traces").status_code == 401


def test_logout_is_protected_against_cross_site_requests(client, viewer) -> None:
    for h in ({}, {"Origin": "https://evil.example"}, {"Origin": PUBLIC, "Sec-Fetch-Site": "cross-site"}):
        r = client.post("/api/auth/logout", headers=h)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_rejected", h
    assert client.get("/api/traces").status_code == 200  # still signed in


# ---- CSRF and roles on the API --------------------------------------------------------------------------------

@pytest.fixture
def as_role(client, idp, factory):
    def go(role: str) -> TestClient:
        client.cookies.clear()
        sub = f"user-{role}-{secrets.token_hex(3)}"
        email = f"{sub}@example.com"
        invite(factory, email=email, role=role)
        cb, token = sign_in(client, idp, sub=sub, email=email)
        assert cb.status_code == 302 and token, cb.text
        return client
    return go


def test_cookie_authenticated_writes_need_the_same_origin(as_role) -> None:
    c = as_role("operator")
    path = "/api/v3/optimizations/" + "0" * 32 + "/cancel"
    for h in ({}, {"Origin": "https://evil.example"}, {"Origin": "http://testserver"},
              {"Origin": PUBLIC, "Sec-Fetch-Site": "cross-site"}, {"Origin": PUBLIC, "Sec-Fetch-Site": "same-site"}):
        r = c.post(path, json={}, headers=h)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_rejected", (h, r.text)
    r = c.post(path, json={}, headers=SAME_ORIGIN)
    assert r.status_code not in (401, 403), r.text  # past authentication (the job does not exist)
    assert c.get("/api/traces").status_code == 200  # reads need no Origin


@pytest.mark.parametrize("role,can_operate,can_approve", [
    ("viewer", False, False), ("operator", True, False), ("approver", False, True), ("admin", True, True)])
def test_roles_are_enforced_per_scope(as_role, role, can_operate, can_approve, monkeypatch) -> None:
    # role enforcement is exercised on the built-in agents' approve routes, which oidc mode disables by default (S1.4)
    monkeypatch.setattr(get_settings(), "demo_agents", True)
    c = as_role(role)
    assert c.get("/api/traces").status_code == 200
    op = c.post("/api/v3/optimizations/" + "0" * 32 + "/cancel", json={}, headers=SAME_ORIGIN)
    assert (op.status_code != 403) is can_operate, op.text
    ap = c.post("/api/agents/research_agent/rollback", json={"to_version_id": "x", "expected_revision": 1},
                headers=SAME_ORIGIN)
    assert (ap.status_code != 403) is can_approve, ap.text
    ing = c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": "x", "agent_id": "a", "events": []},
                 headers=SAME_ORIGIN)
    assert ing.status_code == 403  # telemetry needs an API key, never a user session


def test_approvals_are_attributed_to_the_signed_in_user(as_role, factory, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "demo_agents", True)  # promotions exist for built-in agents only (S1.4)
    from app.db.models import AgentActiveConfig, AgentConfigVersion
    from app.registry import service as registry

    c = as_role("approver")
    with session_scope(factory) as s:
        act = s.get(AgentActiveConfig, "research_agent")
        base = s.get(AgentConfigVersion, act.version_id)  # type: ignore[union-attr]
        v, _ = registry.register_version(s, "research_agent", {**base.config, "top_k": 7}, source="manual", actor="t")  # type: ignore[union-attr]
        vid, rev = v.id, act.revision  # type: ignore[union-attr]
    r = c.post("/api/agents/research_agent/promotions", headers=SAME_ORIGIN,
               json={"version_id": vid, "expected_revision": rev, "actor": "mallory", "reason": "ok"})
    assert r.status_code == 200, r.text
    me = c.get("/api/auth/me").json()
    with session_scope(factory) as s:
        e = s.scalars(select(ConfigAuditEvent).where(ConfigAuditEvent.event == "promoted")
                      .order_by(ConfigAuditEvent.created_at.desc())).first()
    assert e is not None and e.actor == f"user:{me['user']['id']}"
    assert "self-declared actor 'mallory'" in (e.reason or "")


# ---- API keys in oidc mode, and unauthenticated access ----------------------------------------------------------

def test_unauthenticated_requests_get_401(client) -> None:
    assert client.get("/api/traces").status_code == 401
    assert client.get("/api/health").status_code == 200 and client.get("/api/ready").status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is False
    bogus = TestClient(client.app, base_url=PUBLIC)
    bogus.cookies.set(SESSION_COOKIE, secrets.token_urlsafe(32))
    assert bogus.get("/api/traces").status_code == 401


def test_machine_keys_keep_working_but_cannot_approve_and_the_web_key_is_refused(client, factory) -> None:
    from app import keys as key_admin

    with session_scope(factory) as s:
        unbound = create_key(s, "sdk-legacy", ["ingest", "read"])
        sdk = key_admin.create_key(s, name="sdk", key_type="sdk", sources=["sdk-x"]).secret  # S1.2: source-bound
        reader = key_admin.create_key(s, name="reader", key_type="service", sources=[], scopes=["read"]).secret
        approver_key = create_key(s, "ops-bot", ["read", "approve"])
        web = create_key(s, "web-proxy", ["read", "ingest", "operate", "approve"])
    ingest = {"schema_version": "3.0", "source": "sdk-x", "agent_id": "ext_agent", "events": []}
    assert client.post("/api/v3/ingest", json=ingest, headers={"Authorization": f"Bearer {sdk}"}).status_code == 202
    # S1.2: in oidc mode an unbound legacy key can no longer ingest
    r = client.post("/api/v3/ingest", json=ingest, headers={"Authorization": f"Bearer {unbound}"})
    assert r.status_code == 403 and "not bound to any source" in r.json()["error"]["message"]
    assert client.get("/api/traces", headers={"Authorization": f"Bearer {reader}"}).status_code == 200
    r = client.post("/api/agents/research_agent/rollback", json={"to_version_id": "x", "expected_revision": 1},
                    headers={"Authorization": f"Bearer {approver_key}"})
    assert r.status_code == 403 and "signed-in user" in r.json()["error"]["message"]
    r = client.get("/api/traces", headers={"Authorization": f"Bearer {web}"})
    assert r.status_code == 403 and "web key" in r.json()["error"]["message"]


# ---- safe redirects, startup guard, admin CLI, other modes unchanged ----------------------------------------------

@pytest.mark.parametrize("nxt,expect", [("/runs?agent=x", "/runs?agent=x"), ("//evil.example", "/"),
                                        ("https://evil.example", "/"), ("/\\evil.example", "/"), ("", "/"),
                                        ("javascript:alert(1)", "/")])
def test_return_path_after_sign_in_is_always_same_origin(client, idp, factory, nxt, expect) -> None:
    invite(factory, role="viewer")
    cb, _ = sign_in(client, idp, next_path=nxt)
    assert cb.status_code == 302 and cb.headers["location"] == expect


@pytest.mark.parametrize("override,ok", [
    ({}, True),
    ({"oidc_issuer": "http://idp.example"}, False),
    ({"public_url": "http://agenttrace.example"}, False),
    ({"oidc_client_secret": None}, False),
    ({"oidc_client_id": None}, False),
    ({"oidc_issuer": "http://localhost:8080", "public_url": "http://localhost:3000"}, False),
    ({"oidc_issuer": "http://localhost:8080", "public_url": "http://localhost:3000", "oidc_allow_insecure_localhost": True}, True),
])
def test_oidc_mode_refuses_to_start_when_misconfigured(override, ok) -> None:
    base = {"auth_mode": "oidc", "oidc_issuer": ISSUER, "oidc_client_id": CLIENT_ID,
            "oidc_client_secret": SecretStr(CLIENT_SECRET), "public_url": PUBLIC}
    s = Settings(_env_file=None, **{**base, **override})
    if ok:
        validate_auth_settings(s)
    else:
        with pytest.raises(RuntimeError, match="oidc auth mode is misconfigured"):
            validate_auth_settings(s)


def test_admin_bootstrap_is_idempotent_and_allows_one_workspace(factory, workspace) -> None:
    with session_scope(factory) as s:
        assert admin.bootstrap(s, org_name="Acme", workspace_id="acme", workspace_name="Acme") == "unchanged"
        with pytest.raises(admin.AdminError, match="one workspace per deployment"):
            admin.bootstrap(s, org_name="Other", workspace_id="other", workspace_name="Other")
        with pytest.raises(admin.AdminError):
            admin.invite(s, email="x@example.com", role="superuser")


def test_local_and_token_modes_are_unchanged(factory, migrated, monkeypatch) -> None:
    assert get_settings().auth_mode == "local"
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        assert c.get("/api/traces").status_code == 200  # loopback, no login
        assert c.get("/api/auth/login", follow_redirects=False).status_code == 404
        # the S1.1 fields are unchanged; S1.3a only adds display fields (scopes, can_admin, session)
        assert c.get("/api/auth/me").json() == {"mode": "local", "authenticated": True, "user": None, "role": None,
                                                 "workspace_id": "default", "scopes": ["approve", "operate", "read"],
                                                 "can_admin": False, "session": None,
                                                 "features": {"demo_agents": True, "model_features": True}}  # S1.4 (+P4-C, additive)
        assert c.get("/api/admin/members").status_code == 404  # administration API is oidc-only
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with session_scope(factory) as s:
        key = create_key(s, "k", ["read", "approve"])
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        assert c.get("/api/traces").status_code == 401
        assert c.get("/api/traces", headers={"Authorization": f"Bearer {key}"}).status_code == 200
        # token mode still lets a key approve (unchanged); only oidc mode requires a person
        r = c.post("/api/agents/research_agent/rollback", json={"to_version_id": "x", "expected_revision": 1},
                   headers={"Authorization": f"Bearer {key}"})
        assert r.status_code != 403
    with session_scope(factory) as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0


# ---- pre-push review regressions -------------------------------------------------------------------------------------

def test_concurrent_rotation_never_forks_a_session_family(client, factory, viewer) -> None:
    """Two requests that both see a session due for rotation: exactly one successor token exists afterwards."""
    import threading

    from app.auth.sessions import resolve_session

    with session_scope(factory) as s:
        s.execute(update(AuthSession).values(created_at=datetime.now(UTC) - timedelta(hours=1)))
        family = s.scalar(select(AuthSession.family_id))
    barrier, results = threading.Barrier(2), []

    def hit() -> None:
        barrier.wait()
        with session_scope(factory) as s:
            r = resolve_session(s, get_settings(), viewer)
            results.append(r is not None and r.rotated_token)

    threads = [threading.Thread(target=hit) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    with session_scope(factory) as s:
        live = s.scalars(select(AuthSession).where(AuthSession.family_id == family, AuthSession.revoked_at.is_(None))).all()
    assert len(live) == 1, results  # one live token, never two
    assert sorted(bool(r) for r in results) == [False, True]  # one request rotated; the other used the grace window


def test_logout_revokes_every_token_in_the_family(client, factory, viewer) -> None:
    tokens = [viewer]
    for _ in range(2):  # rotate twice: three tokens in one family
        with session_scope(factory) as s:
            s.execute(update(AuthSession).where(AuthSession.revoked_at.is_(None))
                      .values(created_at=datetime.now(UTC) - timedelta(hours=1)))
        r = client.get("/api/traces")
        tokens.append(SimpleCookie(set_cookies(r)[SESSION_COOKIE])[SESSION_COOKIE].value)
    with session_scope(factory) as s:
        assert len({x.family_id for x in s.scalars(select(AuthSession))}) == 1
    middle = TestClient(client.app, base_url=PUBLIC)
    middle.cookies.set(SESSION_COOKIE, tokens[1])
    assert middle.post("/api/auth/logout", headers=SAME_ORIGIN).status_code == 200
    for tok in tokens:
        c = TestClient(client.app, base_url=PUBLIC)
        c.cookies.set(SESSION_COOKIE, tok)
        assert c.get("/api/traces").status_code == 401
    with session_scope(factory) as s:
        assert {x.revoked_reason for x in s.scalars(select(AuthSession))} == {"logout"}


def test_signing_in_again_revokes_the_session_this_browser_already_had(client, idp, factory) -> None:
    invite(factory, email="alice@example.com", role="viewer")
    invite(factory, email="bob@example.com", role="viewer")
    _, first = sign_in(client, idp)
    _, second = sign_in(client, idp, sub="user-bob", email="bob@example.com")  # same browser, still holding `first`
    assert first and second and first != second
    stale = TestClient(client.app, base_url=PUBLIC)
    stale.cookies.set(SESSION_COOKIE, first)
    assert stale.get("/api/traces").status_code == 401
    with session_scope(factory) as s:
        assert s.get(AuthSession, token_hash(first)).revoked_reason == "replaced"  # type: ignore[union-attr]


@pytest.mark.parametrize("issuer,public", [("https://idp.example", "http://localhost:3000"),
                                           ("http://localhost:8080", "https://agenttrace.example"),
                                           ("https://idp.example", "https://agenttrace.example")])
def test_the_localhost_testing_exception_cannot_be_enabled_on_a_real_deployment(issuer, public) -> None:
    s = Settings(_env_file=None, auth_mode="oidc", oidc_issuer=issuer, oidc_client_id=CLIENT_ID,
                 oidc_client_secret=SecretStr(CLIENT_SECRET), public_url=public, oidc_allow_insecure_localhost=True)
    with pytest.raises(RuntimeError, match="only allowed when"):
        validate_auth_settings(s)


def test_api_keys_are_refused_on_proxied_browser_requests_in_oidc_mode(client, factory) -> None:
    """Whatever its name or scopes, a key the UI proxy attached cannot stand in for a user's session."""
    with session_scope(factory) as s:
        renamed = create_key(s, "not-the-web-key", ["read", "ingest", "operate"])
    marker = {"x-agenttrace-client": "web"}
    r = client.get("/api/traces", headers={"Authorization": f"Bearer {renamed}", **marker})
    assert r.status_code == 403 and "signed-in session" in r.json()["error"]["message"]
    # the same key used directly by a machine client keeps working
    assert client.get("/api/traces", headers={"Authorization": f"Bearer {renamed}"}).status_code == 200


def test_the_proxy_marker_changes_nothing_in_token_mode(factory, migrated, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with session_scope(factory) as s:
        web = create_key(s, "web-proxy", ["read"])
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:  # the Compose stack
        r = c.get("/api/traces", headers={"Authorization": f"Bearer {web}", "x-agenttrace-client": "web"})
        assert r.status_code == 200


# ---- S1.3b: browser sign-in failures land on the sign-in page --------------------------------------------------------

def test_browser_sign_in_failures_redirect_to_the_sign_in_page_with_a_code_only(client, idp, factory) -> None:
    html = {"Accept": "text/html,application/xhtml+xml"}
    r = client.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"], email="nobody@example.com")  # no invitation
    cb = client.get("/api/auth/callback", params={"code": code, "state": state}, headers=html, follow_redirects=False)
    assert cb.status_code == 303 and cb.headers["location"] == "/signin?error=no_access"
    assert cb.headers["cache-control"] == "no-store" and SESSION_COOKIE not in set_cookies(cb)
    replay = client.get("/api/auth/callback", params={"code": code, "state": state}, headers=html, follow_redirects=False)
    assert replay.headers["location"] == "/signin?error=login_not_bound"  # the attempt was consumed
    # API clients (and the S1.1 contract) still get the JSON error
    r = client.get("/api/auth/login", follow_redirects=False)
    code, state = idp.authorize(r.headers["location"], email="nobody@example.com")
    cb = client.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert cb.status_code == 403 and cb.json()["error"]["code"] == "no_access"


def test_demo_agents_are_off_by_default_in_oidc_mode(as_role) -> None:
    """S1.4: an authenticated deployment does not offer the built-in demo agents unless explicitly enabled."""
    c = as_role("admin")
    r = c.post("/api/agents/research_agent/rollback", json={"to_version_id": "x", "expected_revision": 1},
               headers=SAME_ORIGIN)
    assert r.status_code == 403 and r.json()["error"]["code"] == "demo_disabled"
    assert c.get("/api/auth/me").json()["features"]["demo_agents"] is False
