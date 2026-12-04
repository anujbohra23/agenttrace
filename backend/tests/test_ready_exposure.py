"""P5 security: what ``GET /api/ready`` reveals, and to whom.

The pilot edge forwards ``/api/ready`` to the API with ``X-Forwarded-For``; these tests send that header to stand in for
an internet caller. Operators (local mode, direct in-container loopback, a signed-in administrator, unbound
service/legacy keys) get every check; signed-in members and source-bound keys get booleans; anyone else gets
``{"ready": ...}``. The status code never depends on the caller."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import keys as key_admin
from app.api import routes_system
from app.auth.sessions import SESSION_COOKIE, token_hash
from app.core.config import get_settings
from app.db.models import ApiKey, AuthSession
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import WEB_PROXY_KEY_NAME, create_key
from tests import test_auth_oidc as oidc_tests
from tests.test_auth_oidc import PUBLIC, invite, sign_in

idp, workspace, client = oidc_tests.idp, oidc_tests.workspace, oidc_tests.client  # fixtures (oidc mode)

EDGE = {"X-Forwarded-For": "203.0.113.7", "X-Real-IP": "203.0.113.7"}  # what nginx adds to every request
# Values that must never reach an anonymous or member caller: provider, installed models, schema revision, worker
# identity, errors. (Check *names* such as "llm_provider" are not secret; members see them with a boolean each.)
INTERNAL = ("ollama", "qwen", "secret-local-model", "default_model", "\"head\"", "\"current\"", "worker_id",
            "\"workers\"", "lanes", "queue", "error", "loaded", "embedder")


class _Provider:
    def list_models(self, timeout_s: float = 2.0) -> list[str]:
        return ["qwen2.5:7b-instruct", "secret-local-model:latest"]


@pytest.fixture(autouse=True)
def provider_up(monkeypatch):
    """A reachable provider with installed models: the case where leaking them matters."""
    monkeypatch.setattr(routes_system, "get_provider", lambda: _Provider())


def _session(client: TestClient, idp, factory, role: str, sub: str) -> dict[str, str]:
    client.cookies.clear()
    invite(factory, email=f"{sub}@example.com", role=role)
    cb, token = sign_in(client, idp, sub=sub, email=f"{sub}@example.com")
    assert cb.status_code == 302 and token, cb.text
    client.cookies.clear()
    return {SESSION_COOKIE: token}


def _get(client: TestClient, headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None):
    client.cookies.clear()
    for k, v in (cookies or {}).items():
        client.cookies.set(k, v)
    try:
        return client.get("/api/ready", headers={**EDGE, **(headers or {})})
    finally:
        client.cookies.clear()


def _assert_public(r, ready: bool = True) -> None:
    assert r.json() == {"ready": ready}, r.text


def _assert_member(r) -> None:
    body = r.json()
    assert set(body) == {"ready", "model_features", "can_run_agents", "can_process_jobs", "checks"}, body
    assert all(v == {"ok": v["ok"]} and isinstance(v["ok"], bool) for v in body["checks"].values()), body
    low = json.dumps(body).lower()
    assert not [s for s in INTERNAL if s in low], body
    assert body["checks"].keys() == {"database", "migrations", "llm_provider", "retrieval_models", "worker"}


def _assert_full(r) -> None:
    c = r.json()["checks"]
    assert c["llm_provider"]["models"] and "head" in c["migrations"] and "worker" in c, r.text


# ---- oidc (the pilot) ------------------------------------------------------------------------------------------------

def test_anonymous_internet_callers_learn_only_whether_the_service_is_ready(client) -> None:
    r = _get(client)
    assert r.status_code == 200
    _assert_public(r)
    assert not [s for s in INTERNAL if s in r.text.lower()]


@pytest.mark.parametrize("spoof", [
    {"X-Forwarded-For": "127.0.0.1"},                  # claiming to be loopback through the edge
    {"X-Agenttrace-Client": "web"},                    # pretending to be the UI's proxy
    {"Authorization": "Bearer atk_not-a-real-key"},    # an unknown key
    {"Authorization": "Basic YWRtaW46YWRtaW4="},       # not a bearer key at all
])
def test_spoofed_headers_and_unknown_credentials_get_the_public_view(client, spoof) -> None:
    _assert_public(_get(client, headers=spoof))


def test_a_forged_or_expired_session_cookie_gets_the_public_view(client, idp, factory) -> None:
    _assert_public(_get(client, cookies={SESSION_COOKIE: "forged-token"}))
    cookies = _session(client, idp, factory, "admin", "adm-expired")
    with session_scope(factory) as s:
        sess = s.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash(cookies[SESSION_COOKIE])))
        sess.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    _assert_public(_get(client, cookies=cookies))


def test_signed_in_members_get_booleans_only(client, idp, factory) -> None:
    for role in ("viewer", "operator", "approver"):
        r = _get(client, cookies=_session(client, idp, factory, role, f"m-{role}"))
        assert r.status_code == 200
        _assert_member(r)
        assert r.json()["checks"]["llm_provider"]["ok"] is True


def test_signed_in_administrators_get_the_full_report(client, idp, factory) -> None:
    _assert_full(_get(client, cookies=_session(client, idp, factory, "admin", "adm-1")))


def test_source_bound_keys_get_booleans_and_service_keys_the_full_report(client, factory) -> None:
    with session_scope(factory) as s:
        sdk = key_admin.create_key(s, name="sdk-a", key_type="sdk", sources=["tester-a"]).secret
        runner = key_admin.create_key(s, name="run-a", key_type="runner", sources=["tester-a"]).secret
        service = key_admin.create_key(s, name="ops", key_type="service", sources=[]).secret
        revoked = key_admin.create_key(s, name="old", key_type="service", sources=[]).secret
        s.flush()
        s.scalar(select(ApiKey).where(ApiKey.name == "old")).revoked_at = datetime.now(UTC)
    _assert_member(_get(client, headers={"Authorization": f"Bearer {sdk}"}))
    _assert_member(_get(client, headers={"Authorization": f"Bearer {runner}"}))
    _assert_full(_get(client, headers={"Authorization": f"Bearer {service}"}))
    _assert_public(_get(client, headers={"Authorization": f"Bearer {revoked}"}))


def test_the_ui_proxy_key_never_lends_operator_detail_to_a_browser_in_oidc_mode(client, factory) -> None:
    with session_scope(factory) as s:
        raw = create_key(s, WEB_PROXY_KEY_NAME, ["read", "operate"])
    _assert_public(_get(client, headers={"Authorization": f"Bearer {raw}", "X-Agenttrace-Client": "web"}))
    _assert_public(_get(client, headers={"Authorization": f"Bearer {raw}"}))


def test_direct_loopback_calls_inside_the_container_keep_the_full_report(client) -> None:
    """Container health checks, `docker compose exec api ...` and the smoke scripts: no relay headers."""
    r = client.get("/api/ready")
    assert r.status_code == 200
    _assert_full(r)


def test_the_status_code_is_the_same_for_every_caller(client, idp, factory, monkeypatch) -> None:
    admin = _session(client, idp, factory, "admin", "adm-503")
    member = _session(client, idp, factory, "operator", "op-503")

    def down(_engine) -> None:
        raise RuntimeError("connection refused to db:5432 (password=hunter2)")

    monkeypatch.setattr(routes_system, "check_database", down)
    anon = _get(client)
    assert anon.status_code == 503
    _assert_public(anon, ready=False)
    assert "hunter2" not in anon.text and "5432" not in anon.text
    m = _get(client, cookies=member)
    assert m.status_code == 503 and m.json()["ready"] is False and "hunter2" not in m.text
    assert _get(client, cookies=admin).status_code == 503


def test_polling_readiness_neither_extends_the_idle_timeout_nor_rotates_the_session(client, idp, factory) -> None:
    cookies = _session(client, idp, factory, "admin", "adm-poll")
    h = token_hash(cookies[SESSION_COOKIE])
    old = datetime.now(UTC) - timedelta(minutes=30)  # past the touch interval and the rotation age, within idle
    with session_scope(factory) as s:
        sess = s.scalar(select(AuthSession).where(AuthSession.token_hash == h))
        sess.last_seen_at = sess.created_at = old
        before = s.scalar(select(func.count()).select_from(AuthSession))
    r = _get(client, cookies=cookies)
    _assert_full(r)
    assert SESSION_COOKIE not in r.headers.get("set-cookie", "")
    with session_scope(factory) as s:
        sess = s.scalar(select(AuthSession).where(AuthSession.token_hash == h))
        assert sess.last_seen_at == old and sess.revoked_at is None
        assert s.scalar(select(func.count()).select_from(AuthSession)) == before


# ---- model features (P5): provider connectivity is not feature availability ------------------------------------------

def test_with_model_features_off_agents_cannot_run_although_the_provider_is_reachable(client, idp, factory,
                                                                                      monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "model_features", False)
    full = client.get("/api/ready").json()
    assert full["model_features"] is False and full["can_run_agents"] is False
    assert full["checks"]["llm_provider"]["ok"] is True  # connectivity is still reported, separately
    member = _get(client, cookies=_session(client, idp, factory, "operator", "op-mf")).json()
    assert member["model_features"] is False and member["can_run_agents"] is False


def test_with_model_features_on_agents_can_run_when_the_provider_is_reachable(client) -> None:
    body = client.get("/api/ready").json()
    assert body["model_features"] is True and body["can_run_agents"] is True


# ---- token mode (the Compose development stack) ---------------------------------------------------------------------

def test_token_mode_anonymous_relayed_callers_get_the_public_view(migrated, factory, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with session_scope(factory) as s:
        raw = create_key(s, WEB_PROXY_KEY_NAME, ["read", "operate"])
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated), base_url=PUBLIC) as c:
        _assert_public(_get(c))
        _assert_full(_get(c, headers={"Authorization": f"Bearer {raw}", "X-Agenttrace-Client": "web"}))
