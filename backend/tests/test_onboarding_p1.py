"""P1 onboarding, end to end against a real token-mode API, with disposable synthetic data.

The three integration examples (custom Python, LangGraph, HTTP service) send real traces with a real source-bound
SDK key. The onboarding status reports each step from what the server received. The example dataset is uploaded,
the real runner CLI evaluates it through the onboarding registry (all three entrypoints, the HTTP one against the
example service running locally), and the example suite scores it. No model is called; nothing is approved."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import keys as key_admin
from app.db.models import Trace, TraceLink
from app.db.session import session_scope
from app.v3.auth import create_key as legacy_key
from tests import test_runner_e1 as e1
from tests.runner_helpers import EXTRA_PATH
from tests.test_runner_e1 import key_file

api = e1.api
ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "examples" / "onboarding"
AGENT, SRC = "onboarding-example", "onboarding-src"  # the registry's defaults (runner_entrypoints.py)


def ok(r: httpx.Response, *codes: int) -> Any:
    assert r.status_code in (codes or (200, 201)), r.text
    return r.json()


@pytest.fixture
def env(api, factory, tmp_path):
    with session_scope(factory) as s:
        sdk = key_admin.create_key(s, name="onb-sdk", key_type="sdk", sources=[SRC], agents=[AGENT]).secret
        runner = key_admin.create_key(s, name="onb-runner", key_type="runner", sources=[SRC], agents=[AGENT]).secret
        other = key_admin.create_key(s, name="onb-other", key_type="sdk", sources=["someone-else"]).secret
        op = legacy_key(s, "ops", ["read", "operate"])
    d = tmp_path / "keys"
    d.mkdir()
    files = {}
    for name, secret in (("sdk", sdk), ("runner", runner), ("other", other)):
        p = d / f"{name}.key"
        p.write_text(secret)
        p.chmod(0o600)
        files[name] = p
    c = httpx.Client(base_url=api["http"], headers={"Authorization": f"Bearer {op}"}, timeout=30)
    yield {"api": api, "op": c, "keys": files, "secrets": {"sdk": sdk, "runner": runner}, "tmp": tmp_path,
           "factory": factory}
    c.close()


def status(e: dict[str, Any], agent: str = AGENT, source: str = SRC) -> dict[str, Any]:
    return dict(ok(e["op"].get("/api/v3/onboarding/status", params={"agent_id": agent, "source": source})))


def steps(st: dict[str, Any]) -> dict[str, bool]:
    return {s["key"]: s["done"] for s in st["steps"]}


def common(e: dict[str, Any], key: str = "sdk") -> list[str]:
    return ["--endpoint", e["api"]["http"], "--api-key-file", str(e["keys"][key]), "--agent-id", AGENT, "--source", SRC]


def test_the_examples_send_real_traces_and_the_status_follows_them(env, capsys) -> None:
    from onboarding import custom_python, http_agent, langgraph_agent

    st = status(env)
    assert steps(st) == {k: False for k in ("register", "trace", "dataset", "evaluation", "score", "diagnose",
                                            "improve")}
    assert st["next_step"] == "register" and st["steps"][0]["next"]
    # 1. custom Python
    assert custom_python.main(["--send-test-trace", *common(env)]) == 0
    out = capsys.readouterr().out
    assert "delivered: trace" in out and "'refund'" in out
    st = status(env)
    assert steps(st)["register"] and steps(st)["trace"] and st["next_step"] == "dataset"
    assert st["registration"]["framework"] == "python" and st["registration"]["owner_source"] == SRC
    assert st["traces"]["count"] == 1 and st["traces"]["by_environment"] == {"live": 1}
    # 2. LangGraph
    assert langgraph_agent.main(["--send-test-trace", *common(env)]) == 0
    assert "'reply'" in capsys.readouterr().out
    # 3. an HTTP service (the example's), called by a traced client: the two traces link through traceparent
    client = __import__("onboarding.common", fromlist=["client"]).client(
        langgraph_agent.common.parser("x").parse_args(common(env)))
    srv = http_agent.make_server(client, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/triage"
        assert http_agent.main(["send-test-trace", "--url", url, *common(env)]) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    text = capsys.readouterr().out
    caller = text.split("caller trace ")[1].split()[0]
    service = text.split("service's own trace ")[1].split()[0]
    with session_scope(env["factory"]) as s:
        assert s.get(Trace, service) is not None and s.get(Trace, caller) is not None
        assert s.query(TraceLink).filter(TraceLink.trace_id == caller).count() >= 1  # linked by traceparent
        spans = {t.name for t in s.query(Trace).filter(Trace.source == SRC)}
        assert {"triage", "triage-graph", "triage-http", "triage-http-client"} <= spans
    assert status(env)["traces"]["count"] == 4


def test_a_key_for_another_source_is_refused_and_says_why(env, capsys) -> None:
    from onboarding import custom_python

    assert custom_python.main(["--send-test-trace", *common(env, "other")]) == 1
    err = capsys.readouterr().err
    assert "NOT delivered" in err and "bound to this source" in err
    assert steps(status(env))["trace"] is False


def test_the_example_refuses_a_key_file_others_can_read(env) -> None:
    from onboarding import custom_python

    env["keys"]["sdk"].chmod(0o644)
    with pytest.raises(SystemExit, match="chmod 600"):
        custom_python.main(["--send-test-trace", *common(env)])


def test_a_first_evaluation_with_the_real_runner_and_the_example_suite(env) -> None:
    from onboarding import http_agent
    from onboarding.common import client as make_client
    from onboarding.common import parser

    op = env["op"]
    d = ok(op.post("/api/v3/datasets", json={"name": "triage", "agent_id": AGENT, "source": SRC}))
    ok(op.post(f"/api/v3/datasets/{d['id']}/versions", json={"jsonl": (EX / "cases" / "triage.jsonl").read_text()}))
    assert steps(status(env))["dataset"]
    # the HTTP agent's service runs in "your environment" (here: a thread), the runner calls it per case
    svc = http_agent.make_server(make_client(parser("x").parse_args(common(env))), port=0)
    threading.Thread(target=svc.serve_forever, daemon=True).start()
    envs = {"PATH": os.environ.get("PATH", ""), "HOME": str(env["tmp"]), "TMPDIR": str(env["tmp"]),
            "PYTHONUNBUFFERED": "1", "PYTHONPATH": os.pathsep.join(EXTRA_PATH),
            "ONBOARDING_HTTP_AGENT_URL": f"http://127.0.0.1:{svc.server_port}/triage"}
    try:
        p = subprocess.run([sys.executable, "-m", "agenttrace_runner", "run", "--registry",
                            "onboarding.runner_entrypoints:ENTRYPOINTS", "--dataset", d["id"],
                            "--config", str(EX / "configs" / "baseline.json"),
                            "--config", str(EX / "configs" / "langgraph.json"),
                            "--config", str(EX / "configs" / "http.json"),
                            "--pass-env", "ONBOARDING_HTTP_AGENT_URL",
                            "--endpoint", env["api"]["https"], "--ca-file", str(env["api"]["ca"]),
                            "--api-key-file", str(key_file(env["tmp"], env["secrets"]["runner"])),
                            "--out", str(env["tmp"] / "out")], env=envs, capture_output=True, text=True, timeout=600)
    finally:
        svc.shutdown()
        svc.server_close()
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    manifest = json.loads((env["tmp"] / "out" / "manifest.json").read_text())
    ev_id = manifest["server_evaluation"]["id"]
    ev = ok(op.get(f"/api/v3/evaluations/{ev_id}"))
    assert ev["status"] == "completed" and ev["summary"]["verification"] == {"verified_complete": 12}
    st = status(env)
    assert steps(st)["evaluation"] and not steps(st)["score"] and st["next_step"] == "score"
    suite = ok(op.post("/api/v3/suites", json={"name": "triage", "agent_id": AGENT, "source": SRC}))
    ok(op.post(f"/api/v3/suites/{suite['id']}/versions", json={"spec": json.loads((EX / "suite.json").read_text())}))
    sc = ok(op.post(f"/api/v3/evaluations/{ev_id}/scores", json={"suite_id": suite["id"]}))
    assert sc["evaluation_id"] == ev_id and sc["suite"]["id"] == suite["id"], sc
    st = status(env)
    assert steps(st)["score"] and st["next_step"] == "diagnose"


def test_only_people_and_read_keys_see_status_and_it_holds_no_secrets(env) -> None:
    from onboarding import custom_python

    assert custom_python.main(["--send-test-trace", *common(env)]) == 0
    raw = env["op"].get("/api/v3/onboarding/status", params={"agent_id": AGENT, "source": SRC}).text
    assert "atk_" not in raw and env["secrets"]["sdk"] not in raw and "key_id" not in raw
    for who in ("sdk", "runner"):
        r = httpx.get(f"{env['api']['http']}/api/v3/onboarding/status", params={"agent_id": AGENT, "source": SRC},
                      headers={"Authorization": f"Bearer {env['secrets'][who]}"})
        assert r.status_code == 403, (who, r.text)
    assert env["op"].get("/api/v3/onboarding/status", params={"agent_id": "Bad Name", "source": SRC}).status_code == 422


# ---- review fixes (P1) ------------------------------------------------------------------------------------------

def test_a_failing_service_answers_500_with_its_failed_trace(env, monkeypatch) -> None:
    from onboarding import http_agent
    from onboarding.common import client as make_client
    from onboarding.common import parser

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(http_agent, "triage", boom)
    srv = http_agent.make_server(make_client(parser("x").parse_args(common(env))), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = httpx.post(f"http://127.0.0.1:{srv.server_port}/triage", json={"order_id": "A-100"}, timeout=10)
    finally:
        srv.shutdown()
        srv.server_close()
    assert r.status_code == 500 and r.json()["error"] == "RuntimeError" and r.json()["trace_id"]
    with session_scope(env["factory"]) as s:
        t = s.get(Trace, r.json()["trace_id"])
        assert t is not None and t.status == "FAILED"  # the failure is visible, never reported as success


def test_an_agenttrace_outage_never_breaks_the_agents_own_call(env) -> None:
    from agenttrace_sdk import V3Client, trace_run

    from onboarding import http_agent
    from onboarding.common import client as make_client
    from onboarding.common import parser

    srv = http_agent.make_server(make_client(parser("x").parse_args(common(env))), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dead = V3Client(endpoint="http://127.0.0.1:9", agent_id=AGENT, source=SRC, api_key="x" * 40, max_retries=0,
                    timeout_s=0.5)
    try:
        with trace_run(dead, "caller", environment="live"):
            out = http_agent.call_service(f"http://127.0.0.1:{srv.server_port}/triage",
                                          {"order_id": "A-100", "text": "refund"}, flush=dead.flush)
    finally:
        srv.shutdown()
        srv.server_close()
    assert out["action"] == "refund"  # the caller's telemetry failed; the agent's work did not
    rep = dead.flush()
    assert not rep.complete or rep.errors  # and the failure is reported, not hidden


def test_errors_never_print_the_key(env, capsys) -> None:
    from onboarding import custom_python

    secret = "atk_" + "z" * 43  # well-formed but unknown: the server refuses it
    bad = env["tmp"] / "bad.key"
    bad.write_text(secret)
    bad.chmod(0o600)
    rc = custom_python.main(["--send-test-trace", "--endpoint", env["api"]["http"], "--api-key-file", str(bad),
                             "--agent-id", AGENT, "--source", SRC])
    captured = capsys.readouterr()
    assert rc == 1 and secret not in captured.out + captured.err and "z" * 20 not in captured.out + captured.err
