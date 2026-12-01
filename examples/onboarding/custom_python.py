"""Integration 1: a custom Python agent, instrumented with the AgentTrace SDK (no framework).

    PYTHONPATH=sdk:examples python -m onboarding.custom_python --send-test-trace \\
        --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/sdk.key --agent-id my-agent --source my-source

Three things are added to your code, and nothing else changes:
1. a ``V3Client`` with a source-bound SDK key; ``register`` declares the agent and its tools (OBSERVE only);
2. ``trace_run`` around one request: one trace per run, with its input and output;
3. ``@trace_tool(name, effect=...)`` on each tool, declaring its side effect (read / write / irreversible).

Your agent keeps running in your process; the SDK only sends telemetry. If AgentTrace is unreachable, the SDK
buffers and reports the failure in its ``DeliveryReport``: it never raises into your agent.
"""

from __future__ import annotations

from typing import Any

from agenttrace_sdk import V3Client, trace_run, trace_tool

from onboarding import common
from onboarding.agent import local_lookup, triage

TOOLS = [{"name": "lookup_order", "effect": "read"}]


@trace_tool("lookup_order", effect="read")
def lookup_order(order_id: str) -> dict[str, Any]:
    return local_lookup(order_id)  # your real tool goes here


def handle(client: V3Client, ticket: dict[str, Any], config: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """One request of your agent, traced."""
    with trace_run(client, "triage", input=ticket, environment="live", agent_version="1.0.0") as root:
        out = triage(ticket, lookup_order, config)
        root.set_output(out)
        return out, root.trace_id


def main(argv: list[str] | None = None) -> int:
    ap = common.parser("send one test trace from a custom Python agent")
    ap.add_argument("--send-test-trace", action="store_true", required=True)
    a = ap.parse_args(argv)
    client = common.client(a)
    client.register(display_name="Onboarding example (custom Python)", agent_version="1.0.0", framework="python",
                    tools=TOOLS)
    out, trace_id = handle(client, {"order_id": "A-100", "text": "I want a refund please"}, {})
    print(f"agent output: {out}")
    return common.report(client.flush(), trace_id, a)


if __name__ == "__main__":
    raise SystemExit(main())
