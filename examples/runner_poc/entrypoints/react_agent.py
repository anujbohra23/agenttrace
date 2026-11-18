"""Entrypoint for the real, unmodified external ReAct agent (langchain-ai/react-agent @ d3b77136).

The agent runs through the existing integration harness (``external_react_agent.harness``): LangGraph
callbacks instrument it, its only tool (Tavily web search) is pointed at a loopback fixture server, and the
upstream source stays byte-identical. The runner can therefore put ``search`` in exactly two modes:
``fixture`` (synthetic results) or ``fixture_http_500`` (an injected HTTP 500, labelled ``synthetic_fault``).
It cannot ``deny`` it in-process, because that would require changing the agent's code.
"""

from __future__ import annotations

from typing import Any

from external_react_agent import harness
from runner_poc.contract import ToolDecl
from runner_poc.interface import AgentOutput, Entrypoint
from runner_poc.tools import ToolSet

HARNESS_MODE = {"fixture": "ok", "fixture_http_500": "http_500"}
CONFIG_KEYS = frozenset({"model", "recursion_limit", "system_prompt", "max_search_results"})


def run(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        raise ValueError(f"unsupported react_agent config key(s): {sorted(unknown)}")
    overrides: dict[str, Any] = {k: config[k] for k in ("system_prompt", "max_search_results") if k in config}
    rep = harness.run(
        input["question"], mode=HARNESS_MODE[tools.mode("search")],  # type: ignore[arg-type]
        model=config.get("model", harness.DEFAULT_MODEL), recursion_limit=int(config.get("recursion_limit", 12)),
        client=tools.client, context_overrides=overrides or None, config_version=tools.config_hash[:16],
    )
    fixture = {k: v for k, v in rep.fixture.items() if k != "log"}
    fixture["queries"] = [e.get("query") for e in rep.fixture.get("log", [])]
    return AgentOutput(output={"answer": rep.answer, "messages": rep.messages}, trace_id=rep.trace_id,
                       synthetic_fault=rep.synthetic_fault,
                       extra={"fixture": fixture, "delivery": rep.delivery, "handler_stats": rep.handler_stats})


ENTRYPOINT = Entrypoint(
    name="react_agent", agent_id=harness.AGENT_ID,
    display_name="LangGraph ReAct agent (langchain-ai/react-agent, unmodified)",
    tools=(ToolDecl(name="search", effect="read"),),
    instrumentation="self", fn=run,
    supported_modes={"search": frozenset({"fixture", "fixture_http_500"})},
    external=True,
)
