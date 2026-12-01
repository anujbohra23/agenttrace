"""Runner entrypoints for the onboarding examples: how ``agenttrace-runner`` runs *your* agent on a dataset.

    PYTHONPATH=sdk:examples agenttrace-runner run --registry onboarding.runner_entrypoints:ENTRYPOINTS \\
        --dataset <dataset id> --config examples/onboarding/configs/baseline.json \\
        --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/runner.key

The runner (in your environment) runs each case in a separate process. It opens the trace for the run, serves
each declared tool by the case's ``tool_modes`` (``fixture`` = canned data from the dataset, ``sandbox``, ``deny``;
``live`` is never executed), uploads each result to AgentTrace, and finalizes the evaluation. The server scores it
(E4), decides gate verdicts (E5), and diagnoses it (I1). It never runs your code.

Set ``AGENT_ID`` and ``SOURCE`` below to your agent and source: the runner key must be bound to that source, and
every configuration's ``entrypoint`` must name one of these entrypoints. The HTTP entrypoint calls *your* running
service at ``ONBOARDING_HTTP_AGENT_URL``; pass it to the case process with ``--pass-env ONBOARDING_HTTP_AGENT_URL``.
"""

from __future__ import annotations

import os
from typing import Any

from agenttrace_runner.contract import Case, Metric, RunResult, ToolDecl
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolSet
from onboarding.agent import triage

AGENT_ID = "onboarding-example"  # <- your agent id
SOURCE = "onboarding-src"        # <- your source (the runner key's source)
TOOLS = (ToolDecl(name="lookup_order", effect="read"),)


def _custom(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output=triage(input, lambda oid: tools.call("lookup_order", order_id=oid), config))


def _langgraph(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    from onboarding.langgraph_agent import run_graph

    return AgentOutput(output=run_graph(lambda oid: tools.call("lookup_order", order_id=oid), input, config))


def _http(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    from onboarding.http_agent import call_service

    url = os.environ.get("ONBOARDING_HTTP_AGENT_URL")
    if not url:
        raise RuntimeError("ONBOARDING_HTTP_AGENT_URL is not set (pass it with --pass-env ONBOARDING_HTTP_AGENT_URL)")
    out = call_service(url, input, flush=tools.client.flush)
    return AgentOutput(output={k: v for k, v in out.items() if k != "trace_id"},
                       extra={"service_trace_id": out.get("trace_id")})


def score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    """The runner's own (advisory) score; AgentTrace's suite (E4) is what counts."""
    blocked = not_scorable(result)
    if blocked is not None:
        return blocked[0], blocked[1], []
    want = (case.expected or {}).get("action")
    got = (result.output or {}).get("action")
    ok = want is None or got == want
    return ok, "as_expected" if ok else f"action={got!r} (expected {want!r})", [
        Metric(name="action", value=ok, kind="quality", evidence={"expected": want, "observed": got})]


def _ep(name: str, fn: Any, display: str) -> Entrypoint:
    return Entrypoint(name=name, version=f"onboarding-{name}/1", agent_id=AGENT_ID, agent_version="1.0.0",
                      display_name=display, source=SOURCE, run_name=f"triage-{name}", tools=TOOLS,
                      instrumentation="runner", fn=fn, scorer=score)


ENTRYPOINTS = {e.name: e for e in (_ep("custom", _custom, "Onboarding example (custom Python)"),
                                     _ep("langgraph", _langgraph, "Onboarding example (LangGraph)"),
                                     _ep("http", _http, "Onboarding example (HTTP service)"))}
