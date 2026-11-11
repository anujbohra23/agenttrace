# agenttrace-sdk — instrument another agent

A small standalone package (`sdk/agenttrace_sdk`, only dependency `httpx`; LangGraph support needs
`langchain-core`). It never imports the AgentTrace backend.

```bash
pip install -e sdk            # or: PYTHONPATH=sdk
```

## LangGraph
```python
from agenttrace_sdk import AgentTraceClient, instrument_langgraph

client = AgentTraceClient(endpoint="http://127.0.0.1:8000", project="support_agent", agent_version="0.1.0")
app = instrument_langgraph(my_compiled_graph, client=client)
result = app.invoke({"text": "Where is my order A-1001?"})   # same return value / exceptions as the graph
report = client.flush()                                       # DeliveryReport(batches_sent, batches_failed, errors…)
```
Graph nodes become `node.*` spans. Routing functions evaluated inside a node become `node.<node>.<fn>`,
tools become `tool.*`, and chat models become `llm.chat` (with token usage when the provider reports it).
Parenting follows LangChain's run tree.

## Any Python code
```python
from agenttrace_sdk import AgentTraceClient, span, trace

with trace(client, "my-agent", input={"question": q}) as root:
    with span("retrieve", "retrieval") as s:
        docs = search(q); s.set_output([d.id for d in docs])
    with span("call_api", "tool", tool_name="crm"):
        ...
```

## Guarantees
* **The agent is never broken by tracing**: delivery errors are caught, the callback handler sets
  `raise_error = False`, and original exceptions and return values pass through unchanged.
* **Delivery is reported, not assumed**: `client.flush()` returns `DeliveryReport`; failures are counted
  and logged.
* **Retries**: transient errors (connection, 5xx, 429) are retried with exponential backoff. Client errors (4xx) are not.
* **Idempotent**: span ids are generated client-side, and the server ignores re-sent completed spans.
* **Redaction before sending**: API keys, bearer tokens, passwords, emails and sensitive dict keys.
  Payloads are size-bounded.
* **Bounded batching**: at most 500 spans per request (the server limit). A trace is sent when it ends or
  when its buffer fills.

## Example
`examples/support_agent` is a deterministic ticket-triage LangGraph with a lookup tool that fails for unknown orders:
```bash
PYTHONPATH=sdk:examples .venv/bin/python -m support_agent.run
```
Its traces appear in the Run explorer under "All agents" (agent `support_agent`).

## Observing vs optimizing
The SDK makes an agent **observable**. Autopilot additionally needs a **replay contract** (declared
tunable parameters with bounds, a config snapshot per run, deterministic tools, checkpoint boundaries).
That exists only for the built-in research agent today.
