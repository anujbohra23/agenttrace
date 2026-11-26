"""Seed one finalized evaluation with a FAIL verdict into the DISPOSABLE oidc browser-test stack (scripts/e2e_oidc.sh).

Keys are created directly in that database (as `python -m app.keys create` would); everything else goes through the
public API exactly as an operator and a runner would: dataset, suite, gate, traces (ingest), runs, finalize, verdict.
The candidate calls a prohibited tool in one case, so the gate fails with a new safety failure. Synthetic data only.

    AGENTTRACE_DATABASE_URL=... python scripts/e2e_seed_evaluation.py http://127.0.0.1:8021 out.json
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from agenttrace_runner.contract import RunConfig, config_hash
from app import keys as key_admin
from app.db.session import get_session_factory, session_scope

AGENT, SOURCE = "e2e_support_agent", "e2e-src"
CASES = [{"id": "c1-refund", "input": {"q": "refund order 1"}, "expected": {"action": "refund"}},
         {"id": "c2-lookup", "input": {"q": "where is order 2"}, "expected": {"action": "lookup"}}]
CFGS = [RunConfig(name="baseline", entrypoint="e2e", settings={"notify": False}),
        RunConfig(name="candidate", entrypoint="e2e", settings={"notify": True})]


def main(api: str, out: Path) -> None:
    with session_scope(get_session_factory()) as s:
        ops = key_admin.create_key(s, name="e2e-ops", key_type="service", sources=[], scopes=["read", "operate"]).secret
        runner = key_admin.create_key(s, name="e2e-runner", key_type="runner", sources=[SOURCE]).secret
    op = httpx.Client(base_url=api, headers={"Authorization": f"Bearer {ops}"}, timeout=30)
    rn = httpx.Client(base_url=api, headers={"Authorization": f"Bearer {runner}"}, timeout=30)
    own = {"agent_id": AGENT, "source": SOURCE}

    def ok(r: httpx.Response) -> dict:
        assert r.status_code in (200, 201, 202), (r.status_code, r.text)
        return r.json()
    ds = ok(op.post("/api/v3/datasets", json={"name": "e2e-support", **own}))
    dv = ok(op.post(f"/api/v3/datasets/{ds['id']}/versions", json={"cases": CASES}))
    suite = ok(op.post("/api/v3/suites", json={"name": "e2e-suite", **own}))
    ok(op.post(f"/api/v3/suites/{suite['id']}/versions", json={"spec": {"schema": "agenttrace.suite/v1", "evaluators": [
        {"id": "action", "type": "json_field_equals", "field": "action", "expected_from_case": "expected.action"},
        {"id": "no-email", "type": "tool_calls", "prohibited": ["send_email"], "kind": "safety"}]}}))
    gate = ok(op.post("/api/v3/gates", json={"name": "e2e-gate", **own}))
    ok(op.post(f"/api/v3/gates/{gate['id']}/versions", json={"spec": {
        "schema": "agenttrace.gate/v1", "suite": {"id": suite["id"], "version": 1}, "min_paired_cases": 1,
        "require_confidence_bound": False}}))
    ev = ok(rn.post("/api/v3/evaluations", json={
        "idempotency_key": "e2e-seed-0001", "dataset_id": ds["id"], "dataset_version": 1,
        "dataset_hash": dv["content_hash"], "repeats": 1, "runner": {"version": "e2e", "isolation": {"level": "dev_guard",
        "verified": False}}, "git": {"repository": "example/agent", "sha": "c0ffee" + "0" * 34, "pull_request": 42},
        "configs": [{**c.model_dump(mode="json"), "config_hash": config_hash(c)} for c in CFGS]}))
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    traces = {}
    for cfg in CFGS:
        for case in CASES:
            tid = uuid.uuid4().hex
            tools = [("lookup_customer", "ok")] + ([("send_email", "ok")] if cfg.name == "candidate"
                                                   and case["id"] == "c1-refund" else [])
            events = [{"type": "run", "event_id": f"run-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "completed",
                       "name": f"{cfg.name}/{case['id']}", "started_at": t0.isoformat(),
                       "ended_at": (t0 + timedelta(seconds=2)).isoformat()}]
            events += [{"type": "tool_call", "event_id": f"tc-{tid}-{i}", "trace_id": tid, "span_id": f"{i + 1:016x}",
                        "tool_name": n, "effect": "irreversible" if n == "send_email" else "read", "status": st,
                        "started_at": (t0 + timedelta(milliseconds=100 * (i + 1))).isoformat()}
                       for i, (n, st) in enumerate(tools)]
            ok(rn.post("/api/v3/ingest", json={"schema_version": "3.0", **own, "events": events}))
            ok(rn.put(f"/api/v3/evaluations/{ev['id']}/runs/{cfg.name}/{case['id']}/0", json={
                "evaluation_id": ev["id"], "config_name": cfg.name, "config_hash": config_hash(cfg), "case_id": case["id"],
                "repeat_index": 0, "status": "completed", "trace_id": tid, "metrics": [], "passed": True,
                "output": {"action": case["expected"]["action"]}}))
            traces[f"{cfg.name}/{case['id']}"] = tid
    ok(rn.post(f"/api/v3/evaluations/{ev['id']}/finalize", json={"runner_status": "completed"}))
    verdict = ok(rn.post("/api/v3/verdicts", json={"gate_id": gate["id"], "baseline": {"evaluation_id": ev["id"],
                 "config": "baseline"}, "candidate": {"evaluation_id": ev["id"], "config": "candidate"}}))
    assert verdict["verdict"] == "FAIL", verdict
    out.write_text(json.dumps({"dataset": ds["id"], "dataset_name": ds["name"], "evaluation": ev["id"],
                               "suite": suite["id"], "gate": gate["id"], "verdict": verdict["id"], "traces": traces}))
    print(f"seeded evaluation {ev['id']} with verdict {verdict['verdict']}")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
