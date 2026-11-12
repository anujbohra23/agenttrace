# Integration guide (SDK v3)

The SDK (`sdk/agenttrace_sdk`, version 0.3.0, event schema 3.0) has no dependency on AgentTrace's backend
code. Use it with `PYTHONPATH=sdk` or install it with `pip install -e sdk`. A complete runnable example is `examples/inventory_agent`.

```python
from agenttrace_sdk import V3Client, trace_run, start_span, trace_tool, record_handoff, record_state_transition

client = V3Client(endpoint="http://127.0.0.1:8000", agent_id="inventory_agent", api_key=None)
client.register(display_name="Inventory agent", capabilities=("OBSERVE", "REPLAY"),
                tools=[{"name": "get_stock", "effect": "read"},
                       {"name": "place_purchase_order", "effect": "write"}])

@trace_tool("place_purchase_order", effect="write", idempotency_key=lambda sku, qty: f"po:{sku}:{qty}")
def place_purchase_order(sku: str, qty: int) -> dict: ...

with trace_run(client, "restock", input={"sku": "A-1"}, workflow_id="restock") as run:
    with start_span("plan", "node", actor="planner"):
        place_purchase_order("A-1", 40)
        record_handoff(to_agent="inventory_approver",
                       fields=[{"name": "total", "value": 5200, "unit": "USD"}])
report = client.flush()   # DeliveryReport: accepted / rejected / dropped, never silent
```

## What you get, by capability

| Level | Granted when | You get |
|---|---|---|
| OBSERVE | always | traces, tool calls (effect, attempted vs applied), handoffs, state changes, links, metrics; posthoc policy checks; incidents |
| REPLAY | a trusted replay adapter for this agent is installed in AgentTrace | sandbox replays with checkpoints |
| OPTIMIZE | REPLAY + a trusted optimizer adapter with typed knobs | the generic optimizer, approval-gated promotion |

Declaring REPLAY or OPTIMIZE in `register()` does not grant them. The agent page shows declared-but-not-granted
capabilities struck through, with the reason (e.g. "no trusted replay adapter is installed").

## Delivery guarantees

* Events are buffered (bounded; `dropped_events` is counted) and sent in batches of at most 1000.
* 5xx/429/network errors are retried with backoff; 4xx are not retried and are reported.
* Each event carries a stable `event_id`: re-sending is idempotent; reusing an id with different content is
  reported as a collision and the original is kept.
* Events may arrive out of order: a span or tool call for an unknown trace creates a placeholder trace that
  the run event later fills in. Events that arrive after a trace finished are stored and flagged `late`.
* `traceparent()` returns a W3C header; a run started with `parent_traceparent=` is linked to the parent span.
* A subset of OpenTelemetry GenAI attributes is mapped (`gen_ai.usage.input_tokens`, `output_tokens`,
  `gen_ai.request.model`); other attributes are kept verbatim.

## Security

* Server-side redaction runs on every payload (secrets, emails, card-like numbers), regardless of SDK settings.
* Payload text is data: nothing ingested is executed, imported, templated or used to select code.
* `AGENTTRACE_AUTH_MODE=local` (default) accepts loopback clients only. `token` mode requires
  `Authorization: Bearer atk_…`; keys are stored as sha256 hashes with scopes `read`, `ingest`, `operate`, `approve`.

## Legacy (V2) agents

V2 `/api/ingest` payloads are still accepted. Agents seen only through V2 are back-filled as SDK registrations
labelled "legacy (v2 or unregistered)" at OBSERVE.

## LangGraph agents (V3 events, no code changes to the agent)

```python
from agenttrace_sdk import V3Client, trace_run
from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler   # needs langchain-core

with trace_run(client, "my_graph", input=inputs, environment="sandbox", synthetic_fault=None):
    handler = LangGraphV3Handler(tool_effects={"search": "read"})   # undeclared tools default to "unknown"
    result = await graph.ainvoke(inputs, config={"callbacks": [handler], "recursion_limit": 12})
```

Every event comes from a LangChain/LangGraph callback: graph, node, routing-function, chat-model and tool runs
become nested spans (LangGraph-internal runs tagged `langsmith:hidden` are folded into their parent); node
transitions become `follows_from` links with LangGraph's `langgraph_step`; tool executions become `tool_call`
events; a call of a tool after a failed call of the same tool becomes `attempt` n and a `retry_of` link. Tool
errors are recorded with how they surfaced (`raised`, `tool_message_status`, `exception_in_result`,
`nested_tool_error`). `synthetic_fault` labels a deliberately injected test failure. Worked example:
`examples/external_react_agent` (unmodified `langchain-ai/react-agent`).

When an SDK run's terminal `run` event is ingested, AgentTrace evaluates every active posthoc policy on it and
opens incidents for high/critical FAILs (see POLICIES.md). The ingest response reports the results under
`policy_evaluation`.
