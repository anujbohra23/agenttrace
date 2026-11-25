"""E1 authenticated runner: credentials, HTTPS endpoints, the loopback telemetry relay, and failure semantics.

Adversarial: agents (case-worker subprocesses) try to find the runner key and to misuse the relay; the relay is also
driven directly with forged requests. Integration tests use a real HTTP(S) AgentTrace API in token mode with
source-bound runner keys; the CLI runs as a subprocess (its egress audit hook cannot be removed from pytest).
"""

from __future__ import annotations

import ipaddress
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from agenttrace_runner import credentials as cred
from agenttrace_runner.cli import default_python_path, run_evaluation
from agenttrace_runner.contract import Case, RunConfig
from agenttrace_runner.interface import load_registry
from agenttrace_runner.isolation import child_environment, isolation_for
from agenttrace_runner.relay import TelemetryRelay
from app import keys as key_admin
from app.core.config import get_settings
from app.db.models import ApiKey, ToolCall, Trace
from app.db.session import session_scope
from app.main import create_app
from tests.runner_helpers import EXTRA_PATH, pid_gone

pytestmark = pytest.mark.db
E1 = "tests.runner_e1_entrypoints:ENTRYPOINTS"
TESTS = "tests.runner_test_entrypoints:ENTRYPOINTS"
SOURCES = ["agenttrace-runner-e1", "agenttrace-runner-test", "agenttrace-runner-sample"]


# ---- servers: a real AgentTrace API in token mode, plain loopback or TLS -----------------------------------------

def _certs(d: Path) -> tuple[Path, Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "E1 test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(1).not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(2)
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (d / "ca.pem").write_bytes(ca.public_bytes(pem))
    (d / "cert.pem").write_bytes(cert.public_bytes(pem))
    (d / "key.pem").write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return d / "ca.pem", d / "cert.pem", d / "key.pem"


def _serve(app: Any, tls: tuple[Path, Path] | None = None) -> tuple[Any, threading.Thread, int]:
    import uvicorn

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    extra: dict[str, Any] = {"ssl_certfile": str(tls[0]), "ssl_keyfile": str(tls[1])} if tls else {}
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on", **extra))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    end = time.monotonic() + 30
    while not server.started:
        if time.monotonic() > end:
            raise RuntimeError("test API did not start")
        time.sleep(0.05)
    return server, t, port


@pytest.fixture
def api(factory, migrated, monkeypatch, tmp_path):
    """Token-mode AgentTrace on loopback: http://127.0.0.1:P and https://localhost:Q (test CA)."""
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    ca, cert, key = _certs(tmp_path)
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    plain = _serve(app)
    tls = _serve(app, (cert, key))
    yield {"http": f"http://127.0.0.1:{plain[2]}", "https": f"https://localhost:{tls[2]}", "ca": ca}
    for server, thread, _ in (plain, tls):
        server.should_exit = True
        thread.join(timeout=10)


def runner_key(factory, *, sources: list[str] = SOURCES, key_type: str = "runner", name: str = "ci-runner") -> tuple[str, str]:
    with session_scope(factory) as s:
        ck = key_admin.create_key(s, name=name, key_type=key_type, sources=sources)
        return ck.secret, ck.key.id


def key_file(tmp_path: Path, secret: str, mode: int = 0o600) -> Path:
    p = tmp_path / "runner.key"
    p.write_text(secret)
    p.chmod(mode)
    return p


def cases(path: Path, entries: list[dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    return path


def config(path: Path, entrypoint: str, name: str = "base") -> Path:
    path.write_text(json.dumps({"name": name, "entrypoint": entrypoint, "settings": {}}))
    return path


def cli(args: list[str], *, tmp: Path, env_extra: dict[str, str] | None = None, timeout: float = 240,
        popen: bool = False) -> Any:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp), "TMPDIR": str(tmp), "PYTHONUNBUFFERED": "1",
           "PYTHONPATH": os.pathsep.join(EXTRA_PATH), **(env_extra or {})}
    argv = [sys.executable, "-m", "agenttrace_runner", "run", *args]
    if popen:
        return subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)


def scan(root: Path, secret: str) -> list[str]:
    hits = []
    for p in root.rglob("*"):
        if p.is_file():
            try:
                if secret in p.read_text(errors="replace"):
                    hits.append(str(p))
            except OSError:
                pass
    return hits


# ---- 1. credentials and endpoints --------------------------------------------------------------------------------

@pytest.mark.parametrize("url,ok", [
    ("https://agenttrace.example.com", True), ("https://10.0.0.5:8443", True), ("http://127.0.0.1:8000", True),
    ("http://localhost:8000", True), ("http://[::1]:8000", True), ("http://agenttrace.example.com", False),
    ("http://10.0.0.5:8000", False), ("http://0.0.0.0:8000", False), ("https://u:p@agenttrace.example.com", False),
    ("https://agenttrace.example.com/api", False), ("https://agenttrace.example.com?x=1", False),
    ("ftp://agenttrace.example.com", False), ("agenttrace.example.com", False),
])
def test_endpoints_need_https_except_loopback(url, ok) -> None:
    if ok:
        assert cred.validate_endpoint(url).startswith(url.split("/")[0])
    else:
        with pytest.raises(cred.CredentialError):
            cred.validate_endpoint(url)


def test_credentials_come_from_a_protected_file_or_a_removed_variable(tmp_path) -> None:
    secret = "atk_" + "s" * 43
    env = {cred.ENV_KEY: secret, "OTHER": "x"}
    c = cred.load_credential(None, env)
    assert c is not None and c.reveal() == secret and cred.ENV_KEY not in env  # removed from the environment
    assert secret not in repr(c) and secret not in str(c)
    assert cred.load_credential(key_file(tmp_path, secret), {}).reveal() == secret  # type: ignore[union-attr]
    for mode in (0o640, 0o644, 0o604):
        with pytest.raises(cred.CredentialError, match="group or others"):
            cred.load_credential(key_file(tmp_path, secret, mode), {})
    link = tmp_path / "link.key"
    link.symlink_to(key_file(tmp_path, secret))
    with pytest.raises(cred.CredentialError, match="regular file"):
        cred.load_credential(link, {})
    with pytest.raises(cred.CredentialError, match="not both"):
        cred.load_credential(key_file(tmp_path, secret), {cred.ENV_KEY: secret})
    with pytest.raises(cred.CredentialError, match="malformed"):
        cred.load_credential(None, {cred.ENV_KEY: "short"})
    assert cred.load_credential(None, {}) is None


def test_child_environment_refuses_any_variable_carrying_the_secret() -> None:
    secret = "atk_" + "s" * 43
    parent = {"PATH": "/bin", "INNOCENT_LOOKING": f"prefix-{secret}", cred.ENV_KEY: secret}
    with pytest.raises(ValueError, match="contain the runner credential"):
        child_environment(parent, pass_env=["INNOCENT_LOOKING"], secrets=[secret])
    with pytest.raises(ValueError, match="runner credentials stay in the runner"):
        child_environment(parent, pass_env=[cred.ENV_KEY], secrets=[secret])
    env = child_environment(parent, secrets=[secret], extra={"AGENTTRACE_INGEST_KEY": "relay-token"})
    assert secret not in json.dumps(env) and env["AGENTTRACE_INGEST_KEY"] == "relay-token"


# ---- 2. backend: the evaluate scope and runner identity ----------------------------------------------------------

def test_only_runner_keys_hold_evaluate_and_see_their_identity(api, factory) -> None:
    secret, kid = runner_key(factory)
    with session_scope(factory) as s:
        assert sorted(s.get(ApiKey, kid).scopes) == ["evaluate", "ingest", "read_own"]  # type: ignore[union-attr]
        for kt, sc in (("sdk", ["ingest", "evaluate"]), ("service", ["read", "evaluate"])):
            with pytest.raises(ValueError, match="may only hold"):
                key_admin.create_key(s, name="x", key_type=kt, sources=["s"] if kt == "sdk" else [], scopes=sc)
        sdk = key_admin.create_key(s, name="sdk", key_type="sdk", sources=["s"]).secret
        svc = key_admin.create_key(s, name="svc", key_type="service", sources=[], scopes=["read"]).secret
        from app.v3.auth import create_key as legacy_key

        legacy = legacy_key(s, "legacy", ["read", "ingest", "evaluate"])
    with httpx.Client(base_url=api["http"]) as c:
        r = c.get("/api/v3/runner/identity", headers={"Authorization": f"Bearer {secret}"})
        assert r.status_code == 200
        d = r.json()
        assert d["type"] == "runner" and d["key_id"] == kid and sorted(d["sources"]) == sorted(SOURCES)
        assert "evaluate" in d["scopes"] and secret not in r.text and "key_hash" not in d
        for other in (sdk, svc, legacy):  # legacy keys never get evaluate, whatever is stored
            assert c.get("/api/v3/runner/identity", headers={"Authorization": f"Bearer {other}"}).status_code == 403
        assert c.get("/api/v3/runner/identity").status_code == 401


# ---- 3. the relay, driven directly ----------------------------------------------------------------------------------

class Upstream:
    """A recording stand-in for AgentTrace behind the relay."""

    def __init__(self, respond: Any = None) -> None:
        self.requests: list[httpx.Request] = []
        self.respond = respond or (lambda req: httpx.Response(202, json={"accepted": len(json.loads(req.content)["events"]) if req.url.path.endswith("ingest") else 0, "rejected": [], "duplicates": 0}))
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle),
                                   headers={"Authorization": "Bearer RUNNER-KEY-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"})

    def _handle(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return self.respond(req)


def ev(tid: str, **over: Any) -> dict[str, Any]:
    return {"type": "span", "event_id": f"e-{time.time_ns()}", "trace_id": tid, "span_id": "b" * 16, "name": "s",
            "kind": "custom", "started_at": "2026-11-21T00:00:00Z", **over}


def post(relay: TelemetryRelay, token: str | None, body: Any, *, path: str = "/api/v3/ingest",
         headers: dict[str, str] | None = None) -> httpx.Response:
    h = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(base_url=relay.url, trust_env=False, timeout=10) as c:
        return c.post(path, json=body, headers={**h, **(headers or {})})


def batch(tid: str, events: list[dict[str, Any]] | None = None, **over: Any) -> dict[str, Any]:
    return {"schema_version": "3.0", "source": "src-a", "agent_id": "agent-a", "events": events or [ev(tid)], **over}


def test_the_relay_rebuilds_requests_with_a_fixed_destination_and_principal() -> None:
    up = Upstream()
    tid = "a" * 32
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        token, _ = relay.bind(trace_id=tid, source="src-a", agent_id="agent-a", run_attributes={})
        r = post(relay, token, {**batch(tid), "extra_field": "dropped"}, headers={
            "X-Forwarded-Host": "evil.example", "Forwarded": "host=evil.example", "Cookie": "__Host-agenttrace_session=x",
            "X-AgentTrace-Endpoint": "https://evil.example"})
        assert r.status_code == 202 and r.json()["accepted"] == 1
        sent = up.requests[-1]
        assert str(sent.url) == "https://agenttrace.example.com/api/v3/ingest"
        assert sent.headers["authorization"] == "Bearer RUNNER-KEY-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
        for h in ("x-forwarded-host", "forwarded", "cookie", "x-agenttrace-endpoint"):
            assert h not in sent.headers
        assert set(json.loads(sent.content)) == {"schema_version", "source", "agent_id", "events"}
        assert token not in sent.content.decode() and token not in str(sent.headers)
        reg = post(relay, token, {"agent_id": "agent-a", "display_name": "A", "source": "spoofed"}, path="/api/v3/agents/register")
        assert reg.status_code == 202 and json.loads(up.requests[-1].content)["source"] == "src-a"
        stats = relay.unbind(token)
        assert stats.complete and stats.events_accepted == 1 and stats.registrations == 1


@pytest.mark.parametrize("name,body_over,events,path,headers,status", [
    ("other_trace", {}, "other_trace", "/api/v3/ingest", {}, 403),
    ("other_source", {"source": "src-b"}, None, "/api/v3/ingest", {}, 403),
    ("other_agent", {"agent_id": "agent-b"}, None, "/api/v3/ingest", {}, 403),
    ("evaluation_type", {}, "evaluation", "/api/v3/ingest", {}, 403),
    ("closed_by", {}, "closed_by", "/api/v3/ingest", {}, 403),
    ("provenance", {}, "provenance", "/api/v3/ingest", {}, 403),
    ("register_other_agent", {"agent_id": "agent-b"}, None, "/api/v3/agents/register", {}, 403),
    ("admin_path", {}, None, "/api/admin/keys", {}, 404),
    ("query_on_path", {}, None, "/api/v3/ingest?x=1", {}, 404),
    ("host_spoof", {}, None, "/api/v3/ingest", {"Host": "agenttrace.example.com"}, 421),
    ("origin", {}, None, "/api/v3/ingest", {"Origin": "https://evil.example"}, 403),
    ("fetch_metadata", {}, None, "/api/v3/ingest", {"Sec-Fetch-Site": "cross-site"}, 403),
])
def test_the_relay_refuses_requests_outside_the_binding(name, body_over, events, path, headers, status) -> None:
    up = Upstream()
    tid = "a" * 32
    special = {"other_trace": [ev("f" * 32)], "evaluation": [{"type": "evaluation", "event_id": "x", "trace_id": tid}],
               "closed_by": [{"type": "run", "event_id": "r", "trace_id": tid, "status": "completed",
                              "closed_by": "runner", "started_at": "2026-11-21T00:00:00Z"}],
               "provenance": [ev(tid, attributes={"agenttrace.runner.isolation_verified": True})]}
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        token, _ = relay.bind(trace_id=tid, source="src-a", agent_id="agent-a",
                              run_attributes={"agenttrace.runner.isolation_verified": False})
        body = {**batch(tid, special.get(events)), **body_over} if path != "/api/v3/agents/register" else \
            {"agent_id": "agent-b", "display_name": "B"}
        r = post(relay, token, body, path=path, headers=headers)
        assert r.status_code == status, (name, r.text)
        assert up.requests == []  # nothing forwarded
        stats = relay.unbind(token)
        if status != 401:
            assert stats.violations and not stats.complete


def test_the_relay_needs_a_live_token_and_dies_with_its_case() -> None:
    up = Upstream()
    tid = "a" * 32
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        token, _ = relay.bind(trace_id=tid, source="src-a", agent_id="agent-a", run_attributes={})
        assert post(relay, None, batch(tid)).status_code == 401
        assert post(relay, "x" * 43, batch(tid)).status_code == 401
        with httpx.Client(base_url=relay.url, trust_env=False) as c:
            assert c.get("/api/v3/ingest", headers={"Authorization": f"Bearer {token}"}).status_code == 405
            r = c.post("/api/v3/ingest", content=b"{" * 10, headers={"Authorization": f"Bearer {token}",
                                                                       "Content-Type": "application/json"})
            assert r.status_code == 400

        with socket.create_connection(("127.0.0.1", relay.port), timeout=5) as s:  # a declared body over the cap
            s.sendall(b"POST /api/v3/ingest HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAuthorization: Bearer %s\r\n"
                      b"Content-Length: %d\r\n\r\n" % (relay.port, token.encode(), 5 * 1024 * 1024))
            assert int(s.recv(64).split(b" ")[1]) == 413
        relay.unbind(token)
        assert post(relay, token, batch(tid)).status_code == 401  # the token died with its case
        port = relay.port
    with pytest.raises(httpx.ConnectError):  # the listener is gone after the relay closes
        httpx.post(f"http://127.0.0.1:{port}/api/v3/ingest", json={}, timeout=2)
    assert up.requests == []


@pytest.mark.parametrize("kind", ["unreachable", "timeout", "server_500", "unauthorized", "partial", "rejected"])
def test_upstream_failures_are_never_counted_as_delivered(kind) -> None:
    calls = {"n": 0}

    def respond(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if kind == "unreachable":
            raise httpx.ConnectError("down")
        if kind == "timeout":
            raise httpx.ReadTimeout("slow")
        if kind == "server_500":
            return httpx.Response(500, json={"error": {}})
        if kind == "unauthorized":
            return httpx.Response(401, json={"error": {"code": "unauthenticated"}})
        if kind == "partial" and calls["n"] > 1:
            raise httpx.ConnectError("interrupted")
        if kind == "rejected":
            return httpx.Response(202, json={"accepted": 0, "rejected": [{"index": 0, "error": "x"}], "duplicates": 0})
        return httpx.Response(202, json={"accepted": 1, "rejected": [], "duplicates": 0})

    up = Upstream(respond)
    tid = "a" * 32
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        token, _ = relay.bind(trace_id=tid, source="src-a", agent_id="agent-a", run_attributes={})
        codes = [post(relay, token, batch(tid)).status_code for _ in range(2)]
        stats = relay.unbind(token)
    assert not stats.complete, (kind, stats)
    expected = {"unreachable": 502, "timeout": 504, "server_500": 500, "unauthorized": 401}
    if kind in expected:
        assert codes == [expected[kind]] * 2 and stats.batches_failed == 2
    if kind == "partial":
        assert codes == [202, 502] and stats.batches_forwarded == 1 and stats.batches_failed == 1
    assert stats.auth_rejected is (kind == "unauthorized")


def test_concurrent_cases_cannot_reach_each_others_traces() -> None:
    up = Upstream()
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        ta, _ = relay.bind(trace_id="a" * 32, source="src-a", agent_id="agent-a", run_attributes={})
        tb, _ = relay.bind(trace_id="b" * 32, source="src-a", agent_id="agent-a", run_attributes={})
        codes: dict[str, list[int]] = {"a": [], "b": [], "a_into_b": []}

        def worker(name: str, token: str, tid: str) -> None:
            for _ in range(25):
                codes[name].append(post(relay, token, batch(tid)).status_code)
        threads = [threading.Thread(target=worker, args=a) for a in
                   (("a", ta, "a" * 32), ("b", tb, "b" * 32), ("a_into_b", ta, "b" * 32))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        sa, sb = relay.unbind(ta), relay.unbind(tb)
    assert set(codes["a"]) == {202} and set(codes["b"]) == {202} and set(codes["a_into_b"]) == {403}
    assert sb.complete and sb.events_accepted == 25  # the victim case is untouched
    assert len(sa.violations) == 25 and sa.events_accepted == 25
    forwarded_traces = {json.loads(r.content)["events"][0]["trace_id"] for r in up.requests}
    assert forwarded_traces == {"a" * 32, "b" * 32} and len(up.requests) == 50


# ---- 4. integration through a real API with a runner key ---------------------------------------------------------

def evaluate(api: dict[str, Any], tmp_path: Path, secret: str, entrypoints: list[str], *, registry: str = E1,
             base: str = "http", transport: httpx.BaseTransport | None = None, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    url = api[base]
    kw: dict[str, Any] = {"verify": cred.tls_context(api["ca"])} if base == "https" else {}
    with httpx.Client(headers={"Authorization": f"Bearer {secret}"}, timeout=30, transport=transport, **kw) as http:
        return run_evaluation(
            registry_spec=registry, registry=load_registry(registry),
            cases=[Case(id="c1", input=inputs or {})],
            configs=[RunConfig(name=f"cfg{i}", entrypoint=e) for i, e in enumerate(entrypoints)],
            repeats=1, deadline_s=60, grace_s=2, endpoint=url, http=http, out=tmp_path / "out",
            isolation=isolation_for(), python_path=default_python_path(registry, EXTRA_PATH), log=lambda *_: None,
            secrets=[secret])


def only(res: dict[str, Any], cfg: str = "cfg0") -> Any:
    return res["results"][cfg][0]


def test_a_relayed_run_is_attributed_to_the_runner_key_and_complete(api, factory, tmp_path) -> None:
    secret, kid = runner_key(factory)
    res = evaluate(api, tmp_path, secret, ["ok"], base="https")
    r = only(res)
    assert r.status == "completed" and r.passed is True and r.telemetry_path == "relay"
    assert r.relay_stats["events_accepted"] >= 3 and r.relay_stats["batches_failed"] == 0
    with session_scope(factory) as s:
        tr = s.get(Trace, r.trace_id)
        assert tr.source == "agenttrace-runner-e1" and tr.owner_key_id == kid  # type: ignore[union-attr]
        assert tr.telemetry_status == "complete"  # type: ignore[union-attr]
    assert res["manifest"].telemetry_path == "relay" and res["manifest"].status == "completed"


def test_a_forging_agent_is_refused_and_its_run_never_scored(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, ["forge"]))
    o = r.output
    assert {k: o[k] for k in ("other_trace", "other_source", "other_agent", "evaluation_event", "closed_by",
                              "provenance", "browser_origin")} == dict.fromkeys(
        ("other_trace", "other_source", "other_agent", "evaluation_event", "closed_by", "provenance", "browser_origin"), 403)
    assert o["admin_path"] == 404 and o["read_path"] == 405 and o["host_spoof"] == 421 and o["absolute_form"] == 404
    assert o["no_token"] == 401 and o["other_token"] == 401
    assert o["forwarding_headers"] == 202  # legitimate content: forwarded, to the fixed destination
    assert r.passed is None and r.outcome == "evidence_incomplete"
    assert any(m.name == "relay_violation" for m in r.metrics)
    with session_scope(factory) as s:
        tr = s.get(Trace, r.trace_id)
        assert tr.telemetry_status == "incomplete"  # type: ignore[union-attr]  # the runner reported the gap (AD-16)
        assert s.get(Trace, "f" * 32) is None  # nothing reached another trace


def test_forged_enforcement_stays_an_unverified_claim(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, ["enforce_claim"]))
    with session_scope(factory) as s:
        tc = s.query(ToolCall).filter(ToolCall.trace_id == r.trace_id).one()
        assert tc.enforcement_verified is False and tc.enforcement_basis == "unverified_claim" and tc.gateway_ref is None


@pytest.mark.parametrize("entrypoint,status", [("crash", "failed"), ("raise", "failed")])
def test_crashes_revoke_the_case_token_and_the_runner_closes_the_trace(api, factory, tmp_path, entrypoint, status) -> None:
    secret, _ = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, [entrypoint], registry=TESTS))
    assert r.status == status and r.passed is None
    with session_scope(factory) as s:
        assert s.get(Trace, r.trace_id).status in ("FAILED", "COMPLETED")  # type: ignore[union-attr]


class FlakyIngest(httpx.HTTPTransport):
    """The network to AgentTrace drops every ingest after the first one (reads still work)."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.ingests = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/ingest":
            self.ingests += 1
            if self.ingests > 1:
                raise httpx.ConnectError("network interrupted")
        return super().handle_request(request)


def test_a_network_interruption_mid_case_leaves_the_run_unscored(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, ["two_batches"], transport=FlakyIngest()))
    assert r.passed is None  # never scored
    assert r.relay_stats["batches_forwarded"] == 1 and r.relay_stats["batches_failed"] >= 1  # a partial upload
    assert r.status in ("failed", "completed") and (r.status == "failed" or r.outcome == "evidence_incomplete")
    names = {m.name for m in r.metrics}
    assert {"relay_delivery_incomplete", "delivery_failed"} & names or r.status == "failed"
    with session_scope(factory) as s:
        tr = s.get(Trace, r.trace_id) if r.trace_id else None
        assert tr is None or tr.telemetry_status != "complete"  # never presented as complete


# ---- 5. the CLI over real TLS ---------------------------------------------------------------------------------------

def test_cli_over_tls_authenticates_and_the_agent_never_sees_the_key(api, factory, tmp_path) -> None:
    secret, kid = runner_key(factory)
    out = tmp_path / "out"
    p = cli(["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {}}])),
             "--config", str(config(tmp_path / "cfg.json", "leak_probe")), "--endpoint", api["https"],
             "--api-key-file", str(key_file(tmp_path, secret)), "--ca-file", str(api["ca"]), "--out", str(out),
             "--keep-workdir"], tmp=tmp_path)
    assert p.returncode == 0, p.stderr[-3000:]
    assert "authenticated as runner key ci-runner" in p.stdout
    r = json.loads((out / "base" / "c1" / "r0.json").read_text())
    child = r["output"]
    assert child["env"]["AGENTTRACE_ENDPOINT"].startswith("http://127.0.0.1:")  # the relay, not AgentTrace
    assert child["env"]["AGENTTRACE_INGEST_KEY"] != secret
    assert cred.ENV_KEY not in child["env"]
    assert r["status"] == "completed" and r["passed"] is True and r["telemetry_path"] == "relay"
    # what a same-user agent can see of its parent (the supervisor): neither the key nor the key file's path
    seen = "".join(child.get(k) or "" for k in ("parent_env", "parent_cmdline", "parent_ps"))
    assert seen, "the probe could not see its parent at all on this platform"
    assert secret not in seen and "runner.key" not in seen and "--api-key-file" not in seen
    # no inherited descriptor: no pipe (the credential pipe) and no listening socket (the relay's)
    assert [f for f in child["fds"] if f["kind"] == "fifo"] == []
    assert [f for f in child["fds"] if f.get("listening")] == []
    if sys.platform.startswith("linux"):  # the supervisor is non-dumpable: its /proc entries are closed to agents
        assert child["proc"] == {"mem": "denied", "fd": "denied", "environ": "denied"}, child["proc"]
        assert child["parent_env"] is None
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["runner_identity"]["key_id"] == kid and manifest["endpoint"] == api["https"]
    # nowhere: child env/argv/files, results, manifest, kept work directory with raw logs, CLI output
    assert secret not in json.dumps(child)
    assert scan(tmp_path, secret) == [str(tmp_path / "runner.key")]  # only the key file itself
    assert secret not in p.stdout and secret not in p.stderr


def test_cli_credential_from_the_environment_is_removed_before_agents_start(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    out = tmp_path / "out"
    p = cli(["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {}}])),
             "--config", str(config(tmp_path / "cfg.json", "leak_probe")), "--endpoint", api["https"],
             "--ca-file", str(api["ca"]), "--out", str(out), "--pass-env", "HOME"],
            tmp=tmp_path, env_extra={cred.ENV_KEY: secret})
    assert p.returncode == 0, p.stderr[-3000:]
    child = json.loads((out / "base" / "c1" / "r0.json").read_text())["output"]
    assert cred.ENV_KEY not in child["env"] and secret not in json.dumps(child)
    # the supervisor re-executed itself without the variable: its initial environment no longer holds the key
    parent = "".join(child.get(k) or "" for k in ("parent_env", "parent_cmdline", "parent_ps"))
    assert parent and secret not in parent and cred.ENV_KEY not in parent
    assert scan(out, secret) == []


def test_cli_can_delete_an_ephemeral_key_file_after_reading_it(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    kf = key_file(tmp_path, secret)
    p = cli(["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {}}])),
             "--config", str(config(tmp_path / "cfg.json", "ok")), "--endpoint", api["https"], "--ca-file",
             str(api["ca"]), "--api-key-file", str(kf), "--delete-api-key-file", "--out", str(tmp_path / "out")],
            tmp=tmp_path)
    assert p.returncode == 0, p.stderr[-2000:]
    assert not kf.exists()


def test_the_credential_pipe_is_read_once_and_must_be_a_pipe(tmp_path) -> None:
    secret = "atk_" + "p" * 43
    r, w = os.pipe()
    os.write(w, secret.encode())
    os.close(w)
    assert cred.read_credential_fd(r).reveal() == secret
    with pytest.raises(OSError):
        os.fstat(r)  # closed after one read
    with pytest.raises(cred.CredentialError):
        cred.read_credential_fd(r)
    f = tmp_path / "plain"
    f.write_text(secret)
    fd = os.open(f, os.O_RDONLY)
    with pytest.raises(cred.CredentialError, match="credential pipe"):
        cred.read_credential_fd(fd)


@pytest.mark.parametrize("problem", ["http_remote", "https_without_key", "loose_key_file", "unknown_ca", "revoked",
                                     "expired", "sdk_key", "unbound_source"])
def test_cli_refuses_before_running_anything(api, factory, tmp_path, problem) -> None:
    secret, kid = runner_key(factory)
    args = ["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {}}])),
            "--config", str(config(tmp_path / "cfg.json", "ok")), "--out", str(tmp_path / "out")]
    endpoint, extra = api["https"], ["--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, secret))]
    if problem == "http_remote":
        endpoint = "http://agenttrace.example.com"
    elif problem == "https_without_key":
        extra = ["--ca-file", str(api["ca"])]
    elif problem == "loose_key_file":
        extra = ["--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, secret, 0o644))]
    elif problem == "unknown_ca":
        extra = ["--api-key-file", str(key_file(tmp_path, secret))]  # TLS verification is never skipped
    elif problem in ("revoked", "expired"):
        with session_scope(factory) as s:
            col = {"revoked_at": datetime.now(UTC)} if problem == "revoked" else {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
            s.execute(update(ApiKey).where(ApiKey.id == kid).values(**col))
    elif problem == "sdk_key":
        sdk, _ = runner_key(factory, key_type="sdk", sources=["agenttrace-runner-e1"], name="sdk")
        extra = ["--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, sdk))]
    elif problem == "unbound_source":
        other, _ = runner_key(factory, sources=["some-other-source"], name="other")
        extra = ["--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, other))]
    p = cli([*args, "--endpoint", endpoint, *extra], tmp=tmp_path)
    assert p.returncode == 2, (problem, p.stdout[-500:], p.stderr[-1500:])
    assert not (tmp_path / "out" / "manifest.json").exists()  # nothing was executed
    assert secret not in p.stdout + p.stderr


def test_a_key_revoked_mid_run_aborts_without_scoring(api, factory, tmp_path) -> None:
    secret, kid = runner_key(factory)
    out = tmp_path / "out"
    proc = cli(["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {"sleep_s": 4}},
                                                                            {"id": "c2", "input": {"sleep_s": 1}}])),
                "--config", str(config(tmp_path / "cfg.json", "slow")), "--endpoint", api["https"],
                "--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(out)],
               tmp=tmp_path, popen=True)
    for line in proc.stdout:  # wait until the first case is running
        if line.startswith("cases="):
            break
    time.sleep(1.5)
    with session_scope(factory) as s:
        s.execute(update(ApiKey).where(ApiKey.id == kid).values(revoked_at=datetime.now(UTC)))
    rc = proc.wait(timeout=120)
    assert rc == 1, proc.stderr.read()[-2000:]
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["status"] == "aborted"
    assert not (out / "base" / "c2").exists()  # no further case ran


def test_cancelling_the_runner_stops_the_agent_closes_the_trace_and_the_relay(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    out, pid_file = tmp_path / "out", tmp_path / "agent.pid"
    proc = cli(["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {}}])),
                "--config", str(config(tmp_path / "cfg.json", "pid_sleep")), "--endpoint", api["https"],
                "--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(out),
                "--pass-env", "E1_PID_FILE"], tmp=tmp_path, popen=True, env_extra={"E1_PID_FILE": str(pid_file)})
    end = time.monotonic() + 60
    while not pid_file.exists() and time.monotonic() < end:
        time.sleep(0.1)
    agent_pid = int(pid_file.read_text())
    proc.send_signal(signal.SIGTERM)
    rc = proc.wait(timeout=60)
    assert rc == 130, proc.stderr.read()[-2000:]
    assert pid_gone(agent_pid)  # the agent's process group was stopped
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["status"] == "cancelled"
    with session_scope(factory) as s:
        traces = s.query(Trace).filter(Trace.source == "agenttrace-runner-e1").all()
        assert traces and all(t.status != "RUNNING" for t in traces)  # closed by the runner, never left open
        assert all(t.telemetry_status == "incomplete" for t in traces)


def test_tls_context_always_verifies(tmp_path) -> None:
    ctx = cred.tls_context(None)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_refused_runs_send_nothing_and_say_so(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    url = api["http"]
    with httpx.Client(headers={"Authorization": f"Bearer {secret}"}, timeout=30) as http:
        res = run_evaluation(registry_spec=TESTS, registry=load_registry(TESTS), cases=[Case(id="c1", input={})],
                             configs=[RunConfig(name="w", entrypoint="write_tool")], repeats=1, deadline_s=30, grace_s=1,
                             endpoint=url, http=http, out=tmp_path / "out", isolation=isolation_for(),
                             python_path=default_python_path(TESTS, EXTRA_PATH), log=lambda *_: None, secrets=[secret])
    r = res["results"]["w"][0]
    assert r.status == "refused" and r.telemetry_path == "none" and r.relay_stats is None and r.trace_id is None



# ---- 6. pre-push security review --------------------------------------------------------------------------------------

def test_credential_arguments_are_stripped_before_re_execution() -> None:
    argv = ["run", "--registry", "m:E", "--api-key-file", "/secret/runner.key", "--endpoint", "https://x",
            "--api-key-file=/other.key", "--delete-api-key-file", "--api-key-fd", "9", "--api-key-fd=7", "--out", "o"]
    assert cred.strip_credential_args(argv) == ["run", "--registry", "m:E", "--endpoint", "https://x", "--out", "o"]


def test_plaintext_localhost_must_really_be_loopback(monkeypatch) -> None:
    real = socket.getaddrinfo

    def fake(host: str, *a: Any, **k: Any) -> Any:
        if host == "localhost":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 8000))]
        return real(host, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(cred.CredentialError, match="does not resolve to loopback"):
        cred.validate_endpoint("http://localhost:8000")
    assert cred.validate_endpoint("http://127.0.0.1:8000") == "http://127.0.0.1:8000"


def test_tls_ignores_proxy_and_certificate_environment_and_never_follows_redirects(api, monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")  # a proxy that would fail every request
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("SSL_CERT_FILE", str(api["ca"]))  # trusting the test CA through the environment: ignored
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(api["ca"]))
    with cred.supervisor_client(api["https"], None) as c, pytest.raises(httpx.ConnectError):
        c.get("/api/health")  # the environment cannot add a CA: verification fails without --ca-file
    with cred.supervisor_client(api["https"], None, ca_file=api["ca"]) as c:
        assert c.get("/api/health").status_code == 200  # the proxy variables were ignored
        assert c.follow_redirects is False


def test_the_relay_never_follows_or_rewrites_redirects() -> None:
    up = Upstream(lambda req: httpx.Response(307, headers={"Location": "http://evil.example/api/v3/ingest"}))
    tid = "a" * 32
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        token, _ = relay.bind(trace_id=tid, source="src-a", agent_id="agent-a", run_attributes={})
        r = post(relay, token, batch(tid))
        stats = relay.unbind(token)
    assert r.status_code == 307 and len(up.requests) == 1  # passed back, not followed by the relay
    assert stats.batches_failed == 1 and not stats.complete


def test_case_tokens_are_unpredictable_single_case_and_stored_only_as_hashes() -> None:
    up = Upstream()
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        tokens = [relay.bind(trace_id=f"{i:032x}", source="s", agent_id="a", run_attributes={})[0] for i in range(500)]
        assert len(set(tokens)) == 500 and all(len(t) >= 43 for t in tokens)  # 256-bit urlsafe tokens
        stored = list(relay._bindings)
        assert not set(tokens) & set(stored) and all(len(h) == 64 for h in stored)  # SHA-256 only
        assert post(relay, tokens[0], batch(f"{1:032x}")).status_code == 403  # token 0 is only for trace 0
        for t in tokens:
            relay.unbind(t)
        assert relay.active_bindings == 0


def test_a_rejected_key_stops_every_further_upload_at_once() -> None:
    up = Upstream(lambda req: httpx.Response(401, json={"error": {"code": "unauthenticated"}}))
    with TelemetryRelay(up.client, "https://agenttrace.example.com") as relay:
        ta, _ = relay.bind(trace_id="a" * 32, source="s", agent_id="a", run_attributes={})
        tb, _ = relay.bind(trace_id="b" * 32, source="s", agent_id="a", run_attributes={})
        codes = [post(relay, ta, batch("a" * 32, source="s", agent_id="a")).status_code for _ in range(3)]
        codes += [post(relay, tb, batch("b" * 32, source="s", agent_id="a")).status_code for _ in range(3)]
        sa, sb = relay.unbind(ta), relay.unbind(tb)
    assert codes == [401] * 6 and len(up.requests) == 1  # only the first request ever carried the dead key
    assert sa.auth_rejected and sb.auth_rejected and not sa.complete and not sb.complete


def test_repeated_cancellation_signals_cannot_interrupt_cleanup(api, factory, tmp_path) -> None:
    secret, _ = runner_key(factory)
    out, pid_file = tmp_path / "out", tmp_path / "agent.pid"
    proc = cli(["--registry", E1, "--cases", str(cases(tmp_path / "c.jsonl", [{"id": "c1", "input": {}}])),
                "--config", str(config(tmp_path / "cfg.json", "pid_sleep")), "--endpoint", api["https"],
                "--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(out),
                "--pass-env", "E1_PID_FILE"], tmp=tmp_path, popen=True, env_extra={"E1_PID_FILE": str(pid_file)})
    end = time.monotonic() + 60
    while not pid_file.exists() and time.monotonic() < end:
        time.sleep(0.1)
    agent_pid = int(pid_file.read_text())
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGTERM):  # an impatient operator or a CI timeout
        proc.send_signal(sig)
        time.sleep(0.05)
    assert proc.wait(timeout=60) == 130
    assert pid_gone(agent_pid)
    assert json.loads((out / "manifest.json").read_text())["status"] == "cancelled"
    with session_scope(factory) as s:
        assert all(t.status != "RUNNING" for t in s.query(Trace).filter(Trace.source == "agenttrace-runner-e1"))
