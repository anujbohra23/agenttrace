"""I3 through the real runner CLI: ``agenttrace-runner experiment`` against a token-mode API over TLS.

The runner recomputes the candidate from its own baseline file, refuses on any mismatch before anything runs, executes
baseline and candidate (interleaved) as one durable E3 evaluation, resumes after a crash, and concludes with the
server's E5 verdict. Plus parity between the runner's and the server's patch implementations."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from agenttrace_runner import patch as rpatch
from agenttrace_runner.contract import RunConfig, config_hash
from app.core.ids import new_id
from app.db.models import AgentDiagnosis, AgentEvalRun, ImprovementExperiment
from app.db.session import session_scope
from app.improve import ops as sops
from app.v3.auth import create_key as legacy_key
from tests import test_runner_e1 as e1
from tests.runner_e1_entrypoints import AGENT, SOURCE
from tests.runner_helpers import EXTRA_PATH
from tests.test_runner_e1 import E1, key_file, runner_key

api = e1.api

# ---- parity: the runner's patch.py and the server's ops.apply -----------------------------------------------------

SURFACE = {"schema": "agenttrace.surface/v1", "entrypoint": "tunable", "max_ops_per_candidate": 3, "settings": [
    {"path": "system_prompt", "type": "string", "dimension": "prompt", "risk": "medium", "max_length": 400,
     "placeholders": ["system_time"], "default": "You help.\n\nTime: {system_time}"},
    {"path": "top_k", "type": "integer", "dimension": "retrieval", "risk": "low", "min": 1, "max": 10, "default": 5},
    {"path": "temp", "type": "number", "dimension": "model", "risk": "low", "min": 0, "max": 1},
    {"path": "mode", "type": "enum", "dimension": "workflow", "values": ["a", "b"]},
    {"path": "strict", "type": "boolean", "dimension": "workflow"}]}
OPS: list[list[Any]] = [
    [{"op": "set_setting", "path": "top_k", "value": 3}],
    [{"op": "append_instruction", "path": "system_prompt", "text": "Cite sources."}],
    [{"op": "set_setting", "path": "system_prompt", "value": "New.\n\n{system_time}"},
     {"op": "append_instruction", "path": "system_prompt", "text": "\nMore."}],
    [{"op": "set_setting", "path": "temp", "value": 0.5}, {"op": "set_setting", "path": "mode", "value": "b"}],
    [{"op": "set_setting", "path": "strict", "value": True}],
    # refused, by both
    [{"op": "set_setting", "path": "model", "value": "evil"}],  # undeclared
    [{"op": "set_setting", "path": "top_k", "value": 11}],
    [{"op": "set_setting", "path": "top_k", "value": "3"}],
    [{"op": "set_setting", "path": "top_k", "value": True}],
    [{"op": "set_setting", "path": "strict", "value": 1}],
    [{"op": "set_setting", "path": "mode", "value": "c"}],
    [{"op": "append_instruction", "path": "top_k", "text": "x"}],
    [{"op": "append_instruction", "path": "system_prompt", "text": "{system_time.__class__.__mro__}"}],
    [{"op": "append_instruction", "path": "system_prompt", "text": "{__import__('os').system('id')}"}],
    [{"op": "append_instruction", "path": "system_prompt", "text": "{0}"}],
    [{"op": "append_instruction", "path": "system_prompt", "text": "unbalanced {"}],
    [{"op": "append_instruction", "path": "system_prompt", "text": "x" * 1501}],
    [{"op": "append_instruction", "path": "system_prompt", "text": ""}],
    [{"op": "set_setting", "path": "system_prompt", "value": "y" * 401}],
    [{"op": "exec", "path": "top_k", "code": "import os"}],
    [{"op": "set_setting", "path": "top_k", "value": 3, "extra": 1}],
    [{"op": "set_setting", "path": "../etc", "value": 1}],
    [{"op": "set_setting", "path": "top_k"}],
    [{"op": "set_setting", "path": "top_k", "value": 3}] * 4,
    ["set_setting top_k 3"],
    [],
]


@pytest.mark.parametrize("ops", OPS, ids=[str(i) for i in range(len(OPS))])
@pytest.mark.parametrize("baseline", [{}, {"top_k": 4, "system_prompt": "Base {system_time}"}])
def test_the_runner_applies_patches_exactly_like_the_server(ops, baseline) -> None:
    norm = sops.validate_surface(SURFACE)
    server, problems = sops.apply(norm, baseline, ops) if ops else (None, ["no ops"])
    try:
        runner = rpatch.apply(norm, baseline, ops)
    except rpatch.PatchError:
        runner = None
    assert (runner is None) == bool(problems), (ops, problems)
    if runner is not None:
        assert runner == server
        assert runner is not baseline and baseline == dict(baseline)


def test_verify_refuses_hash_mismatches() -> None:
    norm = sops.validate_surface(SURFACE)
    base = RunConfig(name="base", entrypoint="tunable", settings={})
    ops = [{"op": "set_setting", "path": "top_k", "value": 3}]
    cand = rpatch.verify(norm, base, ops, name="cand", baseline_hash=config_hash(base),
                         candidate_hash=config_hash(RunConfig(name="cand", entrypoint="tunable", settings={"top_k": 3})))
    assert cand.settings == {"top_k": 3}
    with pytest.raises(rpatch.PatchError, match="local baseline"):
        rpatch.verify(norm, base, ops, name="cand", baseline_hash="0" * 64, candidate_hash=config_hash(cand))
    with pytest.raises(rpatch.PatchError, match="recomputed candidate"):
        rpatch.verify(norm, base, ops, name="cand", baseline_hash=config_hash(base), candidate_hash="1" * 64)
    with pytest.raises(rpatch.PatchError, match="entrypoint"):
        rpatch.candidate({**norm, "entrypoint": "other"}, base, ops, "cand")


# ---- end to end through the CLI ---------------------------------------------------------------------------------

CASES = [{"id": f"c{i}", "input": {"q": i}, "expected": {"action": "refund"}} for i in range(1, 5)]
SUITE = {"schema": "agenttrace.suite/v1", "evaluators": [
    {"id": "action", "type": "json_field_equals", "field": "action", "expected_from_case": "expected.action"}]}
GATE = {"schema": "agenttrace.gate/v1", "min_paired_cases": 2, "max_flaky_cases": 4}
LOCAL_SURFACE = {"schema": "agenttrace.surface/v1", "entrypoint": "tunable", "max_ops_per_candidate": 3, "settings": [
    {"path": "top_k", "type": "integer", "dimension": "retrieval", "risk": "low", "min": 1, "max": 10, "default": 5}]}


def ok(r: httpx.Response, *codes: int) -> dict[str, Any]:
    assert r.status_code in (codes or (200, 201)), r.text
    out: dict[str, Any] = r.json()
    return out


def run(args: list[str], tmp: Path, *, popen: bool = False, timeout: float = 300) -> Any:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp), "TMPDIR": str(tmp), "PYTHONUNBUFFERED": "1",
           "PYTHONPATH": os.pathsep.join(EXTRA_PATH)}
    argv = [sys.executable, "-m", "agenttrace_runner", *args]
    if popen:
        return subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)


@pytest.fixture
def lab(api, factory, tmp_path):
    """Datasets, suite, gate and surface; a real baseline evaluation run by the CLI and scored; a diagnosis record of
    it (inserted: the diagnosis model is tested in I1); a human-authored proposal top_k 5 -> 3, approved."""
    with session_scope(factory) as s:
        keys = {"op": legacy_key(s, "ops", ["read", "operate"]), "approver": legacy_key(s, "approver", ["read", "approve"])}
    op = httpx.Client(base_url=api["http"], headers={"Authorization": f"Bearer {keys['op']}"}, timeout=30)
    ap = httpx.Client(base_url=api["http"], headers={"Authorization": f"Bearer {keys['approver']}"}, timeout=30)
    own = {"agent_id": AGENT, "source": SOURCE}
    d = ok(op.post("/api/v3/datasets", json={"name": "i3", **own}))
    dv = ok(op.post(f"/api/v3/datasets/{d['id']}/versions", json={"cases": CASES}))
    suite = ok(op.post("/api/v3/suites", json={"name": "i3", **own}))
    ok(op.post(f"/api/v3/suites/{suite['id']}/versions", json={"spec": SUITE}))
    gate = ok(op.post("/api/v3/gates", json={"name": "i3", **own}))
    ok(op.post(f"/api/v3/gates/{gate['id']}/versions", json={"spec": {**GATE, "suite": {"id": suite["id"], "version": 1}}}))
    surface = ok(op.post("/api/v3/surfaces", json={"name": "i3", **own}))
    ok(op.post(f"/api/v3/surfaces/{surface['id']}/versions", json={"spec": LOCAL_SURFACE}))
    secret, kid = runner_key(factory)
    base = tmp_path / "baseline.json"
    base.write_text(json.dumps({"name": "base", "entrypoint": "tunable", "settings": {}}))
    p = run(["run", "--registry", E1, "--dataset", d["id"], "--config", str(base), "--endpoint", api["https"],
             "--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp_path, secret)), "--out",
             str(tmp_path / "phase0")], tmp_path)
    assert p.returncode == 0, p.stderr[-3000:]
    ev_id = json.loads((tmp_path / "phase0" / "manifest.json").read_text())["server_evaluation"]["id"]
    sc = ok(op.post(f"/api/v3/evaluations/{ev_id}/scores", json={"suite_id": suite["id"]}))
    with session_scope(factory) as s:
        did = new_id()
        s.add(AgentDiagnosis(id=did, agent_id=AGENT, source=SOURCE, evaluation_id=ev_id, scoring_id=sc["id"],
                             suite_hash=sc["suite"]["content_hash"], dataset_version_id=dv["id"],
                             dataset_hash=dv["content_hash"], config_name="base", status="COMPLETED",
                             facts=[{"fact_id": "F1", "evaluator": "action", "type": "json_field_equals", "kind": "quality", "failed_runs": 4}],
                             summary="action wrong", hypotheses=[], rejected=[], provider="ollama", model="test",
                             prompt_version="t", requested_by="test"))
    g = ok(op.post("/api/v3/proposal-generations/manual", json={
        "diagnosis_id": did, "surface_id": surface["id"], "candidates": [{
            "title": "Three results", "addresses_facts": ["F1"], "addresses_hypotheses": [],
            "ops": [{"op": "set_setting", "path": "top_k", "value": 3}], "rationale": "r", "expected_effect": "e",
            "risks": []}]}))
    prop = g["proposals"][0]
    assert prop["screen_status"] == "VALID", prop
    ok(ap.post(f"/api/v3/proposals/{prop['id']}/approve", json={}))
    (tmp_path / "surface.json").write_text(json.dumps(LOCAL_SURFACE))
    yield {"api": api, "op": op, "ap": ap, "secret": secret, "kid": kid, "proposal": prop, "gate": gate["id"],
           "baseline": base, "tmp": tmp_path, "factory": factory, "dataset": d["id"]}
    op.close()
    ap.close()


def experiment(e: dict[str, Any], *, approve: bool = True, **kw: Any) -> dict[str, Any]:
    x = ok(e["op"].post("/api/v3/improvement-experiments", json={
        "proposal_id": e["proposal"]["id"], "gate_id": e["gate"], "repeats": 2,
        "idempotency_key": f"exp-{new_id()[:16]}", **kw}))
    if approve:
        x = ok(e["ap"].post(f"/api/v3/improvement-experiments/{x['id']}/approve", json={}))
    return x


def exp_cli(e: dict[str, Any], x: dict[str, Any], *, baseline: Path | None = None, surface: Path | None = None,
            secret: str | None = None, out: str = "exp", popen: bool = False) -> Any:
    return run(["experiment", "--experiment", x["id"], "--registry", E1, "--baseline-config",
                str(baseline or e["baseline"]), "--surface", str(surface or e["tmp"] / "surface.json"),
                "--endpoint", e["api"]["https"], "--ca-file", str(e["api"]["ca"]), "--api-key-file",
                str(key_file(e["tmp"], secret or e["secret"])), "--out", str(e["tmp"] / out)], e["tmp"], popen=popen)


def test_the_runner_executes_an_approved_experiment_end_to_end(lab) -> None:
    before = lab["baseline"].read_text()
    x = experiment(lab)
    p = exp_cli(lab, x)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert "recomputed locally and verified" in p.stdout and "gate verdict (E5, authoritative): PASS" in p.stdout
    assert "measured change vs baseline (i3-measure/1): IMPROVED" in p.stdout and "release eligible: False" in p.stdout
    assert lab["baseline"].read_text() == before  # the customer's configuration is never written
    out = lab["tmp"] / "exp"
    cand = json.loads((out / "candidate.json").read_text())
    assert cand["settings"] == {"top_k": 3} and cand["config_hash"] == x["candidate_config"]["config_hash"]
    y = ok(lab["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))
    assert y["status"] == "COMPLETED" and y["runner"]["key_id"] == lab["kid"]
    assert y["results"]["gate_verdict"]["verdict"] == "PASS" and y["results"]["measured_outcome"] == "IMPROVED"
    assert y["results"]["release_eligibility"]["eligible"] is False
    assert y["runner"]["reported"]["candidate_config_hash"] == cand["config_hash"]
    assert y["evaluation"]["status"] == "completed" and y["evaluation"]["summary"]["verification"] == \
        {"verified_complete": 16}
    with session_scope(lab["factory"]) as s:  # the agent really received the candidate settings; runs interleaved
        runs = s.query(AgentEvalRun).filter_by(evaluation_id=y["evaluation"]["id"]).order_by(AgentEvalRun.recorded_at).all()
        assert {r.config_name: r.reported["output"]["settings"] for r in runs} == {"base": {}, x["candidate_config"]["name"]: {"top_k": 3}}
        assert [r.config_name for r in runs[:4]] == ["base", x["candidate_config"]["name"]] * 2
    # a rerun after completion refuses (the experiment is finished)
    again = exp_cli(lab, x, out="again")
    assert again.returncode == 2 and "is COMPLETED" in again.stderr


def test_the_runner_refuses_before_anything_runs(lab, factory) -> None:
    x = experiment(lab, approve=False)
    p = exp_cli(lab, x)
    assert p.returncode == 2 and "not been approved" in p.stderr
    ok(lab["op"].post(f"/api/v3/improvement-experiments/{x['id']}/cancel", json={}))
    x = experiment(lab)
    tampered = lab["tmp"] / "tampered.json"
    tampered.write_text(json.dumps({"name": "base", "entrypoint": "tunable", "settings": {"top_k": 3}}))
    p = exp_cli(lab, x, baseline=tampered)
    assert p.returncode == 2 and "is not the experiment's baseline" in p.stderr
    other = lab["tmp"] / "surface2.json"
    other.write_text(json.dumps({**LOCAL_SURFACE, "settings": [{**LOCAL_SURFACE["settings"][0], "max": 5}]}))
    p = exp_cli(lab, x, surface=other)
    assert p.returncode == 2 and "differs from the local declaration" in p.stderr
    foreign, _ = runner_key(factory, sources=["somewhere-else"], name="foreign")
    p = exp_cli(lab, x, secret=foreign)
    assert p.returncode == 2
    assert ok(lab["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))["status"] == "APPROVED"  # nothing claimed


def test_a_crashed_runner_resumes_the_same_evaluation(lab) -> None:
    with session_scope(lab["factory"]) as s:
        assert s.query(ImprovementExperiment).count() == 0
    slow_cases = [{**c, "input": {"sleep_s": 1.0}} for c in CASES]
    d = ok(lab["op"].post("/api/v3/datasets/" + lab["dataset"] + "/versions", json={"cases": slow_cases}))
    x = experiment(lab, dataset_version=d["version"])
    p = exp_cli(lab, x, popen=True, out="first")
    seen = ""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and seen.count("upload=accepted") < 3:
        line = p.stdout.readline()
        if not line:
            break
        seen += line
    p.send_signal(signal.SIGKILL)
    p.wait(timeout=30)
    assert seen.count("upload=accepted") >= 3, seen
    y = ok(lab["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))
    assert y["status"] == "RUNNING" and y["evaluation"]["status"] == "running"
    q = exp_cli(lab, x, out="second")
    assert q.returncode == 0, q.stdout[-3000:] + q.stderr[-3000:]
    assert "resumed" in q.stdout and "skipped (resume)" in q.stdout
    z = ok(lab["op"].get(f"/api/v3/improvement-experiments/{x['id']}"))
    assert z["status"] == "COMPLETED" and z["evaluation"]["id"] == y["evaluation"]["id"]
    assert z["evaluation"]["summary"]["recorded"] == 16
