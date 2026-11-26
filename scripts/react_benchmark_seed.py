"""Seed the ReAct grounding benchmark (examples/react_benchmark) into a DISPOSABLE AgentTrace (I1-I5 PR-0).

As an operator would: creates a source-bound runner key and an operator service key directly in that database (as
`python -m app.keys create` would), then through the public API registers the ReAct agent's policies, both datasets
(improve, holdout), the evaluator suite and the gate, each pinned by version. Never point it at a database you care
about. Writes a 0600 JSON file with the ids and keys.

The holdout dataset is uploaded and frozen here (its content hash is recorded) but nothing in the improvement
pipeline may read it: Phase 0 runs the improve set only.

    AGENTTRACE_DATABASE_URL=... python scripts/react_benchmark_seed.py http://127.0.0.1:8020 out.json
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

from app import keys as key_admin
from app.db.session import get_session_factory, session_scope
from external_react_agent import policies

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "examples" / "react_benchmark"
OWN = {"agent_id": "external_react_agent", "source": "sdk-external-react-agent"}


def main(api: str, out: Path) -> None:
    with session_scope(get_session_factory()) as s:
        ops = key_admin.create_key(s, name="react-bench-ops", key_type="service", sources=[],
                                   scopes=["read", "operate"]).secret
        runner = key_admin.create_key(s, name="react-bench-runner", key_type="runner", sources=[OWN["source"]],
                                      agents=[OWN["agent_id"]]).secret
    c = httpx.Client(base_url=api, headers={"Authorization": f"Bearer {ops}"}, timeout=30)

    def ok(r: httpx.Response) -> dict:
        assert r.status_code in (200, 201), (r.status_code, r.text)
        return r.json()
    registered = policies.register(c, "")
    datasets = {}
    for role in ("improve", "holdout"):
        d = ok(c.post("/api/v3/datasets", json={"name": f"react-grounding-{role}", **OWN,
                                                "description": f"ReAct grounding benchmark ({role} set, synthetic)"}))
        v = ok(c.post(f"/api/v3/datasets/{d['id']}/versions", json={
            "jsonl": (BENCH / "cases" / f"react_grounding_{role}.jsonl").read_text(),
            "note": f"{role} set: 12 synthetic cases, 6 mechanisms x 2, per-case search documents"}))
        datasets[role] = {"ref": f"{d['id']}@{v['version']}", "content_hash": v["content_hash"],
                          "case_count": v["case_count"]}
    suite = ok(c.post("/api/v3/suites", json={"name": "react-grounding-suite", **OWN}))
    sv = ok(c.post(f"/api/v3/suites/{suite['id']}/versions", json={"spec": json.loads((BENCH / "suite.json").read_text())}))
    gate = ok(c.post("/api/v3/gates", json={"name": "react-grounding-gate", **OWN}))
    gv = ok(c.post(f"/api/v3/gates/{gate['id']}/versions", json={"spec": {
        **json.loads((BENCH / "gate.json").read_text()), "suite": {"id": suite["id"], "version": sv["version"]}}}))
    result = {"datasets": datasets, "suite": f"{suite['id']}@{sv['version']}", "gate": f"{gate['id']}@{gv['version']}",
              "policies": registered, "ops_key": ops, "runner_key": runner}
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f, indent=1)
    print(json.dumps({k: v for k, v in result.items() if not k.endswith("_key")}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
