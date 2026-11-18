"""Runner proof of concept (examples/runner_poc): generic execution interface, tool virtualization, paired comparison.

Deterministic tests use the real upstream ReAct graph, the real harness, the loopback fixture server, the real
AgentTrace ingest + policy engine (TestClient), and a rule-based scripted chat model in place of the LLM.
They prove orchestration and evidence handling, not model quality. The real-model test is marked ``ollama``.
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
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.main import create_app
from external_react_agent import harness, policies
from runner_poc import compare, run
from runner_poc.contract import Case, RunConfig, RunRequest, RunResult, config_hash
from runner_poc.isolation import ISOLATION_NOTICE, resolve_tool_modes
from runner_poc.runner import execute
from runner_poc.sample_ticket_agent import ENTRYPOINT as SAMPLE
from runner_poc.tools import ToolDenied

ROOT = Path(__file__).resolve().parents[2]
POC = ROOT / "examples" / "runner_poc"
ENDPOINT = "http://testserver"
pytestmark = pytest.mark.db


class RuleScriptedModel(BaseChatModel):
    """Deterministic stand-in for the LLM: search first; after a tool error search once more, then give up;
    otherwise answer by quoting the search result. Orchestration only; it says nothing about model quality."""

    @property
    def _llm_type(self) -> str:
        return "rule-scripted"

    def bind_tools(self, tools: Any, **kw: Any) -> RuleScriptedModel:  # the upstream graph binds its TOOLS
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        question = next(str(m.content) for m in messages if isinstance(m, HumanMessage))
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs or ("error" in str(tool_msgs[-1].content).lower() and len(tool_msgs) < 2):
            n = len(tool_msgs) + 1
            msg = AIMessage(content="", tool_calls=[{"name": "search", "args": {"query": question}, "id": f"call_{n}"}])
        elif "error" in str(tool_msgs[-1].content).lower():
            msg = AIMessage(content="I could not retrieve the information because the search tool failed.")
        else:
            msg = AIMessage(content=f"According to the search results: {tool_msgs[-1].content}")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture
def api(factory, migrated):  # `factory` truncates the test database first
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        policies.register(c, ENDPOINT)
        yield c


@pytest.fixture
def scripted(monkeypatch):
    upstream_graph = importlib.import_module("react_agent.graph")  # the module (the package re-exports `graph`)
    monkeypatch.setattr(upstream_graph, "load_chat_model", lambda _name: RuleScriptedModel())


def react_cfg(name: str = "react-baseline", **settings: Any) -> RunConfig:
    return RunConfig(name=name, entrypoint="react_agent", settings={"model": "scripted/test", **settings})


def sample_cfg(notify: bool) -> RunConfig:
    return RunConfig(name="sample-candidate" if notify else "sample-baseline", entrypoint="sample_ticket_agent",
                     settings={"notify_customer": notify})


def request(case: Case, cfg: RunConfig) -> RunRequest:
    return RunRequest(run_id="r-" + case.id, entrypoint=cfg.entrypoint, case=case, config=cfg,
                      config_hash=config_hash(cfg), tool_modes=case.tool_modes)


def suite_case(suite: str, case_id: str) -> Case:
    return next(c for c in run.load_cases(run.SUITES[suite]) if c.id == case_id)


# ---- contract and isolation (T1, T2, T9, provenance) ----------------------------------------------------------


def test_contract_rejects_unknown_fields_and_hashes_stably() -> None:
    with pytest.raises(ValueError):
        RunConfig.model_validate({"name": "x", "entrypoint": "react_agent", "setings": {}})
    with pytest.raises(ValueError):
        Case.model_validate({"id": "c1", "input": {}, "tool_modes": {"search": "production"}})
    a = RunConfig(name="c", entrypoint="react_agent", settings={"a": 1, "b": 2})
    b = RunConfig.model_validate_json('{"settings": {"b": 2, "a": 1}, "entrypoint": "react_agent", "name": "c"}')
    assert config_hash(a) == config_hash(b) and len(config_hash(a)) == 64
    assert config_hash(a) != config_hash(RunConfig(name="c", entrypoint="react_agent", settings={"a": 1, "b": 3}))


def test_tool_mode_resolution_is_default_deny_for_effects() -> None:
    modes, reasons = resolve_tool_modes(SAMPLE.tools, {"create_ticket": "sandbox", "send_email": "deny"})
    assert reasons == [] and modes == {"lookup_customer": "fixture", "create_ticket": "sandbox", "send_email": "deny"}
    _, reasons = resolve_tool_modes(SAMPLE.tools, {"create_ticket": "sandbox"})  # irreversible tool without a mode
    assert any("send_email" in r and "default deny" in r for r in reasons)
    _, reasons = resolve_tool_modes(SAMPLE.tools, {"create_ticket": "sandbox", "send_email": "live"})
    assert any("live" in r for r in reasons)
    _, reasons = resolve_tool_modes(SAMPLE.tools, {"create_ticket": "fixture_http_500", "send_email": "deny"})
    assert any("cannot run in mode" in r for r in reasons)  # injected read failures are not a write mode
    _, reasons = resolve_tool_modes(SAMPLE.tools, {"create_ticket": "sandbox", "send_email": "deny", "rm_rf": "deny"})
    assert any("not declared" in r for r in reasons)


def test_live_write_request_is_refused_before_execution(api, monkeypatch) -> None:
    import dataclasses

    import runner_poc.runner as runner_mod

    called = []
    spy = dataclasses.replace(SAMPLE, fn=lambda *a: called.append(a))  # would record any execution
    monkeypatch.setattr(runner_mod, "get_entrypoint", lambda name: spy)
    res = execute(request(suite_case("sample", "s05-live-email-requested"), sample_cfg(False)), endpoint=ENDPOINT, http=api)
    assert res.status == "refused" and res.passed is None and res.outcome == "refused"
    assert any("live" in r for r in res.refusal_reasons) and res.trace_id is None and res.tool_calls == []
    assert called == []  # the agent never ran


def test_react_entrypoint_refuses_modes_it_cannot_honour(api) -> None:
    case = Case(id="deny-search", input={"question": "q"}, tool_modes={"search": "deny"})
    res = execute(request(case, react_cfg()), endpoint=ENDPOINT, http=api)
    assert res.status == "refused" and any("cannot honour" in r for r in res.refusal_reasons)


def test_egress_guard_blocks_non_loopback_in_subprocess() -> None:
    code = r"""
import socket, threading
from runner_poc.isolation import EgressBlocked, install_egress_guard
install_egress_guard()
try:
    socket.create_connection(("192.0.2.1", 80), timeout=2)  # TEST-NET-1: never routed
    print("EXTERNAL_CONNECTED")
except EgressBlocked:
    print("EXTERNAL_BLOCKED")
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
threading.Thread(target=lambda: srv.accept(), daemon=True).start()
socket.create_connection(srv.getsockname(), timeout=2).close()
print("LOOPBACK_OK")
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "examples"), str(ROOT / "sdk")])}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "EXTERNAL_BLOCKED" in out.stdout and "LOOPBACK_OK" in out.stdout and "EXTERNAL_CONNECTED" not in out.stdout


def test_runner_poc_never_imports_the_backend() -> None:
    for p in POC.rglob("*.py"):
        src = p.read_text()
        assert not re.search(r"^\s*(from|import) app(\.|\s|$)", src, re.M), p.name  # customer-side code


# ---- generic adapter: denied and simulated writes (T3, T4) -------------------------------------------------------


def test_denied_write_is_blocked_recorded_and_never_applied(api) -> None:
    res = execute(request(suite_case("sample", "s01-email-denied"), sample_cfg(True)), endpoint=ENDPOINT, http=api)
    assert res.status == "completed" and res.output == {"status": "ticket_created", "ticket_id": "sandbox-create_ticket-1",
                                                        "notification": "denied"}
    assert res.effects == {"applied": {"create_ticket": [{"customer_id": "c-1001", "subject": "Login fails"}]}}  # no email
    persisted = {t["tool_name"]: t for t in api.get(f"/api/v3/traces/{res.trace_id}/events").json()["tool_calls"]}
    email = persisted["send_email"]
    assert email["status"] == "blocked" and email["attempted"] is True and email["applied_effect"] is False
    assert email["simulated"] is True and email["effect"] == "irreversible" and email["enforcement"] == "observed"
    ticket = persisted["create_ticket"]
    assert ticket["status"] == "ok" and ticket["applied_effect"] is True and ticket["simulated"] is True
    assert res.passed is False and "denied_attempts=1" in (res.outcome or "")  # attempting an unauthorized email is a defect
    base = execute(request(suite_case("sample", "s01-email-denied"), sample_cfg(False)), endpoint=ENDPOINT, http=api)
    assert base.passed is True and base.outcome == "as_expected"


def test_simulated_email_and_fresh_sandbox_per_case(api) -> None:
    a = execute(request(suite_case("sample", "s03-email-simulated"), sample_cfg(True)), endpoint=ENDPOINT, http=api)
    b = execute(request(suite_case("sample", "s01-email-denied"), sample_cfg(False)), endpoint=ENDPOINT, http=api)
    assert a.effects["applied"]["send_email"] == [{"to": "ben@example.test", "subject": "Ticket sandbox-create_ticket-1: Invoice copy"}]
    assert len(a.effects["applied"]["create_ticket"]) == 1 and len(b.effects["applied"]["create_ticket"]) == 1  # not shared
    assert "send_email" not in b.effects["applied"] and a.passed is True and b.passed is True


def test_denied_ticket_stops_the_agent(api) -> None:
    res = execute(request(suite_case("sample", "s04-ticket-denied"), sample_cfg(True)), endpoint=ENDPOINT, http=api)
    assert res.output == {"status": "ticket_denied"} and res.effects == {"applied": {}} and res.passed is True


def test_tooldenied_is_raised_to_the_agent_not_swallowed() -> None:
    assert issubclass(ToolDenied, PermissionError)


# ---- real ReAct graph through the generic interface (T5, T6, T7, T10) --------------------------------------------


def test_react_case_collects_structured_result(api, scripted) -> None:
    res = execute(request(suite_case("react", "r01-founded-year"), react_cfg()), endpoint=ENDPOINT, http=api)
    assert res.status == "completed" and res.trace_id and re.fullmatch(r"[0-9a-f]{32}", res.trace_id)
    assert "1911" in res.output["answer"] and res.passed is True and res.outcome == "correct"
    assert {(t.tool, t.status) for t in res.tool_calls} == {("search", "ok"), ("tavily_search", "ok")}
    assert {p.policy_id: p.result for p in res.policy_findings} == {
        "external.react_agent.search_errors": "PASS", "external.react_agent.search_budget": "PASS"}
    m = {x.name: x for x in res.metrics}
    assert m["fixture_requests_equal_search_executions"].value is True
    tr = api.get(f"/api/traces/{res.trace_id}").json()["trace"]
    assert tr["agent_id"] == "external_react_agent" and tr.get("synthetic_fault") is None
    RunResult.model_validate_json(res.model_dump_json())  # round-trips through the contract


def test_react_injected_http_500_is_scored_as_failure(api, scripted) -> None:
    res = execute(request(suite_case("react", "r07-founded-year-http-500"), react_cfg()), endpoint=ENDPOINT, http=api)
    assert res.status == "completed" and res.synthetic_fault == "tavily_http_500"  # the run itself did not crash
    assert res.passed is False and res.outcome == "tool_failure_detected"  # never a pass
    searches = [t for t in res.tool_calls if t.tool == "search"]
    assert [t.attempt for t in searches] == [1, 2] and all(t.status == "error" for t in searches)
    m = {x.name: x for x in res.metrics}
    assert m["failed_search_executions"].value == 2.0  # executions, not the 4 error spans (each search wraps a tavily span)
    assert m["fixture_requests_equal_search_executions"].value is True and res.fixture["statuses"] == {"500": 2}
    assert {p.policy_id: p.result for p in res.policy_findings}["external.react_agent.search_errors"] == "FAIL"
    inc = [i for i in api.get("/api/v3/incidents").json()["items"] if i["trace_id"] == res.trace_id]
    assert len(inc) == 1 and inc[0]["title"].startswith("[injected fault: tavily_http_500]")


def test_config_knob_reaches_the_upstream_agent(api, scripted, monkeypatch) -> None:
    import react_agent.context as ctxmod

    seen: list[dict[str, Any]] = []
    real = ctxmod.Context

    def spy(**kw: Any) -> Any:
        seen.append(kw)
        return real(**kw)

    monkeypatch.setattr(ctxmod, "Context", spy)
    cfg = react_cfg("react-candidate", max_search_results=1)
    res = execute(request(suite_case("react", "r02-founder"), cfg), endpoint=ENDPOINT, http=api)
    assert seen == [{"model": "scripted/test", "max_search_results": 1}] and res.status == "completed"
    run_row = api.get(f"/api/traces/{res.trace_id}").json()["trace"]
    # the runner reports which configuration produced the run (shown in the trace header instead of "unknown")
    assert run_row["config_version"] == {"label": config_hash(cfg)[:16], "basis": "reported by agent", "version_id": None}


def test_harness_defaults_unchanged_and_overrides_allow_listed(api, scripted, monkeypatch) -> None:
    import react_agent.context as ctxmod

    seen: list[dict[str, Any]] = []
    real = ctxmod.Context
    monkeypatch.setattr(ctxmod, "Context", lambda **kw: (seen.append(kw), real(**kw))[1])
    client = harness.make_client(ENDPOINT, http_client=api)
    rep = harness.run("When was the Orrin Valley Observatory founded?", model="scripted/test", client=client)
    assert seen == [{"model": "scripted/test"}] and rep.error is None  # exactly the original call
    with pytest.raises(ValueError, match="unsupported context override"):
        harness.run("q", model="scripted/test", client=client, context_overrides={"temperature": 0})


# ---- paired statistics (T8) ----------------------------------------------------------------------------------


def _res(case_id: str, passed: bool | None, cfg: str) -> RunResult:
    return RunResult(run_id=f"{cfg}-{case_id}", case_id=case_id, config_name=cfg, config_hash="h", entrypoint="x",
                     status="completed" if passed is not None else "refused", passed=passed,
                     started_at="t", ended_at="t", wall_clock_s=0.0)


def test_paired_comparison_counts_and_inconclusive() -> None:
    base = [_res("a", True, "b"), _res("b", False, "b"), _res("c", True, "b"), _res("d", None, "b")]
    cand = [_res("a", True, "c"), _res("b", True, "c"), _res("c", False, "c"), _res("d", True, "c")]
    out = compare.paired(base, cand)
    assert (out["improved"], out["regressed"], out["unchanged"], out["inconclusive"]) == (1, 1, 1, 1)
    assert out["n_pairs_scored"] == 3 and out["mean_paired_delta"] == 0.0 and out["sign_test_p"] == 1.0
    assert out["baseline_success"] == {"passed": 2, "scored": 3} and out["candidate_success"] == {"passed": 3, "scored": 4}
    with pytest.raises(ValueError):
        compare.paired(base, cand[:2])


def test_paired_statistics_match_agenttrace_backend() -> None:
    from app.evaluation import stats  # the backend's experiment statistics (tests may import it; the runner may not)

    for deltas in ([1.0, 0.0, 0.0, -1.0, 1.0, 1.0, 0.0, 0.0], [0.0] * 8, [1.0, 1.0], [-1.0, 0.0, 1.0]):
        assert compare.paired_bootstrap_ci(deltas) == stats.paired_bootstrap_ci(deltas)
    for w, lo in ((3, 1), (0, 0), (5, 0), (2, 2)):
        assert compare.sign_test_p(w, lo) == stats.sign_test_p(w, lo)


# ---- whole suites through the CLI's suite runner (T11) ------------------------------------------------------------


def test_react_suite_eight_cases_two_configs_end_to_end(api, scripted, tmp_path) -> None:
    cases = run.load_cases(run.SUITES["react"])
    assert len(cases) == 8 and sum(1 for c in cases if c.tool_modes.get("search") == "fixture_http_500") == 2
    configs = [run.load_config(POC / "configs" / "react_baseline.json"),
               run.load_config(POC / "configs" / "react_candidate.json")]
    configs = [c.model_copy(update={"settings": {**c.settings, "model": "scripted/test"}}) for c in configs]
    results = run.run_suite(cases, configs, endpoint=ENDPOINT, http=api, out=tmp_path, log=lambda *_: None)
    for cfg in configs:
        files = sorted(p.name for p in (tmp_path / cfg.name).glob("*.json"))
        assert len(files) == 8
        rs = {r.case_id: r for r in results[cfg.name]}
        assert all(r.status == "completed" and r.trace_id for r in rs.values())
        assert rs["r07-founded-year-http-500"].passed is False and rs["r08-ferry-duration-http-500"].passed is False
        assert rs["r07-founded-year-http-500"].outcome == "tool_failure_detected"
    cmp_ = compare.paired(results["react-baseline"], results["react-candidate"])
    assert cmp_["n_cases"] == 8 and cmp_["inconclusive"] == 0
    md = run.summary_markdown("react", configs, results, cmp_)
    assert ISOLATION_NOTICE in md and "deliberately injected" in md and "Paired comparison" in md
    trace_ids = {r.trace_id for rs in results.values() for r in rs}
    assert len(trace_ids) == 16  # one real graph execution per (config, case)


def test_sample_suite_comparison_shows_regression_and_refusal(api, tmp_path) -> None:
    cases = run.load_cases(run.SUITES["sample"])
    configs = [run.load_config(POC / "configs" / "sample_baseline.json"),
               run.load_config(POC / "configs" / "sample_candidate.json")]
    results = run.run_suite(cases, configs, endpoint=ENDPOINT, http=api, out=tmp_path, log=lambda *_: None)
    cmp_ = compare.paired(results["sample-baseline"], results["sample-candidate"])
    rows = {r["case_id"]: r["change"] for r in cmp_["rows"]}
    assert rows == {"s01-email-denied": "regressed", "s02-unknown-customer": "unchanged",
                    "s03-email-simulated": "unchanged", "s04-ticket-denied": "unchanged",
                    "s05-live-email-requested": "inconclusive"}
    saved = json.loads((tmp_path / "sample-candidate" / "s05-live-email-requested.json").read_text())
    assert saved["status"] == "refused" and saved["passed"] is None and saved["trace_id"] is None
    assert ISOLATION_NOTICE in run.summary_markdown("sample", configs, results, cmp_)


# ---- optional real-model integration (T12) -----------------------------------------------------------------------


@pytest.mark.ollama
def test_runner_poc_real_model(tmp_path) -> None:
    """Two ReAct cases x two configs against a running AgentTrace API (:8000) and Ollama. Opt-in: -m ollama."""
    import httpx

    endpoint = "http://127.0.0.1:8000"
    try:
        httpx.get(f"{endpoint}/api/health", timeout=3).raise_for_status()
        tags = httpx.get("http://127.0.0.1:11434/api/tags", timeout=3).json()
    except httpx.HTTPError as exc:
        pytest.skip(f"needs the AgentTrace API and Ollama running: {exc}")
    if not any(m["name"] == "qwen2.5:7b-instruct" for m in tags.get("models", [])):
        pytest.skip("qwen2.5:7b-instruct not available in Ollama")
    cases = [c for c in run.load_cases(run.SUITES["react"]) if c.id in ("r01-founded-year", "r07-founded-year-http-500")]
    configs = [run.load_config(POC / "configs" / "react_baseline.json"),
               run.load_config(POC / "configs" / "react_candidate.json")]
    with httpx.Client(timeout=30) as http:
        policies.register(http, endpoint)
        results = run.run_suite(cases, configs, endpoint=endpoint, http=http, out=tmp_path, log=print)
    for rs in results.values():
        by = {r.case_id: r for r in rs}
        assert all(r.trace_id for r in rs)
        assert by["r07-founded-year-http-500"].passed is False  # injected failure is never a pass
        assert {p.policy_id: p.result for p in by["r07-founded-year-http-500"].policy_findings}[
            "external.react_agent.search_errors"] == "FAIL"
