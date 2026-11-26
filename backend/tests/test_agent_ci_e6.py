"""E6 GitHub Agent CI: the steps the composite action runs (`python -m agenttrace_runner ci ...`), as units and end to
end against a real token-mode API with container isolation: trusted-code policy, input validation and injection,
summaries and artifacts, PASS / FAIL / revert / INCONCLUSIVE, missing credentials, budgets, baseline immutability."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from agenttrace_runner import ci
from agenttrace_runner import container as ctr
from app import keys as key_admin
from app.db.session import session_scope
from app.v3.auth import create_key as legacy_key
from tests import test_runner_e1 as e1
from tests.runner_helpers import EXTRA_PATH, ROOT

api = e1.api
FIXTURE = ROOT / "examples" / "agent_ci_fixture"


# ---- policy: a maintainer's decision about one commit ---------------------------------------------------------------

HEAD, OLD = "a" * 40, "b" * 40
M = frozenset({"maint", "lead"})


def pr(head: str = "org/repo", base: str = "org/repo", author: str = "dev", sha: str = HEAD,
       labels: tuple[str, ...] = ("agenttrace:trusted",)) -> dict[str, Any]:
    return {"pull_request": {"number": 7, "head": {"repo": {"full_name": head}, "sha": sha},
                             "base": {"repo": {"full_name": base}}, "user": {"login": author},
                             "labels": [{"name": n} for n in labels]}}


def review(login: str, state: str, sha: str = HEAD, at: str = "2026-11-26T10:00:00Z", rid: int = 1) -> dict[str, Any]:
    return {"id": rid, "user": {"login": login}, "state": state, "commit_id": sha, "submitted_at": at}


@pytest.mark.parametrize("event,payload,reviews,actor,trusted,why", [
    ("pull_request", pr(), [review("maint", "APPROVED")], "", True, "approved by maint"),
    ("pull_request_review", pr(), [review("maint", "APPROVED")], "", True, "approved by maint"),
    # the approval covers only the commit it was given on: a new push makes it stale
    ("pull_request", pr(sha=HEAD), [review("maint", "APPROVED", sha=OLD)], "", False, "earlier commit"),
    # the author cannot authorize their own code (GitHub forbids it; the policy checks too)
    ("pull_request", pr(author="maint"), [review("maint", "APPROVED")], "", False, "no maintainer other than"),
    ("pull_request", pr(), [review("random-collaborator", "APPROVED")], "", False, "no maintainer other than"),
    # a later decision by the same reviewer replaces the approval
    ("pull_request", pr(), [review("maint", "APPROVED", rid=1),
                            review("maint", "CHANGES_REQUESTED", at="2026-11-26T11:00:00Z", rid=2)], "", False, "no maintainer"),
    ("pull_request", pr(), [review("maint", "APPROVED", rid=1),
                            review("maint", "DISMISSED", at="2026-11-26T11:00:00Z", rid=2)], "", False, "no maintainer"),
    ("pull_request", pr(), [review("maint", "APPROVED", rid=1),
                            review("maint", "COMMENTED", at="2026-11-26T11:00:00Z", rid=2)], "", True, "approved"),
    ("pull_request", pr(labels=()), [review("maint", "APPROVED")], "", False, "label"),       # label removed
    ("pull_request", pr(head="fork/repo"), [review("maint", "APPROVED")], "", False, "fork"),
    ("pull_request_target", pr(), [review("maint", "APPROVED")], "", False, "pull_request_target"),
    ("push", pr(), [], "", False, "not an evaluation trigger"),
    ("workflow_dispatch", {}, [], "maint", True, "started by maintainer"),
    ("workflow_dispatch", {}, [], "dev", False, "not a trusted maintainer"),
    ("pull_request", pr(sha="not-a-sha"), [review("maint", "APPROVED", sha="not-a-sha")], "", False, "head commit"),
])
def test_trust_is_a_maintainers_decision_about_one_commit(event, payload, reviews, actor, trusted, why) -> None:
    ok, reason = ci.policy(event, payload, maintainers=M, reviews=reviews, actor=actor)
    assert ok is trusted and why in reason, reason


def test_nobody_is_trusted_without_a_configured_maintainer_list() -> None:
    for event, actor in (("pull_request", ""), ("workflow_dispatch", "maint")):
        ok, reason = ci.policy(event, pr(), maintainers=frozenset(), reviews=[review("maint", "APPROVED")], actor=actor)
        assert ok is False and "no trusted maintainers" in reason


def test_the_policy_command_reads_reviews_and_outputs_the_covered_commit(tmp_path, monkeypatch) -> None:
    ev = tmp_path / "event.json"
    ev.write_text(json.dumps(pr()))
    out, summ = tmp_path / "out", tmp_path / "summary.md"
    seen: list[tuple[str, int]] = []
    monkeypatch.setattr(ci, "fetch_reviews", lambda env, repo, n: seen.append((repo, n)) or [review("lead", "APPROVED")])
    env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(ev), "GITHUB_OUTPUT": str(out),
           "GITHUB_STEP_SUMMARY": str(summ), "GITHUB_REPOSITORY": "org/repo", "AT_TRUSTED_MAINTAINERS": "maint, lead"}
    assert ci.cmd_policy(env) == 0
    assert seen == [("org/repo", 7)] and f"trusted=true\nreason=head commit {HEAD[:12]} approved by lead" in out.read_text()
    assert f"sha={HEAD}" in out.read_text()
    ev.write_text(json.dumps(pr(head="fork/repo")))  # a fork: reviews are not even fetched
    seen.clear()
    ci.cmd_policy(env)
    assert seen == [] and "not evaluated" in summ.read_text()
    with pytest.raises(ci.CIError, match="logins"):
        ci.cmd_policy({**env, "AT_TRUSTED_MAINTAINERS": "maint; rm -rf /"})


def test_reviews_are_read_with_the_read_only_token_and_paginated(monkeypatch) -> None:
    import httpx as _httpx

    pages = {1: [review("maint", "COMMENTED", rid=i) for i in range(100)], 2: [review("maint", "APPROVED", rid=200)]}
    seen: list[Any] = []

    def handler(request: _httpx.Request) -> _httpx.Response:
        seen.append((request.headers["authorization"], request.url.params["page"]))
        return _httpx.Response(200, json=pages[int(request.url.params["page"])])
    real = _httpx.Client
    monkeypatch.setattr(_httpx, "Client", lambda **kw: real(transport=_httpx.MockTransport(handler), **kw))
    got = ci.fetch_reviews({"AT_GITHUB_TOKEN": "ghs_readonly"}, "org/repo", 7)
    assert len(got) == 101 and seen == [("Bearer ghs_readonly", "1"), ("Bearer ghs_readonly", "2")]
    with pytest.raises(ci.CIError, match="malformed"):
        ci.fetch_reviews({"AT_GITHUB_TOKEN": "t"}, "org/repo/../x", 7)


def test_workflows_trigger_on_every_trust_relevant_event_and_check_out_the_covered_commit() -> None:
    import yaml

    for f in (ROOT / "docs" / "examples" / "agenttrace-agent-ci.yml", ROOT / ".github" / "workflows" / "agent-ci.yml"):
        d = yaml.safe_load(f.read_text())
        on = d[True]
        assert set(on["pull_request"]["types"]) >= {"synchronize", "labeled", "unlabeled", "opened", "reopened"}
        assert set(on["pull_request_review"]["types"]) >= {"submitted", "dismissed"}
        assert "pull_request_target" not in on and d["concurrency"]["cancel-in-progress"] is True
    t = yaml.safe_load((ROOT / "docs" / "examples" / "agenttrace-agent-ci.yml").read_text())
    cand = next(s for s in t["jobs"]["candidate"]["steps"] if "checkout" in s.get("uses", ""))
    assert cand["with"]["ref"] == "${{ needs.policy.outputs.sha }}" and cand["with"]["persist-credentials"] is False
    assert t["permissions"] == {"contents": "read"}
    assert t["jobs"]["policy"]["permissions"] == {"contents": "read", "pull-requests": "read"}
    for job in ("baseline", "candidate", "gate"):
        assert t["jobs"][job]["environment"] == "agenttrace" and "permissions" not in t["jobs"][job]  # contents: read
    assert not any("checkout" in s.get("uses", "") for s in t["jobs"]["gate"]["steps"])  # the gate runs no PR code
    # no `run:` script anywhere interpolates an expression
    for f in (ROOT / ".github" / "actions" / "agenttrace-ci" / "action.yml", ROOT / ".github" / "workflows" / "agent-ci.yml",
              ROOT / "docs" / "examples" / "agenttrace-agent-ci.yml"):
        d = yaml.safe_load(f.read_text())
        steps = d.get("runs", {}).get("steps", []) + [s for j in d.get("jobs", {}).values() for s in j.get("steps", [])]
        assert all("${{" not in s.get("run", "") for s in steps), f


# ---- inputs, injection, sanitation --------------------------------------------------------------------------------

BASE_ENV = {"AT_SIDE": "baseline", "AT_ENDPOINT": "http://127.0.0.1:1", "AT_DATASET": "a" * 32 + "@1",
            "AT_REGISTRY": "pkg.mod:ENTRYPOINTS", "AT_AGENT_PATH": "src", "AT_CONFIG": "cfg.json",
            "AT_RUNNER_KEY": "atk_" + "x" * 43}


@pytest.mark.parametrize("name,value,match", [
    ("AT_DATASET", "a" * 32, "pinned"),                       # an unpinned dataset version
    ("AT_DATASET", "a" * 32 + "@1; rm -rf /", "pinned"),
    ("AT_REGISTRY", "pkg.mod:EP; curl evil", "package.module:ATTRIBUTE"),
    ("AT_REGISTRY", "$(id):X", "package.module:ATTRIBUTE"),
    ("AT_AGENT_PATH", "../outside", "relative path"),
    ("AT_AGENT_PATH", "/etc", "relative path"),
    ("AT_AGENT_PATH", "-rf", "relative path"),
    ("AT_CONFIG", "a/../../b.json", "relative path"),
    ("AT_CONFIG", "cfg.json\nAT_RUNNER_KEY=x", "control characters"),
    ("AT_CONFIG", "`touch x`.json", "relative path"),
    ("AT_SIDE", "baseline; id", "baseline or candidate"),
    ("AT_REPEATS", "11", "1 to 10"),
    ("AT_MAX_RUNS", "1e9", "1 to 10000"),
    ("AT_DEADLINE_S", "0", "1 to 900"),
])
def test_malformed_or_malicious_inputs_are_refused_before_anything_runs(tmp_path, name, value, match) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "cfg.json").write_text('{"name": "base", "entrypoint": "e"}')
    env = {**BASE_ENV, "GITHUB_WORKSPACE": str(tmp_path), name: value}
    with pytest.raises(ci.CIError, match=match):
        ci.cmd_run_side(env)
    assert not list(tmp_path.glob("**/runner.key"))  # no key file was ever written


def test_summaries_cannot_be_injected_and_never_carry_keys() -> None:
    key = "atk_" + "S" * 43
    hostile = f"x | y](https://evil.example) <script>alert(1)</script> `rm` {key} atk_{'z' * 30}"
    s = ci.md(hostile)
    assert "|" not in s.replace("\\|", "") and "](" not in s.replace("\\]\\(", "") and "<script>" not in s
    assert key not in s and "S" * 20 not in s and "atk\\_\\<redacted\\>" in s and "\n" not in ci.md("a\nb")
    v = {"id": "9" * 32, "verdict": "FAIL", "reasons": [{"outcome": "FAIL", "code": "x", "message": hostile}],
         "gate": {"version": 1, "content_hash": "g" * 64}, "suite": {"content_hash": "s" * 64},
         "dataset": {"content_hash": "d" * 64}, "baseline": {"evaluation_id": "b" * 32, "config_hash": "c" * 64},
         "candidate": {"evaluation_id": "e" * 32, "config_hash": "f" * 64}}
    text = ci.verdict_markdown(v, "https://agenttrace.example")
    assert key not in text and "<script>" not in text
    links = re.findall(r"\]\((https://[^)]+)\)", text)
    assert links == [f"https://agenttrace.example/agent-evaluations/verdicts/{'9' * 32}",
                     f"https://agenttrace.example/agent-evaluations/{'b' * 32}",
                     f"https://agenttrace.example/agent-evaluations/{'e' * 32}"]


def test_links_point_at_real_dashboard_routes() -> None:
    app = ROOT / "frontend" / "app" / "agent-evaluations"
    assert (app / "[id]" / "page.tsx").exists() and (app / "verdicts" / "[id]" / "page.tsx").exists()


@pytest.mark.parametrize("trusted,reason,gate_result,verdict,rc,msg", [
    ("true", "", "success", "PASS", 0, "PASS"),
    ("true", "", "failure", "FAIL", 1, "FAIL"),
    ("true", "", "failure", "INCONCLUSIVE", 1, "INCONCLUSIVE"),
    ("true", "", "failure", "NONE", 1, "not evaluated"),
    ("true", "", "cancelled", "", 1, "not evaluated"),
    ("true", "", "skipped", "", 1, "not evaluated"),
    ("true", "", "success", "", 1, "no verdict"),
    ("false", "fork pull request", "skipped", "", 1, "not evaluated: fork"),
    ("", "", "", "", 1, "not evaluated"),
])
def test_the_required_check_fails_closed(trusted, reason, gate_result, verdict, rc, msg) -> None:
    got, text = ci.decide(trusted, reason, gate_result, verdict)
    assert got == rc and msg in text


def test_a_missing_key_is_not_evaluated(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "cfg.json").write_text('{"name": "base", "entrypoint": "e"}')
    env = {**BASE_ENV, "AT_RUNNER_KEY": "", "GITHUB_WORKSPACE": str(tmp_path), "AT_AGENT_IMAGE": "img:1"}
    with pytest.raises(ci.CIError, match="not evaluated: no AgentTrace runner key"):
        ci.cmd_run_side(env)
    out = subprocess.run([sys.executable, "-m", "agenttrace_runner", "ci", "run-side"], capture_output=True, text=True,
                         env={"PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join(EXTRA_PATH),
                              **{k: v for k, v in env.items()}})
    assert out.returncode == 1 and "not evaluated" in out.stderr


def test_the_runner_never_receives_github_tokens() -> None:
    env = {"AT_RUNNER_KEY": "k", "ACTIONS_RUNTIME_TOKEN": "t", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "t",
           "GITHUB_TOKEN": "t", "INPUT_RUNNER-KEY": "k", "MY_SECRET": "s", "DB_PASSWORD": "p", "GITHUB_SHA": "abc",
           "PATH": "/bin"}
    assert ci.runner_env(env) == {"GITHUB_SHA": "abc", "PATH": "/bin"}


def test_artifacts_keep_only_the_sanitized_verdict(tmp_path) -> None:
    key = "atk_" + "K" * 43
    (tmp_path / "verdict.json").write_text(json.dumps({"note": key}))
    (tmp_path / "summary.md").write_text("ok")
    (tmp_path / "manifest.json").write_text("{}")
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "r0.json").write_text(key)
    ci.sanitize_dir(tmp_path, (key,))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["summary.md", "verdict.json"]
    assert key not in (tmp_path / "verdict.json").read_text()


# ---- end to end (Linux + Docker) ----------------------------------------------------------------------------------

SUITE = json.loads((FIXTURE / "suite.json").read_text())


def workspace(tmp: Path, *, regressed: bool = False, name: str = "ws") -> Path:
    ws = tmp / name
    for side in ("base", "head"):
        dst = ws / side / "examples" / "agent_ci_fixture"
        shutil.copytree(FIXTURE, dst)
        if side == "head" and regressed:
            p = dst / "agent.py"
            p.write_text(p.read_text().replace("REGRESSION = False", "REGRESSION = True"))
    return ws


@pytest.fixture
def seeded(api, factory) -> dict[str, Any]:
    with session_scope(factory) as s:
        op = legacy_key(s, "ops", ["read", "operate"])
        runner = key_admin.create_key(s, name="ci-runner", key_type="runner", sources=["agent-ci-fixture"],
                                      agents=["agent_ci_fixture"]).secret
    c = httpx.Client(base_url=api["http"], headers={"Authorization": f"Bearer {op}"}, timeout=30)
    own = {"agent_id": "agent_ci_fixture", "source": "agent-ci-fixture"}
    d = c.post("/api/v3/datasets", json={"name": "fixture", **own}).json()
    v = c.post(f"/api/v3/datasets/{d['id']}/versions", json={"jsonl": (FIXTURE / "cases.jsonl").read_text()}).json()
    s = c.post("/api/v3/suites", json={"name": "fixture-suite", **own}).json()
    c.post(f"/api/v3/suites/{s['id']}/versions", json={"spec": SUITE})
    g = c.post("/api/v3/gates", json={"name": "fixture-gate", **own}).json()
    c.post(f"/api/v3/gates/{g['id']}/versions", json={"spec": {"schema": "agenttrace.gate/v1",
                                                               "suite": {"id": s["id"], "version": 1}}})
    return {"api": api, "op": c, "runner": runner, "dataset": f"{d['id']}@{v['version']}", "gate": f"{g['id']}@1"}


def step(command: str, env: dict[str, str], tmp: Path, run_id: str = "4242") -> tuple[int, dict[str, str], str, str]:
    out, summ = tmp / f"{command}-{len(list(tmp.glob('*.out')))}.out", tmp / "summary.md"
    full = {"PATH": os.environ["PATH"], "HOME": str(tmp), "PYTHONPATH": os.pathsep.join(EXTRA_PATH),
            "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summ), "RUNNER_TEMP": str(tmp),
            "GITHUB_RUN_ID": run_id, "GITHUB_RUN_ATTEMPT": "1",
            **{k: v for k, v in os.environ.items() if k in ("DOCKER_HOST", "AGENTTRACE_RUNNER_SOCKET_DIR", "TMPDIR")}, **env}
    p = subprocess.run([sys.executable, "-m", "agenttrace_runner", "ci", command], env=full, capture_output=True,
                       text=True, timeout=1200)
    outputs = dict(ln.split("=", 1) for ln in out.read_text().splitlines()) if out.exists() else {}
    return p.returncode, outputs, p.stdout + p.stderr, summ.read_text() if summ.exists() else ""


def run_ci(seeded: dict[str, Any], ws: Path, tmp: Path, *, cand_config: str = "candidate", repeats: str = "3",
           max_runs: str = "36", run_id: str = "4242") -> dict[str, Any]:
    """One workflow run. A new commit (e.g. a revert) is a new GitHub run id, hence new idempotency keys."""
    common = {"AT_ENDPOINT": seeded["api"]["http"], "AT_RUNNER_KEY": seeded["runner"], "GITHUB_WORKSPACE": str(ws),
              "AT_DATASET": seeded["dataset"], "AT_REGISTRY": "agent_ci_fixture.agent:ENTRYPOINTS",
              "AT_REPEATS": repeats, "AT_MAX_RUNS": max_runs, "AT_DEADLINE_S": "60",
              "AT_CONTAINER_CONTEXT": str(ROOT / "runner" / "container")}
    res: dict[str, Any] = {}
    for side, path, cfg in (("baseline", "base", "baseline"), ("candidate", "head", cand_config)):
        rc, outs, log, _ = step("run-side", {**common, "AT_SIDE": side, "AT_AGENT_PATH": f"{path}/examples",
                                             "AT_CONFIG": f"{path}/examples/agent_ci_fixture/configs/{cfg}.json",
                                             "AT_OUT": str(tmp / f"out-{side}")}, tmp, run_id)
        res[side] = {"rc": rc, "outputs": outs, "log": log}
        if rc != 0:
            return res
        if side == "baseline":  # the baseline is finalized before any candidate code runs
            res["baseline_before"] = seeded["op"].get(f"/api/v3/evaluations/{outs['evaluation-id']}/runs").json()
    rc, outs, log, summ = step("gate", {"AT_ENDPOINT": seeded["api"]["http"], "AT_RUNNER_KEY": seeded["runner"],
                                        "AT_GATE": seeded["gate"], "AT_DASHBOARD_URL": "https://agenttrace.example",
                                        "AT_BASELINE_EVALUATION": res["baseline"]["outputs"]["evaluation-id"],
                                        "AT_BASELINE_CONFIG": res["baseline"]["outputs"]["config"],
                                        "AT_CANDIDATE_EVALUATION": res["candidate"]["outputs"]["evaluation-id"],
                                        "AT_CANDIDATE_CONFIG": res["candidate"]["outputs"]["config"],
                                        "AT_OUT": str(tmp / "out-gate")}, tmp, run_id)
    res["gate"] = {"rc": rc, "outputs": outs, "log": log, "summary": summ}
    drc, _, dlog, _ = step("decide", {"AT_TRUSTED": "true", "AT_GATE_RESULT": "success" if rc == 0 else "failure",
                                      "AT_VERDICT": outs.get("verdict", "")}, tmp)
    res["decide"] = {"rc": drc, "log": dlog}
    return res


def no_secret(seeded: dict[str, Any], tmp: Path, res: dict[str, Any]) -> None:
    key = seeded["runner"]
    assert key not in json.dumps(res)
    hits = [str(p) for p in tmp.rglob("*") if p.is_file() and key in p.read_text(errors="replace")]
    assert hits == [], hits


needs_docker = pytest.mark.skipif(not ctr.available(), reason=ctr.supported() or "needs a Docker daemon")


@pytest.mark.db
@needs_docker
def test_identical_baseline_and_candidate_pass(seeded, tmp_path) -> None:
    res = run_ci(seeded, workspace(tmp_path), tmp_path)
    assert res["baseline"]["rc"] == 0 and res["candidate"]["rc"] == 0, (res["baseline"]["log"][-1500:],
                                                                          res["candidate"]["log"][-1500:])
    runs = seeded["op"].get(f"/api/v3/evaluations/{res['baseline']['outputs']['evaluation-id']}/runs").json()["items"]
    assert res["gate"]["rc"] == 0 and res["gate"]["outputs"]["verdict"] == "PASS", (
        runs[0]["runner_status"], runs[0]["verification_reasons"], runs[0]["reported"].get("error"),
        runs[0]["reported"].get("relay_stats"), runs[0]["reported"].get("stderr_tail"))
    assert res["decide"]["rc"] == 0
    s = res["gate"]["summary"]
    assert "AgentTrace gate: PASS" in s and f"/agent-evaluations/verdicts/{res['gate']['outputs']['verdict-id']}" in s
    assert f"/agent-evaluations/{res['candidate']['outputs']['evaluation-id']}" in s
    assert sorted(p.name for p in (tmp_path / "out-gate").iterdir()) == ["summary.md", "verdict.json"]
    no_secret(seeded, tmp_path, res)


@pytest.mark.db
@needs_docker
def test_a_seeded_regression_fails_and_reverting_it_passes(seeded, tmp_path) -> None:
    bad = run_ci(seeded, workspace(tmp_path, regressed=True, name="bad"), tmp_path / "bad")
    assert bad["gate"]["rc"] == 3 and bad["gate"]["outputs"]["verdict"] == "FAIL", bad["gate"]["log"][-2000:]
    assert bad["decide"]["rc"] == 1
    codes = {r["code"] for r in json.loads((tmp_path / "bad" / "out-gate" / "verdict.json").read_text())["reasons"]}
    assert codes & {"stable_regression", "new_safety_failure"}, codes
    assert "stable\\_regression" in bad["gate"]["summary"]  # rendered (escaped) in the job summary
    # the baseline's evidence is unchanged by the candidate's run
    base_id = bad["baseline"]["outputs"]["evaluation-id"]
    after = seeded["op"].get(f"/api/v3/evaluations/{base_id}/runs").json()
    assert after == bad["baseline_before"]
    assert seeded["op"].get(f"/api/v3/evaluations/{base_id}").json()["status"] == "completed"
    good = run_ci(seeded, workspace(tmp_path, name="reverted"), tmp_path / "reverted", run_id="4243")  # the revert
    assert good["gate"]["outputs"]["verdict"] == "PASS" and good["decide"]["rc"] == 0
    no_secret(seeded, tmp_path, {**bad, **good})


@pytest.mark.db
@needs_docker
def test_noisy_evidence_is_inconclusive_and_fails_closed(seeded, tmp_path) -> None:
    res = run_ci(seeded, workspace(tmp_path), tmp_path, cand_config="noisy")
    assert res["gate"]["outputs"]["verdict"] in ("INCONCLUSIVE", "FAIL"), res["gate"]["log"][-2000:]
    assert res["gate"]["rc"] in (3, 4) and res["decide"]["rc"] == 1  # never PASS


@pytest.mark.db
@needs_docker
def test_the_run_budget_is_enforced_before_anything_runs(seeded, tmp_path) -> None:
    res = run_ci(seeded, workspace(tmp_path), tmp_path, max_runs="35")  # 12 cases x 3 repeats = 36
    assert res["baseline"]["rc"] == 2 and "exceeds --max-runs" in res["baseline"]["log"]
    assert seeded["op"].get("/api/v3/evaluations").json()["items"] == []  # no evaluation was even created
