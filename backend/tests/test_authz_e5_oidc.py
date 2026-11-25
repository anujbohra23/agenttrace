"""E4/E5 authorization with real OIDC-authenticated sessions (fake provider, real PKCE/RS256 sign-in, server-side
sessions, same-origin protection) and source-bound runner keys, including attempts to bypass the rules through direct
API requests.

* operator (read + operate): may compute scores and verdicts; may not create evaluations or upload runs (runner-only);
* viewer (read) and approver (read + approve, no operate): may read, never compute;
* runner keys: compute only for evaluations they own, read only within their sources.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agenttrace_runner.contract import RunConfig
from agenttrace_runner.contract import config_hash as runner_config_hash
from app import keys as key_admin
from app.db.session import session_scope
from tests import test_auth_oidc as oidc_tests
from tests.test_auth_oidc import PUBLIC, SAME_ORIGIN, invite, sign_in

pytestmark = pytest.mark.db
idp, workspace, client = oidc_tests.idp, oidc_tests.workspace, oidc_tests.client  # fixtures (oidc mode)

AGENT, SRC = "agent-x", "src-a"
T0 = datetime(2026, 11, 25, 9, tzinfo=UTC)
CASES = [{"id": "c1", "input": {}, "expected": {"action": "refund"}},
         {"id": "c2", "input": {}, "expected": {"action": "lookup"}}]
CFGS = [RunConfig(name="base", entrypoint="e"), RunConfig(name="cand", entrypoint="e", settings={"v": 2})]
SUITE = {"schema": "agenttrace.suite/v1", "evaluators": [
    {"id": "action", "type": "json_field_equals", "field": "action", "expected_from_case": "expected.action"},
    {"id": "no-email", "type": "tool_calls", "prohibited": ["send_email"], "kind": "safety"}]}


def bearer(k: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {k}"}


@pytest.fixture
def world(client, idp, factory):
    """Sessions per role, runner keys, and a finalized evaluation by runner A (set up by an operator session)."""
    machine = TestClient(client.app, base_url=PUBLIC)  # key requests: no cookies, ever

    def session(role: str) -> dict[str, str]:
        client.cookies.clear()
        sub = f"user-{role}-{secrets.token_hex(3)}"
        invite(factory, email=f"{sub}@example.com", role=role)
        cb, token = sign_in(client, idp, sub=sub, email=f"{sub}@example.com")
        assert cb.status_code == 302 and token, cb.text
        cookies = dict(client.cookies)
        client.cookies.clear()
        return cookies

    roles = {r: session(r) for r in ("operator", "viewer", "approver")}
    with session_scope(factory) as s:
        keys = {n: key_admin.create_key(s, name=n, key_type="runner", sources=src).secret
                for n, src in (("runner-a", [SRC]), ("runner-b", [SRC]), ("runner-o", ["src-b"]))}
        keys["sdk"] = key_admin.create_key(s, name="sdk", key_type="sdk", sources=[SRC]).secret

    def as_(role: str, method: str, path: str, *, origin: bool = True, **kw: Any):
        client.cookies.clear()
        for k, v in roles[role].items():
            client.cookies.set(k, v)
        try:
            return client.request(method, path, headers={**(SAME_ORIGIN if origin else {}), **kw.pop("headers", {})},
                                  **kw)
        finally:
            client.cookies.clear()

    def key(name: str, method: str, path: str, **kw: Any):
        return machine.request(method, path, headers={**bearer(keys[name]), **kw.pop("headers", {})}, **kw)

    own = {"agent_id": AGENT, "source": SRC}
    d = as_("operator", "POST", "/api/v3/datasets", json={"name": "ds", **own}).json()
    v = as_("operator", "POST", f"/api/v3/datasets/{d['id']}/versions", json={"cases": CASES}).json()
    suite = as_("operator", "POST", "/api/v3/suites", json={"name": "s", **own}).json()
    assert as_("operator", "POST", f"/api/v3/suites/{suite['id']}/versions", json={"spec": SUITE}).status_code == 201
    gate = as_("operator", "POST", "/api/v3/gates", json={"name": "g", **own}).json()
    assert as_("operator", "POST", f"/api/v3/gates/{gate['id']}/versions", json={"spec": {
        "schema": "agenttrace.gate/v1", "suite": {"id": suite["id"], "version": 1}, "min_paired_cases": 1,
        "require_confidence_bound": False}}).status_code == 201

    def evaluation(runner: str, idem: str) -> str:
        r = key(runner, "POST", "/api/v3/evaluations", json={
            "idempotency_key": idem, "dataset_id": d["id"], "dataset_version": 1, "dataset_hash": v["content_hash"],
            "repeats": 1, "runner": {"version": "t"},
            "configs": [{**c.model_dump(mode="json"), "config_hash": runner_config_hash(c)} for c in CFGS]})
        assert r.status_code == 201, r.text
        ev_id = r.json()["id"]
        for cfg in CFGS:
            for case in CASES:
                tid = uuid.uuid4().hex
                assert key(runner, "POST", "/api/v3/ingest", json={
                    "schema_version": "3.0", "source": SRC, "agent_id": AGENT, "events": [
                        {"type": "run", "event_id": f"r-{tid}", "trace_id": tid, "agent_id": AGENT,
                         "status": "completed", "started_at": T0.isoformat(),
                         "ended_at": (T0 + timedelta(seconds=1)).isoformat()}]}).status_code == 202
                body = {"evaluation_id": ev_id, "config_name": cfg.name, "config_hash": runner_config_hash(cfg),
                        "case_id": case["id"], "repeat_index": 0, "status": "completed", "trace_id": tid,
                        "metrics": [], "output": {"action": case["expected"]["action"]}}
                assert key(runner, "PUT", f"/api/v3/evaluations/{ev_id}/runs/{cfg.name}/{case['id']}/0",
                           json=body).status_code == 201
        assert key(runner, "POST", f"/api/v3/evaluations/{ev_id}/finalize",
                   json={"runner_status": "completed"}).status_code == 200
        return str(ev_id)

    ev = evaluation("runner-a", "eval-a-0001")
    verdict_body = {"gate_id": gate["id"], "baseline": {"evaluation_id": ev, "config": "base"},
                    "candidate": {"evaluation_id": ev, "config": "cand"}}
    return {"as_": as_, "key": key, "ev": ev, "suite": suite, "gate": gate, "dataset": d, "version": v,
            "verdict_body": verdict_body, "evaluation": evaluation, "machine": machine, "client": client}


def test_only_operator_sessions_compute_scores_and_verdicts(world) -> None:
    w = world
    score = {"suite_id": w["suite"]["id"]}
    for role in ("viewer", "approver"):  # approver: read + approve, but no operate
        r = w["as_"](role, "POST", f"/api/v3/evaluations/{w['ev']}/scores", json=score)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden", (role, r.text)
        r = w["as_"](role, "POST", "/api/v3/verdicts", json=w["verdict_body"])
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden", (role, r.text)
        for path in ("/api/v3/suites", "/api/v3/gates"):
            assert w["as_"](role, "POST", path, json={"name": "x", "agent_id": AGENT, "source": SRC}
                            ).status_code == 403
    s = w["as_"]("operator", "POST", f"/api/v3/evaluations/{w['ev']}/scores", json=score)
    assert s.status_code == 201 and s.json()["created_by"].startswith("user:"), s.text
    v = w["as_"]("operator", "POST", "/api/v3/verdicts", json=w["verdict_body"])
    assert v.status_code == 201 and v.json()["verdict"] == "PASS" and v.json()["created_by"].startswith("user:")
    for role in ("viewer", "approver", "operator"):  # everyone with read can see the results
        assert w["as_"](role, "GET", f"/api/v3/verdicts/{v.json()['id']}").status_code == 200
        assert w["as_"](role, "GET", f"/api/v3/evaluations/{w['ev']}/scores").status_code == 200
    assert w["as_"]("viewer", "GET", "/api/v3/verdicts").json()["items"][0]["id"] == v.json()["id"]


def test_operators_cannot_act_as_runners(world) -> None:
    """The `operate` exception covers computing scores and verdicts only: never creating evaluations or uploading."""
    w = world
    r = w["as_"]("operator", "POST", "/api/v3/evaluations", json={"idempotency_key": "x" * 10})
    assert r.status_code == 403
    for method, path in (("PUT", f"/api/v3/evaluations/{w['ev']}/runs/base/c1/0"),
                         ("POST", f"/api/v3/evaluations/{w['ev']}/heartbeat"),
                         ("POST", f"/api/v3/evaluations/{w['ev']}/finalize")):
        assert w["as_"]("operator", method, path, json={}).status_code == 403, path
    assert w["as_"]("operator", "POST", "/api/v3/ingest", json={}).status_code == 403


def test_runner_keys_are_bound_to_their_own_evaluations_and_sources(world) -> None:
    w = world
    score = {"suite_id": w["suite"]["id"]}
    assert w["key"]("runner-a", "POST", f"/api/v3/evaluations/{w['ev']}/scores", json=score).status_code == 201
    v = w["key"]("runner-a", "POST", "/api/v3/verdicts", json=w["verdict_body"])
    assert v.status_code == 201, v.text
    vid = v.json()["id"]
    # same source, another runner: cannot compute on A's evaluation, cannot read A's evaluation or scores ...
    assert w["key"]("runner-b", "POST", f"/api/v3/evaluations/{w['ev']}/scores", json=score).status_code == 404
    assert w["key"]("runner-b", "POST", "/api/v3/verdicts", json=w["verdict_body"]).status_code == 404
    assert w["key"]("runner-b", "GET", f"/api/v3/evaluations/{w['ev']}").status_code == 404
    assert w["key"]("runner-b", "GET", f"/api/v3/evaluations/{w['ev']}/scores").status_code == 404
    # ... but may read the verdict of its source (verdict reads are source-bound)
    assert w["key"]("runner-b", "GET", f"/api/v3/verdicts/{vid}").status_code == 200
    # another source: nothing at all
    for path in (f"/api/v3/verdicts/{vid}", f"/api/v3/evaluations/{w['ev']}", f"/api/v3/evaluations/{w['ev']}/scores",
                 f"/api/v3/gates/{w['gate']['id']}", f"/api/v3/suites/{w['suite']['id']}",
                 f"/api/v3/datasets/{w['dataset']['id']}"):
        assert w["key"]("runner-o", "GET", path).status_code == 404, path
    for path in ("/api/v3/verdicts", "/api/v3/evaluations", "/api/v3/gates", "/api/v3/suites", "/api/v3/datasets"):
        assert w["key"]("runner-o", "GET", path).json()["items"] == [], path
    assert w["key"]("runner-o", "POST", "/api/v3/verdicts", json=w["verdict_body"]).status_code == 404
    # SDK keys have neither `evaluate` nor `read`
    assert w["key"]("sdk", "POST", "/api/v3/verdicts", json=w["verdict_body"]).status_code == 403
    assert w["key"]("sdk", "GET", f"/api/v3/verdicts/{vid}").status_code == 403
    assert w["key"]("runner-a", "POST", "/api/v3/gates", json={"name": "x", "agent_id": AGENT, "source": SRC}
                    ).status_code == 403  # runners never define gates or suites


def test_authorization_cannot_be_bypassed_with_direct_requests(world) -> None:
    w = world
    m, c = w["machine"], w["client"]
    body = w["verdict_body"]
    # no credentials, bad credentials
    assert m.post("/api/v3/verdicts", json=body).status_code == 401
    assert m.post("/api/v3/verdicts", json=body, headers=bearer("atk_" + "x" * 43)).status_code == 401
    assert m.get(f"/api/v3/evaluations/{w['ev']}/scores").status_code == 401
    # a viewer's session cookie sent cross-site, or without an Origin, is refused before any role check
    for origin in ({"Origin": "https://evil.example"}, {}):
        r = w["as_"]("operator", "POST", "/api/v3/verdicts", json=body, origin=False, headers=origin)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_rejected", origin
    # path and method variations never reach a weaker rule
    for path in ("/api/v3/verdicts/", "/api/v3//verdicts", "/api/v3/verdicts?gate_id=x", "/API/v3/verdicts",
                 f"/api/v3/evaluations/{w['ev'].upper()}/scores", f"/api/v3/evaluations/{w['ev']}/scores/",
                 f"/api/v3/evaluations/{w['ev']}/./scores"):
        for role in ("viewer", "approver"):
            r = w["as_"](role, "POST", path, json=body | {"suite_id": w["suite"]["id"]}, follow_redirects=True)
            assert r.status_code in (403, 404, 405, 422), (role, path, r.status_code, r.text[:200])
            assert r.status_code not in (200, 201)
    for role in ("viewer", "approver"):
        r = w["as_"](role, "POST", "/api/v3/verdicts", json=body, headers={"X-HTTP-Method-Override": "GET"})
        assert r.status_code == 403
        # a cookie and a forged proxy marker together: the session is still the principal
        r = w["as_"](role, "POST", "/api/v3/verdicts", json=body, headers={"X-AgentTrace-Proxy": "web"})
        assert r.status_code == 403
    # an operator session cannot borrow a runner identity, nor a viewer a key it does not hold
    r = w["as_"]("viewer", "POST", "/api/v3/verdicts", json=body, headers=bearer(secrets.token_urlsafe(32)))
    assert r.status_code == 401
    assert c.get("/api/v3/verdicts").status_code == 401  # the browser client, signed out
