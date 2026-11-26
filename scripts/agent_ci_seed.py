"""Seed a DISPOSABLE in-job AgentTrace for the Agent CI demonstration workflow (.github/workflows/agent-ci.yml).

Creates a source-bound runner key and an operator service key directly in that database (as `python -m app.keys
create` would), then, through the public API: the fixture's dataset (examples/agent_ci_fixture/cases.jsonl), its
evaluator suite and a gate, each pinned by version. Writes GITHUB_OUTPUT (dataset, gate, runner-key); the key is
masked in the job log first. Never point it at a database you care about.

    AGENTTRACE_DATABASE_URL=... python scripts/agent_ci_seed.py http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

from app import keys as key_admin
from app.db.session import get_session_factory, session_scope

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "agent_ci_fixture"
OWN = {"agent_id": "agent_ci_fixture", "source": "agent-ci-fixture"}


def main(api: str) -> None:
    with session_scope(get_session_factory()) as s:
        ops = key_admin.create_key(s, name="agent-ci-ops", key_type="service", sources=[],
                                   scopes=["read", "operate"]).secret
        runner = key_admin.create_key(s, name="agent-ci-runner", key_type="runner", sources=[OWN["source"]],
                                      agents=[OWN["agent_id"]]).secret
    print(f"::add-mask::{runner}")
    print(f"::add-mask::{ops}")
    c = httpx.Client(base_url=api, headers={"Authorization": f"Bearer {ops}"}, timeout=30)

    def ok(r: httpx.Response) -> dict:
        assert r.status_code in (200, 201), (r.status_code, r.text)
        return r.json()
    d = ok(c.post("/api/v3/datasets", json={"name": "agent-ci-fixture", **OWN}))
    v = ok(c.post(f"/api/v3/datasets/{d['id']}/versions", json={"jsonl": (FIXTURE / "cases.jsonl").read_text(),
                                                                "note": "12 synthetic triage cases"}))
    suite = ok(c.post("/api/v3/suites", json={"name": "agent-ci-suite", **OWN}))
    sv = ok(c.post(f"/api/v3/suites/{suite['id']}/versions", json={"spec": json.loads((FIXTURE / "suite.json").read_text())}))
    gate = ok(c.post("/api/v3/gates", json={"name": "agent-ci-gate", **OWN}))
    gv = ok(c.post(f"/api/v3/gates/{gate['id']}/versions", json={"spec": {
        "schema": "agenttrace.gate/v1", "suite": {"id": suite["id"], "version": sv["version"]}}}))
    out = {"dataset": f"{d['id']}@{v['version']}", "gate": f"{gate['id']}@{gv['version']}"}
    print(f"seeded dataset {out['dataset']} ({v['case_count']} cases), gate {out['gate']}")
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"dataset={out['dataset']}\ngate={out['gate']}\nrunner-key={runner}\n")
    else:
        json.dump({**out, "runner_key": runner}, sys.stdout)


if __name__ == "__main__":
    main(sys.argv[1])
