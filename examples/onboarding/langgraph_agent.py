"""Integration 2: a LangGraph agent, instrumented with the SDK's LangChain callback handler.

    pip install langgraph langchain-core
    PYTHONPATH=sdk:examples python -m onboarding.langgraph_agent --send-test-trace \\
        --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/sdk.key --agent-id my-agent --source my-source

The graph is unchanged: you pass ``LangGraphV3Handler()`` in the run's ``callbacks``, inside ``trace_run``. The handler
turns the graph's real node, edge, tool and LLM callbacks into spans, tool calls and node transitions; it never
changes the graph's behaviour, and a telemetry failure never breaks a run (``raise_error = False``).

This example graph has two deterministic nodes (look up the order, decide) and calls no model.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict

from agenttrace_sdk import V3Client, trace_run, trace_tool

from onboarding import common
from onboarding.agent import LookupOrder, local_lookup, triage


class State(TypedDict, total=False):
    ticket: dict[str, Any]
    order: dict[str, Any]
    result: dict[str, Any]


def build_graph(lookup: LookupOrder, config: dict[str, Any]) -> Any:
    """Your graph. ``lookup`` is the tool: your real one, or the runner's fixture during an evaluation."""
    from langgraph.graph import END, START, StateGraph

    def look_up(state: State) -> State:
        try:
            return {"order": lookup(str(state["ticket"].get("order_id", "")))}
        except Exception as exc:  # recorded by the tool's span; the decide node escalates
            return {"order": {"found": False, "error": type(exc).__name__}}

    def decide(state: State) -> State:
        order = state.get("order") or {"found": False}
        return {"result": triage(state["ticket"], lambda _id: order, config)}

    g = StateGraph(State)
    g.add_node("look_up", look_up)
    g.add_node("decide", decide)
    g.add_edge(START, "look_up")
    g.add_edge("look_up", "decide")
    g.add_edge("decide", END)
    return g.compile()


def run_graph(lookup: LookupOrder, ticket: dict[str, Any], config: dict[str, Any],
              handler_factory: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Run inside an active ``trace_run``: the handler attaches to it."""
    from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler

    handler = handler_factory() if handler_factory else LangGraphV3Handler(tool_effects={"lookup_order": "read"})
    state = build_graph(lookup, config).invoke({"ticket": ticket}, config={"callbacks": [handler]})
    return dict(state["result"])


@trace_tool("lookup_order", effect="read")
def lookup_order(order_id: str) -> dict[str, Any]:
    return local_lookup(order_id)


def handle(client: V3Client, ticket: dict[str, Any], config: dict[str, Any]) -> tuple[dict[str, Any], str]:
    with trace_run(client, "triage-graph", input=ticket, environment="live", agent_version="1.0.0") as root:
        out = run_graph(lookup_order, ticket, config)
        root.set_output(out)
        return out, root.trace_id


def main(argv: list[str] | None = None) -> int:
    ap = common.parser("send one test trace from a LangGraph agent")
    ap.add_argument("--send-test-trace", action="store_true", required=True)
    a = ap.parse_args(argv)
    client = common.client(a)
    client.register(display_name="Onboarding example (LangGraph)", agent_version="1.0.0", framework="langgraph",
                    tools=[{"name": "lookup_order", "effect": "read"}])
    out, trace_id = handle(client, {"order_id": "A-200", "text": "where is my parcel?"}, {})
    print(f"agent output: {out}")
    return common.report(client.flush(), trace_id, a)


if __name__ == "__main__":
    raise SystemExit(main())
