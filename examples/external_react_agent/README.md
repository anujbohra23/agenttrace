# External LangGraph agent under AgentTrace (observation only)

This example runs an **independently developed, unmodified** LangGraph agent and observes it through
AgentTrace's public SDK. It establishes external observation and failure detection; replay and optimization
are deliberately **not** supported for this agent (it stays at capability `OBSERVE`).

## Upstream agent

| | |
|---|---|
| Repository | https://github.com/langchain-ai/react-agent (LangChain's official LangGraph ReAct agent template) |
| Pinned commit | `d3b771365dbe01e92bdd28286ee41610cd69302f` (2026-11-07, "bump langgraph from 1.2.17 to 1.2.19") |
| License | MIT, Copyright (c) 2024 LangChain: see `upstream/react-agent/LICENSE` |
| Files | `upstream/react-agent/{LICENSE, README.md, pyproject.toml, langgraph.json, src/react_agent/*.py}` |
| Integrity | `upstream/UPSTREAM_MANIFEST.json` holds SHA-256 of every vendored file; `test_upstream_source_is_byte_identical_to_pinned_commit` enforces it |

Why not `langgraph/examples`? At `langchain-ai/langgraph@b4cb0f19` (2026-11-11) that directory is "retained
purely for archival purposes and is no longer updated"; all ReAct and tool-calling notebooks there are redirect
stubs. This template is the maintained equivalent.

The agent: a `StateGraph` with `call_model` (chat model with bound tools) and a prebuilt `ToolNode`, looping
until the model stops calling tools or `is_last_step` is reached. Its only tool, `search`, uses Tavily web search.

## What was added (all outside the upstream source)

| File | Purpose |
|---|---|
| `fixture_server.py`, `fixtures/search_index.json` | loopback-only stand-in for the Tavily HTTP API with **synthetic** results; `http_500` mode injects a fault |
| `harness.py` | runs the upstream `graph` with `Context(model="ollama/qwen2.5:7b-instruct")`, points the Tavily client at the fixture (library constant, restored afterwards), bounds steps with `recursion_limit`, instruments with the SDK |
| `policies.py` | two policies for this agent in the existing rule language, registered via `POST /api/v3/policies` |
| `run.py` | CLI: preconditions, run, then reads back from the API what AgentTrace recorded |
| `sdk/agenttrace_sdk/langgraph_v3.py` | generic LangGraph → V3 events callback handler (graph/node/edge/LLM/tool spans, node transitions, tool calls, retries) |

No request leaves the machine: the model is local Ollama and search goes to `127.0.0.1`. The Tavily key is a
placeholder that only the local fixture sees.

## Run it

```bash
./scripts/run_backend.sh                       # AgentTrace API + worker on :8000
./scripts/run_external_react_agent.sh          # both runs; or: ... ok | http_500
```

Each run prints the trace id, the span tree, tool calls, links, policy findings and incidents, all read back
from the AgentTrace API.

## Verify in the UI (http://localhost:3000)

1. **Agents → "LangGraph ReAct agent (langchain-ai/react-agent, unmodified)"**: capability `observe`; declared
   tools `search`, `tavily_search` (read).
2. **Run explorer → agent `external_react_agent`** → open the run without a fault:
   * Execution timeline: `react_agent` → `graph.ReAct Agent` → `node.call_model` (`llm.chat`, `edge.route_model_output`) →
     `node.tools` → `tool.search` → `tool.tavily_search` → `node.call_model` …
   * Causal events → *Node transitions & retries*: `call_model → tools (step 2)`, `tools → call_model (step 3)`.
   * Policy checks: both PASS.
3. Open the run with the **"Synthetic · Tavily http 500"** badge (the injected fault):
   * red `tool.search` / `tool.tavily_search` spans; the span inspector shows `Error 500: Internal Server Error`
     with `error_observed_via: exception_in_result` (the Tavily integration returns the exception instead of raising);
   * Causal events: `search` errors with `attempt 2` when the model retried, and `retry of` links;
   * Policy checks: `external.react_agent.search_errors` **FAIL** with witnesses pointing at the failed `search` spans;
   * "Replay unavailable": no trusted replay adapter exists for this agent.
4. **Incidents**: `[injected fault: tavily_http_500] external.react_agent.search_errors violated`, basis
   `policy rule`; the link opens the trace at the root-cause span.

## Observed vs injected

The HTTP 500 is **injected** by the local fixture. It is labelled on the trace (`synthetic_fault`), in the
incident title, and in the incident evidence (`failure_origin: injected`). Everything else is **observed** from
real execution: the tool error text, how the agent reacted (retrying or giving up), the node transitions and the
policy verdict. Whether the real model retries varies between runs; the deterministic test
(`test_injected_http_500_is_detected_with_evidence`, scripted model) covers repeated retries.
