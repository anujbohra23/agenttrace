"""E3 through the real runner CLI against a token-mode API over TLS: a durable evaluation of a server dataset, a crash
and resume with the same idempotency key, refusals before anything runs, and bounded upload retries."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update

from agenttrace_runner.contract import Isolation, RunResult
from agenttrace_runner.remote import RemoteEvaluation, git_context
from app.db.models import AgentEvaluation, Trace
from app.db.session import session_scope
from app.v3.auth import create_key as legacy_key
from tests import test_runner_e1 as e1
from tests.runner_e1_entrypoints import AGENT, SOURCE
from tests.test_runner_e1 import E1, cli, config, key_file, runner_key

pytestmark = pytest.mark.db
api = e1.api  # the E1 fixture: a token-mode API on loopback, plain and TLS
GITHUB = {"GITHUB_REPOSITORY": "org/agent", "GITHUB_SHA": "b" * 40, "GITHUB_REF": "refs/pull/12/merge",
          "GITHUB_RUN_ID": "991"}


def operator(api: dict[str, Any], factory: Any) -> httpx.Client:
    with session_scope(factory) as s:
        k = legacy_key(s, "ops", ["read", "operate"])
    return httpx.Client(base_url=api["http"], headers={"Authorization": f"Bearer {k}"}, timeout=30)


def dataset(op: httpx.Client, cases: list[dict[str, Any]], *, name: str = "e3", agent: str = AGENT,
            source: str = SOURCE) -> dict[str, Any]:
    d = op.post("/api/v3/datasets", json={"name": name, "agent_id": agent, "source": source})
    assert d.status_code == 201, d.text
    v = op.post(f"/api/v3/datasets/{d.json()['id']}/versions", json={"cases": cases})
    assert v.status_code == 201, v.text
    return {**d.json(), "version": v.json()}


def run_cli(api: dict[str, Any], tmp: Path, secret: str, ds: str, entrypoint: str = "ok", *extra: str,
            popen: bool = False, out: str = "out", env: dict[str, str] | None = None) -> Any:
    return cli(["--registry", E1, "--dataset", ds, "--config", str(config(tmp / "cfg.json", entrypoint)),
                "--endpoint", api["https"], "--ca-file", str(api["ca"]), "--api-key-file", str(key_file(tmp, secret)),
                "--out", str(tmp / out), *extra], tmp=tmp, popen=popen, env_extra={**GITHUB, **(env or {})})


def test_the_runner_runs_a_server_dataset_as_a_durable_evaluation(api, factory, tmp_path) -> None:
    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {}}, {"id": "c2", "input": {}}])
    secret, kid = runner_key(factory)
    p = run_cli(api, tmp_path, secret, ds["id"], "leak_probe", "--repeats", "2", "--idempotency-key", "ci-run-0001")
    assert p.returncode == 0, p.stderr[-3000:]
    assert f"dataset e3 v1 (2 cases, {ds['version']['content_hash'][:12]})" in p.stdout
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    se = manifest["server_evaluation"]
    assert se["uploaded"] == 4 and se["server_status"] == "completed" and se["upload_failures"] == []
    assert manifest["cases_hash"] == ds["version"]["content_hash"] and manifest["cases_path"] == f"dataset:{ds['id']}@1"
    ev = op.get(f"/api/v3/evaluations/{se['id']}").json()
    assert ev["status"] == "completed" and ev["runner"]["key_id"] == kid and ev["summary"]["verification"] == \
        {"verified_complete": 4}
    assert ev["git"] == {"repository": "org/agent", "sha": "b" * 40, "ref": "refs/pull/12/merge", "pull_request": 12,
                         "run_id": "991"}
    runs = op.get(f"/api/v3/evaluations/{se['id']}/runs").json()["items"]
    assert [(r["case_id"], r["repeat_index"]) for r in runs] == [("c1", 0), ("c1", 1), ("c2", 0), ("c2", 1)]
    with session_scope(factory) as s:
        for r in runs:
            tr = s.get(Trace, r["trace_id"])
            assert tr is not None and tr.owner_key_id == kid and tr.telemetry_status == "complete"
            assert tr.attributes.get("agenttrace.runner.evaluation_id") in (None, se["id"])
    for r in runs:  # the agent never saw the runner key, and the uploaded records do not contain it either
        assert secret not in json.dumps(r) and r["reported"]["output"]["env"]["AGENTTRACE_INGEST_KEY"] != secret
    assert secret not in p.stdout + p.stderr


@pytest.mark.parametrize("killed_in,accepted_before_kill", [("baseline", 1), ("candidate", 3)])
def test_a_crashed_runner_resumes_with_the_same_idempotency_key(api, factory, tmp_path, killed_in,
                                                                accepted_before_kill) -> None:
    """Run order: base/c1, base/c2, cand/c1, cand/c2 (c2 sleeps). SIGKILL while base/c2 (or cand/c2) is in flight,
    then resume: accepted runs are skipped, the rest run once, nothing is duplicated, overwritten or reattributed."""
    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {"sleep_s": 0.1}}, {"id": "c2", "input": {"sleep_s": 3}}])
    secret, kid = runner_key(factory)
    second = ["--config", str(config(tmp_path / "cand.json", "slow", name="cand"))]
    proc = run_cli(api, tmp_path, secret, ds["id"], "slow", "--idempotency-key", "resume-0001", *second, popen=True)
    accepted = 0
    for line in proc.stdout:
        accepted += "upload=accepted" in line
        if accepted == accepted_before_kill:
            break
    proc.send_signal(signal.SIGKILL)  # a crash: nothing is finalized, one run is in flight
    proc.wait(timeout=30)
    ev_id = op.get("/api/v3/evaluations").json()["items"][0]["id"]
    mid = op.get(f"/api/v3/evaluations/{ev_id}").json()
    assert mid["status"] == "running" and mid["summary"]["recorded"] == accepted_before_kill
    before = {(r["config_name"], r["case_id"], r["repeat_index"]): r
              for r in op.get(f"/api/v3/evaluations/{ev_id}/runs").json()["items"]}
    again = run_cli(api, tmp_path, secret, ds["id"], "slow", "--idempotency-key", "resume-0001", *second, out="out2")
    assert again.returncode == 0, again.stderr[-3000:]
    assert f"evaluation {ev_id} resumed" in again.stdout
    assert again.stdout.count("skipped (resume)") == accepted_before_kill
    assert again.stdout.count("upload=accepted") == 4 - accepted_before_kill
    assert "advisory decision" not in again.stdout  # unequal local coverage: no comparison, no PASS
    manifest = json.loads((tmp_path / "out2" / "manifest.json").read_text())
    assert any("no local comparison" in n and "resumed" in n for n in manifest["notes"])
    assert not (tmp_path / "out2" / "comparison.json").exists()
    assert manifest["server_evaluation"]["resumed"] is True and manifest["server_evaluation"]["duplicates"] == 0
    done = op.get(f"/api/v3/evaluations/{ev_id}").json()
    assert done["status"] == "completed" and done["summary"]["evidence"]["status"] == "all_verified"
    assert {c: p["recorded"] for c, p in done["summary"]["per_config"].items()} == {"base": 2, "cand": 2}
    runs = op.get(f"/api/v3/evaluations/{ev_id}/runs").json()["items"]
    slots = [(r["config_name"], r["case_id"], r["repeat_index"]) for r in runs]
    assert sorted(slots) == [("base", "c1", 0), ("base", "c2", 0), ("cand", "c1", 0), ("cand", "c2", 0)]
    assert len({r["trace_id"] for r in runs}) == 4
    for r in runs:  # each record is attributed to its own slot, and runs accepted before the crash are unchanged
        rep = r["reported"]
        assert (rep["config_name"], rep["case_id"], rep["repeat_index"], rep["evaluation_id"]) == (*slots[runs.index(r)], ev_id)
        if (key := (r["config_name"], r["case_id"], r["repeat_index"])) in before:
            assert r["trace_id"] == before[key]["trace_id"] and r["recorded_at"] == before[key]["recorded_at"]
    with session_scope(factory) as s:  # whatever the killed in-flight run delivered is never referenced or counted
        orphans = s.scalars(select(Trace).where(Trace.owner_key_id == kid,
                                                Trace.id.not_in([r["trace_id"] for r in runs]))).all()
        assert len(orphans) <= 1 and all(o.status == "RUNNING" for o in orphans)
    third = run_cli(api, tmp_path, secret, ds["id"], "slow", "--idempotency-key", "resume-0001", *second, out="out3")
    assert third.returncode == 2 and "is already completed" in third.stderr  # once closed, never reopened


def test_throttled_telemetry_is_recorded_as_unverified_evidence(api, factory, tmp_path, monkeypatch) -> None:
    """HTTP 429 from ingest (a per-key quota of one event per minute): the agent's telemetry never arrives, the run
    is uploaded without a trace and kept as unverified evidence; the execution is accounted for, nothing is scorable."""
    from app.core.config import get_settings

    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {}}, {"id": "c2", "input": {}}])
    secret, _ = runner_key(factory)
    monkeypatch.setattr(get_settings(), "ingest_events_per_minute", 1)
    p = run_cli(api, tmp_path, secret, ds["id"], "ok", "--idempotency-key", "throttle-01")
    assert p.returncode == 0, p.stderr[-3000:]
    assert p.stdout.count("upload=accepted") == 2 and "status=completed" not in p.stdout
    r0 = json.loads((tmp_path / "out" / "base" / "c1" / "r0.json").read_text())
    assert r0["passed"] is None and r0["relay_stats"]["upstream_status"].get("429", 0) >= 1
    ev_id = json.loads((tmp_path / "out" / "manifest.json").read_text())["server_evaluation"]["id"]
    done = op.get(f"/api/v3/evaluations/{ev_id}").json()
    assert done["status"] == "completed" and done["summary"]["evidence"] == {
        "status": "none_verified", "scorable_runs": 0, "unverified_runs": 2, "not_executed_runs": 0, "missing_runs": 0}
    for run in op.get(f"/api/v3/evaluations/{ev_id}/runs").json()["items"]:
        assert run["verification"] == "evidence_incomplete" and run["runner_status"] == "failed"
        reasons = " ".join(run["verification_reasons"])
        assert "no trace" in reasons or "telemetry is incomplete" in reasons, reasons  # whatever got through
        assert "runner flagged" in reasons or run["trace_id"] is None


def test_an_abandoned_evaluation_cannot_be_resumed(api, factory, tmp_path) -> None:
    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {}}])
    secret, _ = runner_key(factory)
    first = run_cli(api, tmp_path, secret, ds["id"], "ok", "--idempotency-key", "abandon-0001")
    assert first.returncode == 0
    with session_scope(factory) as s:  # pretend that run crashed long ago instead of finalizing
        ev = s.scalars(select(AgentEvaluation)).one()
        assert ev.status == "completed"
    ds2 = dataset(op, [{"id": "c1", "input": {}}], name="e3b")
    from datetime import UTC, datetime, timedelta

    proc = run_cli(api, tmp_path, secret, ds2["id"], "slow", "--idempotency-key", "abandon-0002", popen=True,
                   out="o2")
    for line in proc.stdout:
        if line.startswith("cases="):
            break
    proc.send_signal(signal.SIGKILL)
    proc.wait(timeout=30)
    with session_scope(factory) as s:
        s.execute(update(AgentEvaluation).where(AgentEvaluation.idempotency_key == "abandon-0002")
                  .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    again = run_cli(api, tmp_path, secret, ds2["id"], "slow", "--idempotency-key", "abandon-0002", out="o3")
    assert again.returncode == 2 and "is already abandoned" in again.stderr, again.stderr[-1000:]


@pytest.mark.parametrize("problem", ["other_source", "other_agent", "no_key", "bad_spec", "missing_version"])
def test_the_runner_refuses_before_running_anything(api, factory, tmp_path, problem) -> None:
    op = operator(api, factory)
    ds = dataset(op, [{"id": "c1", "input": {}}], agent="another_agent" if problem == "other_agent" else AGENT,
                 source="src-unrelated" if problem == "other_source" else SOURCE)  # not one of the key's sources
    secret, _ = runner_key(factory)
    spec = {"bad_spec": "not-an-id", "missing_version": f"{ds['id']}@7"}.get(problem, ds["id"])
    if problem == "no_key":
        p = cli(["--registry", E1, "--dataset", spec, "--config", str(config(tmp_path / "cfg.json", "ok")),
                 "--endpoint", api["http"], "--out", str(tmp_path / "out")], tmp=tmp_path)
    else:
        p = run_cli(api, tmp_path, secret, spec)
    assert p.returncode == 2, (problem, p.stdout[-800:], p.stderr[-1500:])
    assert not (tmp_path / "out" / "manifest.json").exists()
    assert op.get("/api/v3/evaluations").json()["items"] == []
    expected = {"other_source": "not_found", "other_agent": "is for agent 'another_agent'", "no_key": "needs a runner key",
                "bad_spec": "--dataset must be", "missing_version": "not_found"}[problem]
    assert expected in p.stderr, p.stderr[-1500:]


# ---- upload retries (no server: a scripted transport) -----------------------------------------------------------

def _result(**over: Any) -> RunResult:
    base = {"run_id": "r", "evaluation_id": "e" * 32, "case_id": "c1", "config_name": "base", "config_hash": "h",
            "entrypoint": "ok", "entrypoint_version": "1", "agent_version": "1", "status": "completed",
            "trace_id": "a" * 32, "isolation": Isolation(level="dev_guard", mechanisms=[], notes=""),
            "started_at": "t", "ended_at": "t", "wall_clock_s": 0.1, "runner_version": "x", "sdk_version": "x",
            "python_version": "3.12", "platform": "p"}
    return RunResult.model_validate({**base, **over})


@pytest.mark.parametrize("script,outcome", [
    (["503", "503", "503"], "failed"),
    (["transport", "201"], "accepted"),
    (["transport", "200"], "duplicate"),  # the first attempt was accepted but its response was lost
    (["429", "201"], "accepted"),
    (["409"], "conflict"),
    (["401"], "failed"),  # never retried: the key was refused
])
def test_uploads_retry_only_transient_failures_and_never_claim_success(monkeypatch, script, outcome) -> None:
    import agenttrace_runner.remote as remote

    monkeypatch.setattr(remote.time, "sleep", lambda s: None)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        step = script[len(calls)]
        calls.append(step)
        if step == "transport":
            raise httpx.ReadError("connection reset", request=request)
        return httpx.Response(int(step), json={"error": {"code": "x", "message": "y"}} if step >= "400" else {})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        rem = RemoteEvaluation(http=http, endpoint="https://at.example", evaluation_id="e" * 32, status="running",
                               created=True)
        assert rem.upload(_result()) == outcome
    assert calls == script
    assert rem.uploaded == (1 if outcome == "accepted" else 0) and len(rem.failed) == (1 if outcome == "failed" else 0)


def test_git_context_prefers_flags_and_reads_github_actions() -> None:
    assert git_context(env=GITHUB) == {"repository": "org/agent", "sha": "b" * 40, "ref": "refs/pull/12/merge",
                                       "pull_request": 12, "run_id": "991"}
    assert git_context(sha="c" * 40, ref="refs/heads/main", env=GITHUB)["sha"] == "c" * 40
    assert "pull_request" not in git_context(ref="refs/heads/main", env={})
    assert git_context(env={}) == {}
