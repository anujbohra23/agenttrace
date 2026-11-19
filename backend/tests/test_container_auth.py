"""M1 PR 3 security regression tests: the web container authenticates with an explicit, scoped API key (token mode)
provisioned from a secret file; there is no network-based trust. Also: provider-host allow-list extension and the
worker heartbeat file used by container health checks."""

from __future__ import annotations

import os
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app import keys
from app.core.config import Settings, get_settings
from app.db.models import ApiKey, ToolCall
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import hash_key

WEB_SCOPES = ["read", "ingest", "operate", "approve"]


def _secret() -> str:
    return "atk_" + secrets.token_urlsafe(32)


# ---- key provisioning ---------------------------------------------------------------------------------------------

def test_ensure_key_stores_only_a_hash_and_is_idempotent_with_rotation(factory) -> None:
    raw = _secret()
    with session_scope(factory) as s:
        assert keys.ensure_key(s, "web-proxy", WEB_SCOPES, raw) == "created"
    with session_scope(factory) as s:
        assert keys.ensure_key(s, "web-proxy", WEB_SCOPES, raw) == "unchanged"
        rows = list(s.scalars(select(ApiKey).where(ApiKey.name == "web-proxy")))
        assert len(rows) == 1 and rows[0].key_hash == hash_key(raw) and raw not in repr(rows[0].__dict__)
    new = _secret()
    with session_scope(factory) as s:
        assert keys.ensure_key(s, "web-proxy", WEB_SCOPES, new) == "rotated"
    with session_scope(factory) as s:
        active = list(s.scalars(select(ApiKey).where(ApiKey.name == "web-proxy", ApiKey.revoked_at.is_(None))))
        assert [k.key_hash for k in active] == [hash_key(new)]  # the old secret no longer works
    with session_scope(factory) as s, pytest.raises(ValueError, match="already used"):
        keys.ensure_key(s, "web-proxy", WEB_SCOPES, raw)  # a revoked secret can never be re-activated


@pytest.mark.parametrize("scopes,raw", [(["read", "admin"], None), ([], None), (["read"], "too-short")])
def test_ensure_key_rejects_bad_scopes_and_weak_secrets(factory, scopes, raw) -> None:
    with session_scope(factory) as s, pytest.raises(ValueError):
        keys.ensure_key(s, "k", scopes, raw or _secret())


def test_cli_never_prints_the_secret(factory, migrated, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AGENTTRACE_DATABASE_URL", migrated)
    monkeypatch.setattr(get_settings(), "database_url", migrated)
    raw = _secret()
    f = tmp_path / "web_api_key"
    f.write_text(raw + "\n")
    assert keys.main(["ensure", "--name", "web-proxy", "--scopes", ",".join(WEB_SCOPES), "--secret-file", str(f)]) == 0
    out = capsys.readouterr()
    assert "created" in out.out and raw not in out.out + out.err and hash_key(raw) not in out.out + out.err
    f.write_text("weak")
    assert keys.main(["ensure", "--name", "web-proxy", "--scopes", "read", "--secret-file", str(f)]) == 2
    assert keys.main(["ensure", "--name", "web-proxy", "--scopes", "read",
                      "--secret-file", str(tmp_path / "missing")]) == 2


# ---- token mode: no network-based trust ---------------------------------------------------------------------------

@pytest.fixture
def token_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "token")


def _client(migrated: str, host: str) -> TestClient:
    return TestClient(create_app(start_worker=False, warm=False, database_url=migrated), client=(host, 5000))


def test_other_containers_get_nothing_without_the_key(factory, migrated, token_mode) -> None:
    raw = _secret()
    with session_scope(factory) as s:
        keys.ensure_key(s, "web-proxy", WEB_SCOPES, raw)
    for host in ("172.18.0.7", "10.0.0.5", "127.0.0.1"):  # another container, any network, even loopback
        with _client(migrated, host) as c:
            assert c.get("/api/traces").status_code == 401
            assert c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": "x", "agent_id": "a",
                                                  "events": []}).status_code == 401
            assert c.post("/api/agents/research_agent/rollback",
                          json={"to_version_id": "x", "expected_revision": 1}).status_code == 401
            assert c.get("/api/health").status_code == 200 and c.get("/api/ready").status_code == 200  # public
    with _client(migrated, "172.18.0.7") as c:
        assert c.get("/api/traces", headers={"Authorization": f"Bearer {raw}"}).status_code == 200


def test_local_mode_still_refuses_non_loopback_clients(factory, migrated) -> None:
    assert get_settings().auth_mode == "local"
    with _client(migrated, "172.18.0.7") as c:  # a container address: never trusted in local mode
        assert c.get("/api/traces").status_code == 403


def test_the_web_key_does_not_weaken_ad16(factory, migrated, token_mode) -> None:
    """HTTP stays untrusted whatever key is used: reserved sources are refused and enforcement claims stay
    unverified."""
    raw = _secret()
    with session_scope(factory) as s:
        keys.ensure_key(s, "web-proxy", WEB_SCOPES, raw)
    h = {"Authorization": f"Bearer {raw}"}
    tid = secrets.token_hex(16)
    now = datetime.now(UTC).isoformat()
    with _client(migrated, "172.18.0.7") as c:
        r = c.post("/api/v3/ingest", headers=h, json={"schema_version": "3.0", "source": "in_process",
                                                       "agent_id": "refund_agent", "events": []})
        assert r.status_code == 422
        r = c.post("/api/v3/ingest", headers=h, json={"schema_version": "3.0", "source": "web-key-client",
                                                       "agent_id": "a1", "events": [
            {"type": "run", "event_id": "r1", "trace_id": tid, "agent_id": "a1", "status": "running", "started_at": now},
            {"type": "tool_call", "event_id": "t1", "trace_id": tid, "span_id": secrets.token_hex(8),
             "tool_name": "issue_refund", "effect": "irreversible", "status": "blocked", "attempted": True,
             "applied_effect": False, "enforcement": "enforced", "gateway_ref": "forged", "started_at": now}]})
        assert r.status_code == 202 and r.json()["untrusted_gateway_refs_ignored"] == 1
    with session_scope(factory) as s:
        tc = s.scalar(select(ToolCall).where(ToolCall.trace_id == tid))
        assert tc is not None and tc.enforcement_verified is False and tc.enforcement_basis == "unverified_claim"


def test_the_backend_image_defaults_to_token_mode() -> None:
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "AGENTTRACE_AUTH_MODE=token" in dockerfile  # a container never runs the loopback-only mode by default


# ---- provider allow-list extension ------------------------------------------------------------------------------

def test_extra_provider_hosts_accept_only_single_label_service_names() -> None:
    s = Settings(extra_provider_hosts=["ollama"], ollama_base_url="http://ollama:11434", _env_file=None)
    assert s.ollama_base_url == "http://ollama:11434"
    for bad in (["evil.example.com"], ["10.0.0.1"], ["http://x"], ["Ollama"], [""]):
        with pytest.raises(ValidationError):
            Settings(extra_provider_hosts=bad, _env_file=None)
    with pytest.raises(ValidationError):  # not listed: still refused
        Settings(ollama_base_url="http://ollama:11434", _env_file=None)
    assert Settings(_env_file=None).extra_provider_hosts == []


# ---- worker heartbeat file (container health check) ------------------------------------------------------------

def test_heartbeat_file_and_worker_health(factory, tmp_path, monkeypatch, capsys) -> None:
    from app import worker_health
    from app.main import build_worker

    hb = tmp_path / "run" / "worker-heartbeat"
    monkeypatch.setattr(get_settings(), "worker_heartbeat_file", hb)
    assert worker_health.main() == 1  # no file yet
    w = build_worker(factory)
    w.heartbeat_once()
    assert hb.exists() and worker_health.main() == 0
    old = time.time() - get_settings().job_lease_s
    os.utime(hb, (old, old))  # a heartbeat that stopped
    assert worker_health.main() == 1
    monkeypatch.setattr(get_settings(), "worker_heartbeat_file", None)
    assert worker_health.main() == 2
    capsys.readouterr()


# ---- a shared service key is not a user identity ------------------------------------------------------------------

def _new_research_version(factory) -> tuple[str, int]:
    from app.db.models import AgentActiveConfig, AgentConfigVersion
    from app.registry import service as registry

    with session_scope(factory) as s:
        active = s.get(AgentActiveConfig, "research_agent")
        assert active is not None
        base = s.get(AgentConfigVersion, active.version_id)
        assert base is not None
        v, _ = registry.register_version(s, "research_agent", {**base.config, "top_k": 7}, source="manual", actor="t")
        return v.id, active.revision


def _last_promotion(factory):
    from app.db.models import ConfigAuditEvent

    with session_scope(factory) as s:
        e = s.scalars(select(ConfigAuditEvent).where(ConfigAuditEvent.event == "promoted")
                      .order_by(ConfigAuditEvent.created_at.desc())).first()
        assert e is not None
        s.expunge(e)
        return e


def test_token_mode_records_the_authenticated_key_not_a_self_declared_user(factory, migrated, token_mode) -> None:
    raw = _secret()
    with session_scope(factory) as s:
        keys.ensure_key(s, "web-proxy", WEB_SCOPES, raw)
    vid, rev = _new_research_version(factory)
    with _client(migrated, "172.18.0.7") as c:
        r = c.post("/api/agents/research_agent/promotions", headers={"Authorization": f"Bearer {raw}"},
                   json={"version_id": vid, "expected_revision": rev, "actor": "alice", "reason": "looks good"})
        assert r.status_code == 200, r.text
    e = _last_promotion(factory)
    assert e.actor == "key:web-proxy"  # the shared service credential, never "alice"
    assert e.reason is not None and e.reason.startswith("looks good")
    assert "self-declared actor 'alice': not authenticated" in e.reason


def test_local_mode_keeps_the_declared_actor(factory, migrated) -> None:
    vid, rev = _new_research_version(factory)
    with _client(migrated, "127.0.0.1") as c:
        r = c.post("/api/agents/research_agent/promotions",
                   json={"version_id": vid, "expected_revision": rev, "actor": "alice"})
        assert r.status_code == 200, r.text
    e = _last_promotion(factory)
    assert e.actor == "alice" and e.reason is None  # unchanged behaviour for the single-developer mode
