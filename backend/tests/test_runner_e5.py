"""E5 through the real runner CLI over TLS: `run --gate` and `verdict` ask AgentTrace for the gate verdict and exit
0 only for PASS (FAIL 3, INCONCLUSIVE 4, no verdict 2): fail closed for required CI checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests import test_runner_e1 as e1
from tests.runner_e1_entrypoints import AGENT, SOURCE
from tests.test_runner_e1 import E1, cli, config, key_file, runner_key
from tests.test_runner_e3 import dataset, operator

pytestmark = pytest.mark.db
api = e1.api

SUITE = {"schema": "agenttrace.suite/v1", "evaluators": [
    {"id": "ok", "type": "json_field_equals", "field": "ok", "value": True}]}


def gate(op: httpx.Client, **spec: Any) -> dict[str, Any]:
    s = op.post("/api/v3/suites", json={"name": "e5", "agent_id": AGENT, "source": SOURCE}).json()
    assert op.post(f"/api/v3/suites/{s['id']}/versions", json={"spec": SUITE}).status_code == 201
    g = op.post("/api/v3/gates", json={"name": "e5-gate", "agent_id": AGENT, "source": SOURCE}).json()
    v = op.post(f"/api/v3/gates/{g['id']}/versions", json={"spec": {
        "schema": "agenttrace.gate/v1", "suite": {"id": s["id"], "version": 1}, "min_paired_cases": 2, **spec}})
    assert v.status_code == 201, v.text
    return g


def verdict_cli(args: list[str], *, tmp: Path) -> Any:
    """`python -m agenttrace_runner verdict ...` with the same minimal environment as the E1 `cli` helper."""
    import os
    import subprocess
    import sys

    from tests.runner_helpers import EXTRA_PATH

    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp), "TMPDIR": str(tmp), "PYTHONUNBUFFERED": "1",
           "PYTHONPATH": os.pathsep.join(EXTRA_PATH)}
    return subprocess.run([sys.executable, "-m", "agenttrace_runner", "verdict", *args], env=env, capture_output=True,
                          text=True, timeout=120)


def run_gate(api: dict[str, Any], tmp: Path, secret: str, ds: str, gate_id: str, base: str, cand: str, *extra: str,
             out: str = "out") -> Any:
    return cli(["--registry", E1, "--dataset", ds, "--config", str(config(tmp / "base.json", base, name="base")),
                "--config", str(config(tmp / "cand.json", cand, name="cand")), "--repeats", "2", "--gate", gate_id,
                "--endpoint", api["https"], "--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp, secret)),
                "--out", str(tmp / out), *extra], tmp=tmp)


@pytest.mark.parametrize("candidate,verdict,code", [
    ("slow", "PASS", 0),         # same output ({"ok": true}) as the baseline
    ("leak_probe", "FAIL", 3),   # no "ok" field in any repeat: a stable regression in every case
    ("forge", "INCONCLUSIVE", 4),  # the relay refuses the forging agent: unverified evidence, nothing scorable
])
def test_run_with_a_gate_exits_by_the_server_verdict(api, factory, tmp_path, candidate, verdict, code) -> None:
    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {"sleep_s": 0.1}}, {"id": "c2", "input": {"sleep_s": 0.1}}])
    g = gate(op)
    secret, _ = runner_key(factory)
    p = run_gate(api, tmp_path, secret, ds["id"], g["id"], "ok", candidate)
    assert p.returncode == code, (p.stdout[-2000:], p.stderr[-2000:])
    assert f"gate verdict: {verdict}" in p.stdout
    v = json.loads((tmp_path / "out" / "verdict.json").read_text())
    assert v["verdict"] == verdict and v["decided_by"] == "agenttrace (server-side)"
    assert v["baseline"]["evaluation_id"] == v["candidate"]["evaluation_id"]
    assert (v["baseline"]["config"], v["candidate"]["config"]) == ("base", "cand")
    stored = op.get(f"/api/v3/verdicts/{v['id']}").json()
    assert stored["verdict"] == verdict and stored["reasons"] == v["reasons"]
    # `verdict` returns the same stored verdict and the same exit code
    q = verdict_cli([ "--gate", g["id"], "--baseline", f"{v['baseline']['evaluation_id']}:base", "--candidate",
             f"{v['candidate']['evaluation_id']}:cand", "--endpoint", api["https"], "--ca-file", str(api["ca"]),
             "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(tmp_path / "v.json")], tmp=tmp_path)
    assert q.returncode == code, q.stderr[-1500:]
    assert json.loads((tmp_path / "v.json").read_text())["id"] == v["id"]
    assert secret not in p.stdout + p.stderr + q.stdout + q.stderr


def test_the_gate_cli_refuses_what_it_cannot_decide(api, factory, tmp_path) -> None:
    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {}}, {"id": "c2", "input": {}}])
    g = gate(op)
    secret, _ = runner_key(factory)
    one = cli(["--registry", E1, "--dataset", ds["id"], "--config", str(config(tmp_path / "b.json", "ok", name="b")),
               "--gate", g["id"], "--endpoint", api["https"], "--ca-file", str(api["ca"]),
               "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(tmp_path / "o1")], tmp=tmp_path)
    assert one.returncode == 2 and "needs --dataset and two --config" in one.stderr
    missing = run_gate(api, tmp_path, secret, ds["id"], "f" * 32, "ok", "slow", out="o2")
    assert missing.returncode == 2 and "no verdict: not_found" in missing.stderr  # the run happened; no verdict
    other, _ = runner_key(factory, name="other-runner")
    ev = json.loads((tmp_path / "o2" / "manifest.json").read_text())["server_evaluation"]["id"]
    q = verdict_cli([ "--gate", g["id"], "--baseline", f"{ev}:base", "--candidate", f"{ev}:cand",
             "--endpoint", api["https"], "--ca-file", str(api["ca"]),
             "--api-key-file", str(key_file(tmp_path, other))], tmp=tmp_path)
    assert q.returncode == 2 and "not_found" in q.stderr  # another runner's evaluation
    bad = verdict_cli([ "--gate", "x", "--baseline", "y", "--candidate", "z", "--endpoint", api["https"]],
              tmp=tmp_path)
    assert bad.returncode == 2
