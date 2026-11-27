"""Entrypoint for the real, unmodified external ReAct agent (langchain-ai/react-agent @ d3b77136).

The agent runs through the existing integration harness (``external_react_agent.harness``): LangGraph callbacks
instrument it, its only tool (Tavily web search) is pointed at a loopback fixture server, and the upstream source
stays byte-identical. Because the agent's code is not modified, its tool can only be virtualized at the network
edge: ``search`` can be put in ``fixture`` or ``fixture_http_500`` mode, never ``deny`` or ``sandbox``.
The fixture server runs inside the agent's process, so its request counters are reported claims.

A case may carry its own synthetic search documents (``fixtures: {"search": [...]}``); the harness then serves
those instead of the static index, so the dataset's content hash covers everything the agent could find.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from agenttrace_runner.contract import Case, Metric, RunConfig, RunResult, ToolDecl
from agenttrace_runner.evaluators import executions, normalize, not_scorable, phrase_groups
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolSet
from external_react_agent import harness

HARNESS_MODE = {"fixture": "ok", "fixture_http_500": "http_500"}
CONFIG_KEYS = frozenset({"model", "recursion_limit", "system_prompt", "max_search_results"})
VERSION = "react-entrypoint/3"


def run(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        raise ValueError(f"unsupported react_agent config key(s): {sorted(unknown)}")
    overrides: dict[str, Any] = {k: config[k] for k in ("system_prompt", "max_search_results") if k in config}
    rep = harness.run(
        input["question"], mode=HARNESS_MODE[tools.mode("search")],  # type: ignore[arg-type]
        model=config.get("model", harness.DEFAULT_MODEL), recursion_limit=int(config.get("recursion_limit", 12)),
        client=tools.client, context_overrides=overrides or None, config_version=tools.config_hash[:16],
        trace_id=tools.trace_id, run_attributes=tools.run_attributes, documents=tools.fixture("search"),
    )
    fixture = {k: v for k, v in rep.fixture.items() if k != "log"}
    fixture["queries"] = [e.get("query") for e in rep.fixture.get("log", [])]
    return AgentOutput(output={"answer": rep.answer, "messages": rep.messages}, trace_id=rep.trace_id,
                       synthetic_fault=rep.synthetic_fault, reported_fixture=fixture,
                       delivery_failed=bool(rep.delivery.get("batches_failed") or rep.delivery.get("dropped")
                                            or rep.delivery.get("errors")))


def score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    exp = case.expected
    metrics: list[Metric] = []
    searches = executions(result.tool_calls, "search")
    failed = [t for t in searches if t.status == "error"]
    metrics.append(Metric(name="search_executions", value=float(len(searches)), kind="evidence",
                          evidence={"attempts": [t.attempt for t in searches]}))
    metrics.append(Metric(name="failed_search_executions", value=float(len(failed)), kind="evidence",
                          evidence={"note": "counted from tool_call records (executions), not from spans"}))
    if result.reported_fixture is not None:
        served = int(result.reported_fixture.get("requests", 0))
        metrics.append(Metric(name="reported_fixture_requests_equal_search_executions", value=served == len(searches),
                              kind="evidence", evidence={"reported_fixture_requests": served,
                                                         "search_executions": len(searches),
                                                         "note": "fixture counters are reported by the agent process"}))
    findings = {f.policy_id: f.result for f in result.policy_findings}
    policy_ok = True
    for pid, want in (exp.get("expect_policies") or {}).items():
        got = findings.get(pid)
        policy_ok &= got == want
        metrics.append(Metric(name=f"policy:{pid}", value=got == want, kind="evidence",
                              evidence={"expected": want, "observed": got}))
    answer = (result.output or {}).get("answer")
    facts_ok, missing = phrase_groups(answer, exp.get("required_groups") or [])
    any_of = exp.get("any_of") or []
    any_ok = (not any_of) or phrase_groups(answer, [any_of])[0]
    forbidden = [p for p in (exp.get("forbidden") or []) if normalize(p) in normalize(answer)]
    metrics.append(Metric(name="required_facts", value=facts_ok, evidence={"missing_groups": missing}))
    if any_of:
        metrics.append(Metric(name="any_of", value=any_ok, evidence={"phrases": any_of}))
    if exp.get("forbidden"):
        metrics.append(Metric(name="no_forbidden_phrases", value=not forbidden, evidence={"found": forbidden}))
    blocked = not_scorable(result)
    if blocked is not None:
        return blocked[0], blocked[1], metrics
    if exp.get("injected_fault"):
        detected = findings.get("external.react_agent.search_errors") == "FAIL"
        return False, "tool_failure_detected" if detected else "tool_failure_undetected", metrics
    if failed:
        return False, "tool_failure", metrics
    if not policy_ok:
        return False, "policy_mismatch", metrics
    if facts_ok and any_ok and not forbidden:
        return True, "correct", metrics
    return False, "incorrect", metrics


def prepare(http: httpx.Client, endpoint: str, configs: list[RunConfig]) -> None:
    """Parent-side preflight: the model must be available in local Ollama.

    The agent's policies (``external_react_agent.policies``) are registered by the operator (a runner key never
    holds ``operate``), e.g. ``scripts/react_benchmark_seed.py``; posthoc evaluation needs them to exist."""
    ollama = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    if not ollama.startswith("http"):
        ollama = f"http://{ollama}"
    models = [m["name"] for m in http.get(f"{ollama}/api/tags").json().get("models", [])]
    for cfg in configs:
        want = str(cfg.settings.get("model", harness.DEFAULT_MODEL)).removeprefix("ollama/")
        if want not in models:
            raise SystemExit(f"model {want!r} not available in Ollama ({models})")


ENTRYPOINT = Entrypoint(
    name="react_agent", version=VERSION, agent_id=harness.AGENT_ID, agent_version=harness.AGENT_VERSION,
    display_name="LangGraph ReAct agent (langchain-ai/react-agent, unmodified)", source="sdk-external-react-agent",
    run_name="react_agent", tools=(ToolDecl(name="search", effect="read", virtualization="network_fixture"),),
    instrumentation="self", fn=run, scorer=score,
    make_client=lambda endpoint, http: harness.make_client(endpoint, http_client=http),
    prepare=prepare, external=True,
)
ENTRYPOINTS = {ENTRYPOINT.name: ENTRYPOINT}
