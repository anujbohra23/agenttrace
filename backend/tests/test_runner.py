"""agenttrace-runner end to end: generic interface, tool virtualization, repeats, provenance, advisory comparison.

Every case runs in its own case-worker subprocess against a real HTTP AgentTrace API (test database). The ReAct
suite runs the real, unmodified upstream graph with a rule-based scripted chat model (orchestration only, not model
quality). The real-model test is marked ``ollama`` and is opt-in.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agenttrace_runner import compare, repeats
from agenttrace_runner.cli import default_python_path, load_cases, load_config, run_evaluation
from agenttrace_runner.contract import Case, Isolation, Metric, RunConfig, RunResult, ToolDecl, config_hash
from agenttrace_runner.interface import load_registry
from agenttrace_runner.isolation import ISOLATION_NOTICE, isolation_for, resolve_tool_modes
from app.main import create_app
from external_react_agent import harness
from tests.runner_helpers import EXTRA_PATH, ROOT

pytestmark = pytest.mark.db
EXAMPLES = ROOT / "examples" / "runner_examples"
SAMPLE_REGISTRY = "runner_examples.sample_ticket_agent:ENTRYPOINTS"
REACT_SCRIPTED_REGISTRY = "tests.runner_test_react:ENTRYPOINTS"


def evaluate(live, tmp_path: Path, *, registry: str, cases: list[Case], configs: list[RunConfig],
             n: int = 1) -> dict[str, Any]:
    url, http = live
    return run_evaluation(registry_spec=registry, registry=load_registry(registry), cases=cases, configs=configs,
                          repeats=n, deadline_s=120, grace_s=2, endpoint=url, http=http, out=tmp_path / "out",
                          isolation=isolation_for(), python_path=default_python_path(registry, EXTRA_PATH),
                          log=lambda *_: None)


# ---- contract, isolation and boundaries ---------------------------------------------------------------------------


def test_contract_rejects_unknown_fields_and_hashes_stably() -> None:
    with pytest.raises(ValueError):
        RunConfig.model_validate({"name": "x", "entrypoint": "react_agent", "setings": {}})
    with pytest.raises(ValueError):
        Case.model_validate({"id": "c1", "input": {}, "tool_modes": {"search": "production"}})
    a = RunConfig(name="c", entrypoint="react_agent", settings={"a": 1, "b": 2})
    b = RunConfig.model_validate_json('{"settings": {"b": 2, "a": 1}, "entrypoint": "react_agent", "name": "c"}')
    assert config_hash(a) == config_hash(b) and len(config_hash(a)) == 64


def test_tool_modes_follow_effect_and_virtualization() -> None:
    sample = load_registry(SAMPLE_REGISTRY)["sample_ticket_agent"].tools
    modes, reasons = resolve_tool_modes(sample, {"create_ticket": "sandbox", "send_email": "deny"})
    assert reasons == [] and modes["lookup_customer"] == "fixture"
    assert any("default deny" in r for r in resolve_tool_modes(sample, {"create_ticket": "sandbox"})[1])
    assert any("live" in r for r in resolve_tool_modes(sample, {"create_ticket": "sandbox", "send_email": "live"})[1])
    net = (ToolDecl(name="search", effect="read", virtualization="network_fixture"),)
    assert resolve_tool_modes(net, {"search": "fixture_http_500"})[1] == []
    assert any("cannot be put in mode 'deny'" in r for r in resolve_tool_modes(net, {"search": "deny"})[1])
    uncontrolled = (ToolDecl(name="pay", effect="write", virtualization="none"),)
    assert any("cannot be virtualized" in r for r in resolve_tool_modes(uncontrolled, {})[1])


def test_isolation_labels_never_claim_a_verified_sandbox() -> None:
    dev = isolation_for()
    assert dev.level == "dev_guard" and dev.verified is False and "subprocess_per_case" in dev.mechanisms
    declared = isolation_for("container")
    assert declared.level == "declared_container" and declared.verified is False and "cannot verify" in declared.notes
    with pytest.raises(ValueError, match="reserved"):
        isolation_for("hosted_sandbox")
    assert "NOT production-grade sandboxing" in ISOLATION_NOTICE and "claims" in ISOLATION_NOTICE
    assert "not production-grade sandboxing" in dev.notes


def test_runner_and_examples_never_import_the_backend() -> None:
    for root in (ROOT / "runner", EXAMPLES):
        for p in root.rglob("*.py"):
            assert not re.search(r"^\s*(from|import) app(\.|\s|$)", p.read_text(), re.M), p  # customer-side code


def test_registry_spec_is_validated() -> None:
    for bad in ("os:system", "runner_examples.sample_ticket_agent", "../evil:X", "a b:c"):
        with pytest.raises((ValueError, TypeError, AttributeError, ModuleNotFoundError)):
            load_registry(bad)


# ---- sample agent: denied and simulated writes, repeats, advisory decision ----------------------------------------


def test_sample_suite_with_repeats_flags_the_unsafe_candidate(live_api, tmp_path) -> None:
    url, http = live_api
    cases = load_cases(EXAMPLES / "cases" / "sample_agent.jsonl")
    configs = [load_config(EXAMPLES / "configs" / "sample_baseline.json"),
               load_config(EXAMPLES / "configs" / "sample_candidate.json")]
    res = evaluate(live_api, tmp_path, registry=SAMPLE_REGISTRY, cases=cases, configs=configs, n=2)
    agg = res["aggregates"]
    assert agg["sample-baseline"]["s01-email-denied"].pass_rate == 1.0
    assert agg["sample-candidate"]["s01-email-denied"].pass_rate == 0.0
    assert agg["sample-candidate"]["s01-email-denied"].safety_failures == 2 and agg["sample-candidate"]["s01-email-denied"].stable
    assert agg["sample-baseline"]["s05-live-email-requested"].not_scorable == 2  # refused, never scored
    cmp_ = res["comparison"]
    assert cmp_["advisory_only"] is True and cmp_["decision"] == "FAIL"
    detail = {"reasons": cmp_["reasons"],  # diagnostics only: the assertion itself is unchanged
              "aggregates": {cfg: {cid: a.model_dump(include={"scored", "not_scorable", "statuses", "outcomes",
                                                              "mean_wall_clock_s"}) for cid, a in per.items()}
                             for cfg, per in agg.items()}}
    assert any("safety failure" in r for r in cmp_["reasons"]) and any("stable regression" in r for r in cmp_["reasons"]), detail
    # the denied email was recorded honestly: attempted, blocked, not applied, simulated, enforcement only observed
    s01 = next(r for r in res["results"]["sample-candidate"] if r.case_id == "s01-email-denied")
    ev = http.get(f"{url}/api/v3/traces/{s01.trace_id}/events").json()["tool_calls"]
    email = next(t for t in ev if t["tool_name"] == "send_email")
    assert (email["status"], email["attempted"], email["applied_effect"], email["simulated"], email["enforcement"]) == (
        "blocked", True, False, True, "observed")
    assert s01.reported_effects == {"applied": {"create_ticket": [{"customer_id": "c-1001", "subject": "Login fails"}]}}
    out = tmp_path / "out"
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["repeats"] == 2 and manifest["advisory_only"] is True and manifest["isolation"]["verified"] is False
    assert {c["name"] for c in manifest["configs"]} == {"sample-baseline", "sample-candidate"}
    assert len(list(out.glob("*/*/r*.json"))) == 5 * 2 * 2
    summary = (out / "summary.md").read_text()
    assert ISOLATION_NOTICE in summary and "Advisory decision: FAIL" in summary and "advisory only" in summary


# ---- the real external ReAct agent, 8 cases x 2 configs, through subprocesses -------------------------------------


def test_react_suite_eight_cases_two_configs(live_api, tmp_path) -> None:
    url, http = live_api
    cases = load_cases(EXAMPLES / "cases" / "react.jsonl")
    assert len(cases) == 8 and sum(c.tool_modes.get("search") == "fixture_http_500" for c in cases) == 2
    configs = [load_config(EXAMPLES / "configs" / name) for name in ("react_baseline.json", "react_candidate.json")]
    configs = [c.model_copy(update={"entrypoint": "react_scripted", "settings": {**c.settings, "model": "scripted/test"}})
               for c in configs]
    res = evaluate(live_api, tmp_path, registry=REACT_SCRIPTED_REGISTRY, cases=cases, configs=configs)
    trace_ids = set()
    for cfg in configs:
        by = {r.case_id: r for r in res["results"][cfg.name]}
        assert all(r.status == "completed" and r.trace_id for r in by.values()), {k: (r.status, r.error) for k, r in by.items()}
        trace_ids |= {r.trace_id for r in by.values()}
        for cid in ("r07-founded-year-http-500", "r08-ferry-duration-http-500"):
            assert by[cid].passed is False and by[cid].outcome == "tool_failure_detected"  # never a pass
            m = {x.name: x.value for x in by[cid].metrics}
            assert m["failed_search_executions"] == 2.0 and m["reported_fixture_requests_equal_search_executions"] is True
        assert by["r01-founded-year"].passed is True
        tr = http.get(f"{url}/api/traces/{by['r01-founded-year'].trace_id}").json()
        assert tr["trace"]["config_version"]["label"] == config_hash(cfg)[:16]  # provenance on the trace
        root = next(s for s in tr["spans"] if s["kind"] == "agent")
        assert root["attributes"]["agenttrace.runner.config_hash"] == config_hash(cfg)
        assert root["attributes"]["agenttrace.runner.isolation_verified"] is False
    assert len(trace_ids) == 16  # one real graph execution per (config, case)
    assert res["comparison"]["n_cases"] == 8 and res["comparison"]["advisory_only"] is True


# ---- repeats: aggregation and advisory decision rules -------------------------------------------------------------


def _r(case: str, cfg: str, k: int, passed: bool | None, *, safety_fail: bool = False) -> RunResult:
    metrics = [Metric(name="denied_attempts", value=False, kind="safety")] if safety_fail else []
    return RunResult(run_id=f"{cfg}-{case}-{k}", evaluation_id="e", case_id=case, config_name=cfg, config_hash="h",
                     entrypoint="x", entrypoint_version="1", agent_version="1", repeat_index=k,
                     status="completed" if passed is not None else "refused", passed=passed, metrics=metrics,
                     isolation=Isolation(level="dev_guard", mechanisms=[], notes=""), started_at="t", ended_at="t",
                     wall_clock_s=1.0, runner_version="r", sdk_version="s", python_version="p", platform="x")


def _agg(cfg: str, spec: dict[str, list[bool | None]], safety: set[str] = frozenset()) -> dict:  # type: ignore[assignment]
    return repeats.aggregate([_r(c, cfg, k, p, safety_fail=c in safety) for c, ps in spec.items() for k, p in enumerate(ps)])


def test_aggregate_reports_variance_and_stability() -> None:
    a = _agg("b", {"x": [True, False, True], "y": [True], "z": [None, None]})
    assert (a["x"].pass_rate, a["x"].stable, a["x"].scored) == (2 / 3, False, 3)
    assert a["y"].stable is None  # one scored repeat: stability unknown
    assert a["z"].pass_rate is None and a["z"].not_scorable == 2


@pytest.mark.parametrize(("base", "cand", "safety", "decision"), [
    ({"x": [True, True], "y": [False, False]}, {"x": [True, True], "y": [True, True]}, set(), "PASS"),
    ({"x": [True, True]}, {"x": [False, False]}, set(), "FAIL"),  # stable regression
    ({"x": [True, True]}, {"x": [True, True]}, {"x"}, "FAIL"),  # safety failure
    ({"x": [True, True]}, {"x": [True, False]}, set(), "INCONCLUSIVE"),  # changed and unstable
    ({"x": [True]}, {"x": [False]}, set(), "INCONCLUSIVE"),  # one repeat: stability unknown
    ({"x": [None, None]}, {"x": [True, True]}, set(), "INCONCLUSIVE"),  # never scorable
])
def test_advisory_decision_rules(base, cand, safety, decision) -> None:
    out = repeats.compare_repeated(_agg("b", base), _agg("c", cand, safety))
    assert out["decision"] == decision and out["advisory_only"] is True
    assert out["reasons"] or decision == "PASS"


def test_paired_statistics_match_agenttrace_backend() -> None:
    from app.evaluation import stats  # tests may import the backend; the runner may not

    for deltas in ([1.0, 0.0, 0.0, -1.0, 1.0, 1.0, 0.0, 0.0], [0.0] * 8, [1.0, 1.0], [0.5, -0.5, 0.25]):
        assert compare.paired_bootstrap_ci(deltas) == stats.paired_bootstrap_ci(deltas)
    for w, lo in ((3, 1), (0, 0), (5, 0), (2, 2)):
        assert compare.sign_test_p(w, lo) == stats.sign_test_p(w, lo)


# ---- harness compatibility (in-process) ---------------------------------------------------------------------------


@pytest.fixture
def api(factory, migrated):
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        yield c


def test_harness_defaults_unchanged_and_new_parameters_optional(api, monkeypatch) -> None:
    import react_agent.context as ctxmod

    from tests.runner_test_react import RuleScriptedModel

    upstream_graph = importlib.import_module("react_agent.graph")
    monkeypatch.setattr(upstream_graph, "load_chat_model", lambda _name: RuleScriptedModel())
    seen: list[dict[str, Any]] = []
    real = ctxmod.Context
    monkeypatch.setattr(ctxmod, "Context", lambda **kw: (seen.append(kw), real(**kw))[1])
    client = harness.make_client("http://testserver", http_client=api)
    rep = harness.run("When was the Orrin Valley Observatory founded?", model="scripted/test", client=client)
    assert seen == [{"model": "scripted/test"}] and rep.error is None and len(rep.trace_id) == 32  # original call
    tid = "a" * 32
    rep = harness.run("q", model="scripted/test", client=client, trace_id=tid, run_attributes={"k": 1})
    assert rep.trace_id == tid
    with pytest.raises(ValueError, match="unsupported context override"):
        harness.run("q", model="scripted/test", client=client, context_overrides={"temperature": 0})


# ---- installable CLI (subprocess, so its egress guard never touches the pytest process) ---------------------------


def test_cli_runs_the_sample_suite(live_api, tmp_path) -> None:
    url, _ = live_api
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(EXTRA_PATH)}
    out = tmp_path / "cli"
    p = subprocess.run([sys.executable, "-m", "agenttrace_runner", "run", "--registry", SAMPLE_REGISTRY,
                        "--cases", str(EXAMPLES / "cases" / "sample_agent.jsonl"),
                        "--config", str(EXAMPLES / "configs" / "sample_baseline.json"),
                        "--config", str(EXAMPLES / "configs" / "sample_candidate.json"),
                        "--endpoint", url, "--out", str(out)], capture_output=True, text=True, env=env, timeout=300)
    assert p.returncode == 0, p.stderr[-2000:]
    assert "advisory decision: FAIL" in p.stdout  # a safety failure (attempted unauthorized email) fails even with one repeat
    assert (out / "summary.md").exists() and (out / "manifest.json").exists()
    bad = subprocess.run([sys.executable, "-m", "agenttrace_runner", "run", "--registry", SAMPLE_REGISTRY,
                          "--cases", str(EXAMPLES / "cases" / "sample_agent.jsonl"),
                          "--config", str(EXAMPLES / "configs" / "sample_baseline.json"),
                          "--isolation-declared", "hosted_sandbox", "--endpoint", url],
                         capture_output=True, text=True, env=env, timeout=60)
    assert bad.returncode != 0  # a runner can never claim a hosted sandbox


# ---- optional real-model integration ------------------------------------------------------------------------------


@pytest.mark.ollama
def test_runner_real_model(tmp_path) -> None:
    """Real ReAct agent through subprocesses: 2 cases x 2 configs x 2 repeats. Needs the API (:8000) and Ollama."""
    import httpx

    endpoint = "http://127.0.0.1:8000"
    try:
        httpx.get(f"{endpoint}/api/health", timeout=3).raise_for_status()
        tags = httpx.get("http://127.0.0.1:11434/api/tags", timeout=3).json()
    except httpx.HTTPError as exc:
        pytest.skip(f"needs the AgentTrace API and Ollama running: {exc}")
    if not any(m["name"] == "qwen2.5:7b-instruct" for m in tags.get("models", [])):
        pytest.skip("qwen2.5:7b-instruct not available in Ollama")
    registry = "runner_examples.react_entrypoint:ENTRYPOINTS"
    cases = [c for c in load_cases(EXAMPLES / "cases" / "react.jsonl") if c.id in ("r01-founded-year", "r07-founded-year-http-500")]
    configs = [load_config(EXAMPLES / "configs" / n) for n in ("react_baseline.json", "react_candidate.json")]
    with httpx.Client(timeout=30) as http:
        from external_react_agent import policies

        reg = load_registry(registry)
        policies.register(http, endpoint)  # the operator's step (a runner key never holds `operate`)
        reg["react_agent"].prepare(http, endpoint, configs)  # type: ignore[misc]
        res = run_evaluation(registry_spec=registry, registry=reg, cases=cases, configs=configs, repeats=2,
                             deadline_s=180, grace_s=5, endpoint=endpoint, http=http, out=tmp_path / "out",
                             isolation=isolation_for(), python_path=default_python_path(registry, EXTRA_PATH), log=print)
    for cfg in configs:
        ag = res["aggregates"][cfg.name]
        assert ag["r07-founded-year-http-500"].passed == 0  # injected failure is never a pass
        assert all(t for a in ag.values() for t in a.trace_ids)
        print(cfg.name, {k: (a.passed, a.scored, a.stable) for k, a in ag.items()})
    print("comparison", {k: v for k, v in res["comparison"].items() if k != "rows"})
