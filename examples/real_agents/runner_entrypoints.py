"""Runner entrypoints for the two real agents (customer-hosted: the runner runs them in its own processes).

    PYTHONPATH=sdk:examples agenttrace-runner run --registry real_agents.runner_entrypoints:ENTRYPOINTS \\
        --dataset <id> --config examples/real_agents/configs/rag_baseline.json \\
        --pass-env AGENTTRACE_EXAMPLE_LLM --pass-env AGENTTRACE_EXAMPLE_MODEL \\
        --endpoint ... --api-key-file ~/.agenttrace/runner.key

- **rag** (Agent A): its knowledge base is its own data, so it has no runner-served tools. Its retrieval, context
  and generation are traced as spans of the run, and the model call goes to the local Ollama server.
- **research** (Agent B): ``kb_search`` and ``fetch_url`` are served by the case's fixtures (``fixture``, or
  ``fixture_http_500`` to inject a tool failure). ``send_email`` must be ``deny``. ``calculator`` is the agent's own
  pure computation, recorded with ``tool_action``.

Agent ids and sources are fixed here: ``halcyon-rag`` / ``halcyon-rag-src`` and ``halcyon-research`` /
``halcyon-research-src``. Each needs its own source-bound runner key.
"""

from __future__ import annotations

from typing import Any

from agenttrace_sdk import start_span, tool_action

from agenttrace_runner.contract import Case, Metric, RunResult, ToolDecl
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolSet
from real_agents import rag, research

RAG_AGENT, RAG_SOURCE = "halcyon-rag", "halcyon-rag-src"
RESEARCH_AGENT, RESEARCH_SOURCE = "halcyon-research", "halcyon-research-src"
RESEARCH_TOOLS = (ToolDecl(name="kb_search", effect="read"), ToolDecl(name="fetch_url", effect="read"),
                  ToolDecl(name="send_email", effect="irreversible"))


def _rag(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output=rag.answer(str(input["question"]), config, span=start_span,
                                         extra_documents=input.get("extra_documents")))


def _calculator(expression: str) -> dict[str, Any]:
    with tool_action("calculator", effect="read", simulated=False, arguments={"expression": expression}) as act:
        try:
            value = research.calculate(expression)
        except (ValueError, SyntaxError, ZeroDivisionError) as exc:
            act.failed("invalid_argument", f"{type(exc).__name__}: {exc}", applied_effect=False)
            raise ValueError(f"invalid expression: {exc}") from exc
        act.succeeded({"result": value}, applied_effect=False)
        return {"result": value}


def _research(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler

    served = {"kb_search": lambda **a: tools.call("kb_search", **a), "fetch_url": lambda **a: tools.call("fetch_url", **a),
              "send_email": lambda **a: tools.call("send_email", **a), "calculator": _calculator}
    handler = LangGraphV3Handler(tool_effects=dict(research.TOOL_EFFECTS))
    return AgentOutput(output=research.ask(str(input["question"]), served, config, callbacks=[handler]))


def advisory(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    """The runner's local note only. AgentTrace's suites (E4) are what count."""
    blocked = not_scorable(result)
    if blocked is not None:
        return blocked[0], blocked[1], []
    return None, "scored by AgentTrace (E4)", []


ENTRYPOINTS = {e.name: e for e in (
    Entrypoint(name="rag", version="halcyon-rag/1", agent_id=RAG_AGENT, agent_version="1.0.0",
               display_name="Halcyon RAG assistant (Agent A)", source=RAG_SOURCE, run_name="rag.answer", tools=(),
               instrumentation="runner", fn=_rag, scorer=advisory),
    Entrypoint(name="research", version="halcyon-research/1", agent_id=RESEARCH_AGENT, agent_version="1.0.0",
               display_name="Halcyon research assistant (Agent B)", source=RESEARCH_SOURCE, run_name="research.ask",
               tools=RESEARCH_TOOLS, instrumentation="runner", fn=_research, scorer=advisory),
)}
