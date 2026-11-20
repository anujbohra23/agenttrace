"""S1.4 dedicated deployment: startup guards, request body limit, demo agents off, per-key ingestion quotas, API
security headers, provider CA bundle. Development behaviour must stay unchanged."""

from __future__ import annotations

import secrets
import ssl
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from app import keys as key_admin
from app.core import config as cfg
from app.core.config import Settings, get_settings, validate_deployment_settings
from app.core.limits import DEMO_ROUTES
from app.db.models import IngestQuotaUsage, Trace
from app.db.session import session_scope
from app.main import create_app

pytestmark = pytest.mark.db
STRONG_URL = "postgresql+psycopg://agenttrace:Xq7vR2mN9pL4sT8wZ3kY@postgres:5432/agenttrace"


def good(tmp_path: Path, **over) -> Settings:
    (tmp_path / "db").write_text(STRONG_URL)
    (tmp_path / "oidc").write_text("client-secret-" + "x" * 20)
    base = dict(deployment_profile="dedicated", auth_mode="oidc", oidc_issuer="https://idp.example.com",
                oidc_client_id="agenttrace", oidc_client_secret_file=tmp_path / "oidc", public_url="https://at.example.com",
                database_url_file=tmp_path / "db", cors_origins=[])
    base.update(over)
    return Settings(**base)


# ---- startup guards ---------------------------------------------------------------------------------------------

def test_a_safe_dedicated_configuration_starts_and_reads_the_database_url_from_a_file(tmp_path) -> None:
    s = good(tmp_path)
    validate_deployment_settings(s)
    assert s.database_url == STRONG_URL
    assert cfg.demo_agents_enabled(s) is False
    assert cfg.effective_max_request_bytes(s) == 8 * 1024 * 1024
    assert cfg.effective_ingest_quotas(s) == (6000, 2_000_000)


@pytest.mark.parametrize("over,needle", [
    ({"auth_mode": "token"}, "must be oidc"),
    ({"oidc_allow_insecure_localhost": True}, "INSECURE_LOCALHOST must be false"),
    ({"public_url": "http://at.example.com"}, "https origin"),
    ({"oidc_client_secret": SecretStr("s" * 30)}, "must come from AGENTTRACE_OIDC_CLIENT_SECRET_FILE"),
    ({"database_url_file": None, "database_url": STRONG_URL}, "AGENTTRACE_DATABASE_URL_FILE"),
    ({"require_source_binding": False}, "cannot be disabled"),
    ({"demo_agents": True}, "demo agents"),
    ({"cors_origins": ["*"]}, "https origins only"),
    ({"cors_origins": ["http://at.example.com"]}, "https origins only"),
    ({"max_request_bytes": 40 * 1024 * 1024}, "above 32 MiB"),
])
def test_unsafe_dedicated_settings_are_refused(tmp_path, over, needle) -> None:
    with pytest.raises(RuntimeError, match="dedicated deployment refused to start") as exc:
        validate_deployment_settings(good(tmp_path, **over))
    assert needle in str(exc.value)


@pytest.mark.parametrize("password", ["agenttrace_local", "postgres", "short-pass"])
def test_development_database_passwords_are_refused(tmp_path, password) -> None:
    s = good(tmp_path)
    (tmp_path / "db").write_text(f"postgresql+psycopg://agenttrace:{password}@postgres:5432/agenttrace")
    s = good(tmp_path)
    (tmp_path / "db").write_text(f"postgresql+psycopg://agenttrace:{password}@postgres:5432/agenttrace")
    s = Settings(**{**s.model_dump(), "database_url_file": tmp_path / "db"})
    with pytest.raises(RuntimeError, match="development default or shorter"):
        validate_deployment_settings(s)


def test_the_development_profile_is_unchanged() -> None:
    s = Settings(deployment_profile="development", auth_mode="local")
    validate_deployment_settings(s)  # nothing checked
    assert cfg.effective_max_request_bytes(s) is None and cfg.effective_ingest_quotas(s) == (None, None)
    assert cfg.demo_agents_enabled(s) is True
    assert cfg.demo_agents_enabled(Settings(auth_mode="oidc")) is False  # oidc mode: off unless asked for


def test_the_api_and_worker_refuse_to_start_with_unsafe_dedicated_settings(monkeypatch, migrated) -> None:
    monkeypatch.setattr(get_settings(), "deployment_profile", "dedicated")
    with pytest.raises(RuntimeError, match="dedicated deployment refused to start"):
        create_app(start_worker=False, warm=False, database_url=migrated)
    from app import worker_main

    assert worker_main.main(["--lanes", "interactive"]) == worker_main.EXIT_CONFIG


# ---- request body limit -------------------------------------------------------------------------------------------

@pytest.fixture
def limited(factory, migrated, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_request_bytes", 65_536)
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c


def test_oversized_bodies_are_refused_before_they_are_read(limited) -> None:
    big = {"schema_version": "3.0", "source": "s", "agent_id": "a", "events": [{"x": "y" * 70_000}]}
    r = limited.post("/api/v3/ingest", json=big)
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"

    def chunks():
        for _ in range(20):
            yield b"x" * 8192
    r = limited.post("/api/v3/ingest", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413  # streamed without Content-Length: counted while reading
    ok = limited.post("/api/v3/ingest", json={"schema_version": "3.0", "source": "s", "agent_id": "a", "events": []})
    assert ok.status_code == 202


def test_no_body_limit_in_development(factory, migrated) -> None:
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": "s", "agent_id": "a",
                                           "events": [{"type": "nope", "pad": "y" * 70_000}]})
        assert r.status_code == 202  # unchanged: the event itself is refused, not the request


# ---- demo agents ----------------------------------------------------------------------------------------------------

def test_every_demo_route_exists_and_is_refused_when_demo_agents_are_off(factory, migrated, monkeypatch) -> None:
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    paths = {(m.upper(), "/" + p.lstrip("/")) for p, ops in app.openapi()["paths"].items() for m in ops}
    assert paths >= DEMO_ROUTES, DEMO_ROUTES - paths  # the guard list matches real routes
    monkeypatch.setattr(get_settings(), "demo_agents", False)
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        for method, template in sorted(DEMO_ROUTES):
            path = template.replace("{", "").replace("}", "")  # any id: refused before the route runs
            r = c.request(method, path, json={})
            assert r.status_code == 403 and r.json()["error"]["code"] == "demo_disabled", (method, path, r.text)
        assert c.post("/api/v3/policies/test", json={"definition": {}, "trace_ids": []}).status_code != 403
        assert c.get("/api/auth/me").json()["features"] == {"demo_agents": False}


def test_demo_agents_stay_on_in_development(factory, migrated) -> None:
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        assert c.post("/api/v3/refund/run", json={}).status_code != 403
        assert c.get("/api/auth/me").json()["features"] == {"demo_agents": True}


# ---- ingestion quotas -------------------------------------------------------------------------------------------

@pytest.fixture
def quota_api(factory, migrated, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "auth_mode", "token")
    monkeypatch.setattr(s, "ingest_events_per_minute", 10)
    with session_scope(factory) as ses:
        key = key_admin.create_key(ses, name="q", key_type="sdk", sources=["src-q"]).secret
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c, {"Authorization": f"Bearer {key}"}


def run_events(n: int) -> tuple[str, list[dict]]:
    t = secrets.token_hex(16)
    now = datetime.now(UTC).isoformat()
    evs = [{"type": "run", "event_id": f"r-{t}", "trace_id": t, "agent_id": "ag", "status": "running", "started_at": now}]
    evs += [{"type": "span", "event_id": f"s{i}-{t}", "trace_id": t, "span_id": secrets.token_hex(8), "name": "x",
             "kind": "custom", "started_at": now, "ended_at": now} for i in range(n - 1)]
    return t, evs


def post(c, h, events, source="src-q"):
    return c.post("/api/v3/ingest", headers=h, json={"schema_version": "3.0", "source": source, "agent_id": "ag",
                                                     "events": events})


def test_a_batch_over_the_quota_is_refused_whole_and_not_counted(quota_api, factory) -> None:
    c, h = quota_api
    assert post(c, h, run_events(8)[1]).status_code == 202
    t, evs = run_events(5)
    r = post(c, h, evs)
    assert r.status_code == 429 and r.json()["error"]["code"] == "quota_exceeded"
    assert 1 <= int(r.headers["retry-after"]) <= 60
    with session_scope(factory) as s:
        assert s.get(Trace, t) is None  # nothing of the refused batch was applied
        assert s.scalar(select(IngestQuotaUsage.events).where(IngestQuotaUsage.period == "minute")) == 8
    assert post(c, h, run_events(2)[1]).status_code == 202  # exactly up to the limit


def test_unauthorized_batches_do_not_consume_quota(quota_api, factory) -> None:
    c, h = quota_api
    assert post(c, h, run_events(9)[1], source="someone-else").status_code == 403
    with session_scope(factory) as s:
        assert (s.scalar(select(func.coalesce(func.sum(IngestQuotaUsage.events), 0))) or 0) == 0


def test_quotas_never_overshoot_under_concurrency(quota_api, factory) -> None:
    c, h = quota_api
    codes: list[int] = []
    barrier = threading.Barrier(20)

    def one() -> None:
        barrier.wait()
        codes.append(post(c, h, run_events(1)[1]).status_code)
    ts = [threading.Thread(target=one) for _ in range(20)]
    for th in ts:
        th.start()
    for th in ts:
        th.join()
    assert codes.count(202) == 10 and codes.count(429) == 10


def test_v2_ingest_is_metered_too(quota_api) -> None:
    c, h = quota_api
    now = datetime.now(UTC).isoformat()
    spans = [{"span_id": secrets.token_hex(8), "name": "s", "kind": "custom", "started_at": now, "ended_at": now,
              "status": "OK"} for _ in range(12)]
    r = c.post("/api/ingest/traces", headers=h, json={"trace_id": secrets.token_hex(16), "agent_id": "ag",
                                                       "started_at": now, "spans": spans})
    assert r.status_code == 429


def test_no_quotas_in_development(factory, migrated, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with session_scope(factory) as ses:
        key = key_admin.create_key(ses, name="q", key_type="sdk", sources=["src-q"]).secret
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        for _ in range(3):
            assert post(c, {"Authorization": f"Bearer {key}"}, run_events(200)[1]).status_code == 202


# ---- headers and provider TLS ---------------------------------------------------------------------------------------

def test_api_responses_carry_baseline_security_headers(factory, migrated) -> None:
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.get("/api/health")
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"


def test_an_extra_provider_ca_is_added_never_replacing_verification(tmp_path, monkeypatch) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from app.auth.oidc import OIDCClient

    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test CA")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now.replace(year=now.year + 1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(k, hashes.SHA256()))
    (tmp_path / "ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    assert OIDCClient(Settings())._verify() is True  # default: the public CAs
    ctx = OIDCClient(Settings(oidc_ca_file=tmp_path / "ca.pem"))._verify()
    assert isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert any(c.get("subject") == ((("commonName", "test CA"),),) for c in ctx.get_ca_certs())
    assert len(ctx.get_ca_certs()) > 1  # public CAs kept


def test_access_logs_never_record_query_strings(caplog) -> None:
    import logging

    from app.core.logging import StripQueryString, configure_logging

    configure_logging("INFO")
    access = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, StripQueryString) for f in access.filters)
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:5", "GET", "/api/auth/callback?code=SECRETCODE&state=S", "1.1", 302), None)
    for f in access.filters:
        f.filter(rec)
    assert rec.getMessage() == '1.2.3.4:5 - "GET /api/auth/callback HTTP/1.1" 302'
    assert "SECRETCODE" not in rec.getMessage()
