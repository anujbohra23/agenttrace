"""P4-C: source-scoped pilot members, their own-source keys, and the model-features switch.

Two testers (``src-a`` and ``src-b``) sign in through the fake OIDC provider (tests/oidc_fake.py). Each must see only
records of their own source: another source's record is answered like a missing one (404, or absent from a list), a
write naming another source is refused, and every route that is not source-aware is refused before it runs."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import admin
from app import keys as key_admin
from app.auth import admin_service as svc
from app.auth.scope import path_allowed
from app.core.config import get_settings
from app.db.models import AdminAuditEvent, ApiKey, Membership
from app.db.session import session_scope
from app.main import create_app
from tests.test_auth_oidc import SAME_ORIGIN, client, idp, sign_in, workspace  # noqa: F401 - fixtures

pytestmark = pytest.mark.db
A, B = "src-a", "src-b"
T0 = datetime(2026, 11, 1, tzinfo=UTC)


def ingest(c: TestClient, secret: str, source: str, agent: str) -> str:
    tid = uuid.uuid4().hex
    r = c.post("/api/v3/ingest", headers={"Authorization": f"Bearer {secret}"}, json={
        "schema_version": "3.0", "source": source, "agent_id": agent, "events": [
            {"type": "run", "event_id": f"run-{tid}", "trace_id": tid, "agent_id": agent, "status": "completed",
             "started_at": T0.isoformat(), "ended_at": (T0 + timedelta(seconds=1)).isoformat()}]})
    assert r.status_code == 202, r.text
    return tid


def session_for(c: TestClient, provider: Any, factory: Any, email: str, role: str,
                sources: list[str] | None) -> TestClient:
    with session_scope(factory) as s:
        admin.invite(s, email=email, role=role, sources=sources)
    c.cookies.clear()
    cb, token = sign_in(c, provider, sub=f"sub-{email}", email=email)
    assert cb.status_code == 302 and token, cb.text
    return c


@pytest.fixture
def world(client, idp, factory, monkeypatch):  # noqa: F811
    """Isolation "source"; two sdk keys (one per source) each ingest one trace for their own agent."""
    monkeypatch.setattr(get_settings(), "member_isolation", "source")
    with session_scope(factory) as s:
        ka = key_admin.create_key(s, name="sdk-a", key_type="sdk", sources=[A]).secret
        kb = key_admin.create_key(s, name="sdk-b", key_type="sdk", sources=[B]).secret
    ta, tb = ingest(client, ka, A, "agent-a"), ingest(client, kb, B, "agent-b")
    return {"c": client, "idp": idp, "factory": factory, "ta": ta, "tb": tb}


def as_member(w: dict[str, Any], who: str, sources: list[str] | None = None, role: str = "operator") -> TestClient:
    return session_for(w["c"], w["idp"], w["factory"], f"{who}@example.com", role, sources)


# ---- invitations and sign-in ------------------------------------------------------------------------------------

def test_with_source_isolation_members_need_sources_and_admins_never_have_them(world) -> None:
    f = world["factory"]
    with session_scope(f) as s, pytest.raises(admin.AdminError, match="sources_required"):
        admin.invite(s, email="x@example.com", role="operator")
    with session_scope(f) as s, pytest.raises(admin.AdminError, match="admin_not_scoped"):
        admin.invite(s, email="y@example.com", role="admin", sources=[A])
    with session_scope(f) as s, pytest.raises(admin.AdminError, match="invalid_sources"):
        admin.invite(s, email="z@example.com", role="viewer", sources=["bad source!"])


def test_a_member_left_without_sources_is_refused_at_sign_in_and_on_every_request(world, monkeypatch) -> None:
    c, f = world["c"], world["factory"]
    monkeypatch.setattr(get_settings(), "member_isolation", "workspace")
    with session_scope(f) as s:
        admin.invite(s, email="old@example.com", role="viewer")  # invited before isolation was switched on
    monkeypatch.setattr(get_settings(), "member_isolation", "source")
    c.cookies.clear()
    cb, token = sign_in(c, world["idp"], sub="sub-old", email="old@example.com")
    assert cb.status_code in (302, 403) and token is None
    assert "no_sources_assigned" in (cb.headers.get("location", "") + cb.text)
    # a session that predates the switch is refused too (fail closed, not the whole workspace)
    monkeypatch.setattr(get_settings(), "member_isolation", "workspace")
    c.cookies.clear()
    cb, token = sign_in(c, world["idp"], sub="sub-old", email="old@example.com")
    assert token
    assert c.get("/api/traces").status_code == 200
    monkeypatch.setattr(get_settings(), "member_isolation", "source")
    r = c.get("/api/traces")
    assert r.status_code == 403 and r.json()["error"]["code"] == "no_sources_assigned"


def test_me_reports_the_members_sources(world) -> None:
    c = as_member(world, "alice", [A])
    me = c.get("/api/auth/me").json()
    assert me["sources"] == [A] and me["member_isolation"] == "source"
    assert c.get("/api/v3/member/sources").json() == {"sources": [A], "scoped": True}


# ---- the isolation matrix ---------------------------------------------------------------------------------------

def test_traces_and_agents_of_another_source_are_invisible(world) -> None:
    c = as_member(world, "alice", [A])
    ids = {t["trace_id"] for t in c.get("/api/traces").json()["items"]}
    assert world["ta"] in ids and world["tb"] not in ids
    assert c.get(f"/api/traces/{world['ta']}").status_code == 200
    for path in (f"/api/traces/{world['tb']}", f"/api/v3/traces/{world['tb']}/events",
                 f"/api/v3/traces/{world['tb']}/findings", f"/api/v3/traces/{world['tb']}/evaluation-runs",
                 "/api/v3/agents/agent-b"):
        assert c.get(path).status_code == 404, path  # exactly like a record that does not exist
    agents = {a["agent_id"] for a in c.get("/api/v3/agents").json()["items"]}
    assert "agent-b" not in agents
    r = c.get("/api/v3/onboarding/status", params={"source": B, "agent_id": "agent-b"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "source_not_assigned"
    # the other tester sees the mirror image
    c = as_member(world, "bob", [B])
    ids = {t["trace_id"] for t in c.get("/api/traces").json()["items"]}
    assert world["tb"] in ids and world["ta"] not in ids


def test_datasets_suites_and_gates_are_per_source(world) -> None:
    c = as_member(world, "alice", [A])
    made = {}
    for kind in ("datasets", "suites", "gates"):
        r = c.post(f"/api/v3/{kind}", json={"name": f"{kind}-a", "agent_id": "agent-a", "source": A}, headers=SAME_ORIGIN)
        assert r.status_code == 201, r.text
        made[kind] = r.json()["id"]
        r = c.post(f"/api/v3/{kind}", json={"name": f"{kind}-x", "agent_id": "agent-b", "source": B}, headers=SAME_ORIGIN)
        assert r.status_code == 403 and r.json()["error"]["code"] == "source_not_assigned", (kind, r.text)
    c = as_member(world, "bob", [B])
    for kind, rid in made.items():
        assert rid not in {x["id"] for x in c.get(f"/api/v3/{kind}").json()["items"]}, kind
        assert c.get(f"/api/v3/{kind}/{rid}").status_code == 404, kind
        assert c.get(f"/api/v3/{kind}/{rid}/versions").status_code == 404, kind


def test_improvement_and_release_lists_hold_only_the_members_source(world) -> None:
    c = as_member(world, "alice", [A])
    for path in ("/api/v3/evaluations", "/api/v3/verdicts", "/api/v3/agent-diagnoses", "/api/v3/proposal-generations",
                 "/api/v3/proposals", "/api/v3/improvement-experiments", "/api/v3/improvement-loops",
                 "/api/v3/heldout-validations", "/api/v3/release-proposals"):
        r = c.get(path)
        assert r.status_code == 200, (path, r.text)
        assert all(x.get("source") in (A, None) for x in r.json()["items"]), path
    assert c.get("/api/v3/agents/agent-b/configurations", params={"source": B}).json()["items"] == []
    r = c.get("/api/v3/released-configurations", params={"agent_id": "agent-b", "source": B})
    assert r.status_code == 403 and r.json()["error"]["code"] == "source_not_assigned"


def test_a_scoped_viewer_still_has_only_viewer_rights(world) -> None:
    c = as_member(world, "vera", [A], role="viewer")
    assert c.get("/api/traces").status_code == 200
    r = c.post("/api/v3/datasets", json={"name": "d", "agent_id": "agent-a", "source": A}, headers=SAME_ORIGIN)
    assert r.status_code == 403


def test_admins_are_never_scoped(world) -> None:
    c = as_member(world, "root", None, role="admin")
    ids = {t["trace_id"] for t in c.get("/api/traces").json()["items"]}
    assert {world["ta"], world["tb"]} <= ids
    assert c.get("/api/admin/members").status_code == 200


# ---- deny by default --------------------------------------------------------------------------------------------

_PARAM = re.compile(r"{([^}:]+)(:[^}]+)?}")
_SAMPLE = {"span_id": "0" * 16, "version": "1", "agent_id": "agent-a", "name": "x", "kind": "x"}


def _concrete(path: str) -> str:
    return _PARAM.sub(lambda m: _SAMPLE.get(m.group(1), "0" * 32), path)


def _api_routes(app: Any) -> list[tuple[str, str]]:
    """(method, full path) of every API route (the OpenAPI schema holds included routers' prefixes)."""
    return [(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops if m.upper() in _METHODS]


_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


PUBLIC_PREFIXES = ("/api/auth/", "/api/health", "/api/ready", "/api/live", "/api/version")


@pytest.mark.parametrize("role", ["operator", "approver"])
def test_every_route_outside_the_allowlist_refuses_a_scoped_member(world, role) -> None:
    """Deny by default: a route that has not been made source-aware (and listed in app.auth.scope.ALLOWED) is refused
    to a scoped member before it runs (by the scope layer, or earlier by the role layer: ``forbidden``). A new route
    therefore never leaks another source's records by accident."""
    c = as_member(world, f"m-{role}", [A], role=role)
    leaked = []
    checked = 0
    for method, route_path in _api_routes(c.app):
        if not route_path.startswith("/api") or route_path.startswith(PUBLIC_PREFIXES):
            continue
        path = _concrete(route_path)
        if path_allowed(method, path):
            continue
        checked += 1
        r = c.request(method, path, headers=SAME_ORIGIN, json={})
        code = r.json().get("error", {}).get("code") if r.headers.get("content-type", "").startswith(
            "application/json") else None
        if not (r.status_code == 403 and code in ("outside_member_scope", "forbidden", "demo_disabled")):
            leaked.append((method, route_path, r.status_code, code))
    assert checked > 100
    assert leaked == [], "\n".join(map(str, leaked))


def test_allowlisted_patterns_match_real_routes() -> None:
    """Every ALLOWED entry corresponds to at least one route (no dead or mistyped entries)."""
    from app.auth.scope import ALLOWED

    app = create_app(start_worker=False, warm=False)
    concrete = [(m, _concrete(p)) for m, p in _api_routes(app)]
    for methods, rx in ALLOWED:
        assert any(m in methods and rx.match(p) for m, p in concrete), rx.pattern


# ---- own-source keys --------------------------------------------------------------------------------------------

def test_members_manage_keys_for_their_own_sources_only(world) -> None:
    c = as_member(world, "alice", [A])
    r = c.post("/api/v3/member/keys", json={"name": "alice-sdk", "type": "sdk", "sources": [A]}, headers=SAME_ORIGIN)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["secret"].startswith("atk_") and body["key"]["sources"] == [A] and body["key"]["expires_at"]
    assert r.headers["cache-control"] == "no-store"
    kid = body["key"]["id"]
    for bad, code in (({"name": "k2", "type": "sdk", "sources": [B]}, "source_not_assigned"),
                      ({"name": "k3", "type": "sdk", "sources": [A, B]}, "source_not_assigned"),
                      ({"name": "k4", "type": "service", "sources": [A]}, "invalid_key"),
                      ({"name": "k5", "type": "sdk", "sources": [A], "expires_days": 365}, "invalid_key")):
        r = c.post("/api/v3/member/keys", json=bad, headers=SAME_ORIGIN)
        assert r.status_code in (403, 422) and r.json()["error"]["code"] == code, (bad, r.text)
    r = c.post("/api/v3/member/keys", json={"name": "k6", "type": "sdk", "sources": [A], "scopes": ["approve"]},
               headers=SAME_ORIGIN)
    assert r.status_code == 422  # no scopes field: a member key holds the type's default scopes only
    mine = {k["id"] for k in c.get("/api/v3/member/keys").json()["items"]}
    assert kid in mine
    with session_scope(world["factory"]) as s:
        other = s.scalar(select(ApiKey.id).where(ApiKey.name == "sdk-b"))
    assert other not in mine
    # another source's key is answered like a missing one
    assert c.post(f"/api/v3/member/keys/{other}/revoke", headers=SAME_ORIGIN).status_code == 404
    assert c.post(f"/api/v3/member/keys/{other}/rotate", headers=SAME_ORIGIN).status_code == 404
    rot = c.post(f"/api/v3/member/keys/{kid}/rotate", json={"grace_hours": 0}, headers=SAME_ORIGIN)
    assert rot.status_code == 200 and rot.json()["key"]["rotated_from"] == kid
    assert c.post(f"/api/v3/member/keys/{rot.json()['key']['id']}/revoke", headers=SAME_ORIGIN).status_code == 200
    with session_scope(world["factory"]) as s:
        acts = [e.action for e in s.scalars(select(AdminAuditEvent).where(AdminAuditEvent.action.like("member_key.%"),
                                                                          AdminAuditEvent.outcome == "ok"))]
    assert sorted(set(acts)) == ["member_key.created", "member_key.revoked", "member_key.rotated"]
    # a key made here ingests only into its source
    sec = c.post("/api/v3/member/keys", json={"name": "alice-2", "type": "sdk", "sources": [A]},
                 headers=SAME_ORIGIN).json()["secret"]
    ok = world["c"].post("/api/v3/ingest", headers={"Authorization": f"Bearer {sec}"},
                         json={"schema_version": "3.0", "source": B, "agent_id": "agent-b", "events": []})
    assert ok.status_code == 403


def test_member_keys_need_a_recent_sign_in_and_are_refused_to_admins(world, monkeypatch) -> None:
    c = as_member(world, "alice", [A])
    window = get_settings().admin_reauth_window_s
    monkeypatch.setattr(get_settings(), "admin_reauth_window_s", 0)
    r = c.post("/api/v3/member/keys", json={"name": "late", "type": "sdk", "sources": [A]}, headers=SAME_ORIGIN)
    assert r.status_code == 403 and r.json()["error"]["code"] == "reauth_required"
    monkeypatch.setattr(get_settings(), "admin_reauth_window_s", window)
    c = as_member(world, "root", None, role="admin")
    r = c.get("/api/v3/member/keys")
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_a_scoped_member"


def test_member_keys_refuse_cross_site_writes(world) -> None:
    c = as_member(world, "alice", [A])
    r = c.post("/api/v3/member/keys", json={"name": "csrf", "type": "sdk", "sources": [A]},
               headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


# ---- administration of sources ----------------------------------------------------------------------------------

def test_an_admin_changes_a_members_sources_and_it_is_audited(world) -> None:
    c = as_member(world, "alice", [A])
    with session_scope(world["factory"]) as s:
        uid = s.scalar(select(Membership.user_id).where(Membership.allowed_sources.is_not(None)))
        svc.set_member_sources(s, svc.Actor.for_cli(), user_id=uid, sources=[A, B])
    ids = {t["trace_id"] for t in c.get("/api/traces").json()["items"]}  # the next request sees the change
    assert {world["ta"], world["tb"]} <= ids
    with session_scope(world["factory"]) as s:
        ev = s.scalar(select(AdminAuditEvent).where(AdminAuditEvent.action == "member.sources_changed"))
        assert ev is not None and ev.details["from"] == [A] and ev.details["to"] == [A, B]
        with pytest.raises(svc.AdminRefused) as exc:
            svc.set_member_sources(s, svc.Actor.for_cli(), user_id=uid, sources=[])
        assert exc.value.code == "sources_required"


# ---- OIDC auth_time request -------------------------------------------------------------------------------------

def test_auth_time_is_requested_through_the_claims_parameter_only_when_configured(world, monkeypatch) -> None:
    import json

    c, provider = world["c"], world["idp"]
    c.cookies.clear()
    r = c.get("/api/auth/login", follow_redirects=False)
    provider.authorize(r.headers["location"])
    assert "claims" not in provider.last_request
    monkeypatch.setattr(get_settings(), "oidc_request_auth_time", True)
    r = c.get("/api/auth/login", follow_redirects=False)
    provider.authorize(r.headers["location"])
    assert json.loads(provider.last_request["claims"]) == {"id_token": {"auth_time": {"essential": True}}}


# ---- model features ---------------------------------------------------------------------------------------------

def test_model_features_off_is_reported_and_model_requests_are_refused(world, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "model_features", False)
    c = as_member(world, "alice", [A])
    assert c.get("/api/auth/me").json()["features"]["model_features"] is False
    zero = "0" * 32
    for path, body in (("/api/v3/agent-diagnoses", {"evaluation_id": zero, "scoring_id": zero,
                                                    "config_name": "cand", "idempotency_key": "diag-0000001"}),):
        r = c.post(path, json=body, headers=SAME_ORIGIN)
        assert r.status_code == 409 and r.json()["error"]["code"] == "model_features_disabled", r.text
