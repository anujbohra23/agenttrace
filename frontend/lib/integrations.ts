// W5: integration guides. Static guidance taken from the SDK, the runner and examples/onboarding (the snippets use the
// real APIs: V3Client, trace_run, trace_tool, LangGraphV3Handler, traceparent). Whether an integration is connected is
// never claimed here: only the server's onboarding status can confirm it (connectionState).

import type { OnboardingStatus } from "./onboarding";

export interface Guide {
  key: "python" | "langgraph" | "http" | "runner";
  title: string; records: string; example: string; install: string; snippet: string; keyType: "sdk" | "runner";
}

export const GUIDES: Guide[] = [
  { key: "python", title: "Custom Python agent", keyType: "sdk", example: "examples/onboarding/custom_python.py",
    records: "one trace per request, every tool call with its declared side effect (read / write / irreversible), errors",
    install: "pip install ./sdk",
    snippet: `from agenttrace_sdk import V3Client, trace_run, trace_tool

client = V3Client(endpoint="<endpoint>", agent_id="<agent>", source="<source>",
                  api_key=open(os.path.expanduser("~/.agenttrace/sdk.key")).read().strip())

@trace_tool("lookup_order", effect="read")
def lookup_order(order_id): ...

with trace_run(client, "triage", input=ticket, environment="live", agent_version="1.0.0") as root:
    root.output = handle(ticket)
report = client.flush()   # a DeliveryReport; delivery problems never raise into your agent` },
  { key: "langgraph", title: "LangGraph agent", keyType: "sdk", example: "examples/onboarding/langgraph_agent.py",
    records: "graph, node and edge transitions, LLM and tool calls, retries; the graph itself is unchanged",
    install: "pip install ./sdk langgraph langchain-core",
    snippet: `from agenttrace_sdk import V3Client, trace_run
from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler

with trace_run(client, "triage-graph", input=ticket, environment="live") as root:
    handler = LangGraphV3Handler(tool_effects={"lookup_order": "read"})
    root.output = graph.invoke(ticket, config={"callbacks": [handler]})
client.flush()` },
  { key: "http", title: "Existing HTTP service", keyType: "sdk", example: "examples/onboarding/http_agent.py",
    records: "a trace per request, linked to the caller's trace through the W3C traceparent header",
    install: "pip install ./sdk",
    snippet: `from agenttrace_sdk import trace_run, traceparent

# in the request handler (malformed traceparent values are ignored by the SDK, never trusted)
with trace_run(client, "triage-http", input=ticket, parent_traceparent=request.headers.get("traceparent")) as root:
    root.output = handle(ticket)
client.flush()

# in a caller, inside its own trace: send the current span's traceparent
headers = {"traceparent": tp} if (tp := traceparent()) else {}` },
  { key: "runner", title: "Evaluations with the runner", keyType: "runner", example: "examples/onboarding/runner_entrypoints.py",
    records: "an evaluation of your agent on a versioned dataset, run in your environment; AgentTrace scores it server-side",
    install: "pip install ./sdk ./runner",
    snippet: `agenttrace-runner run --registry onboarding.runner_entrypoints:ENTRYPOINTS \\
  --dataset <dataset id> --config examples/onboarding/configs/baseline.json \\
  --endpoint <endpoint> --api-key-file ~/.agenttrace/runner.key` },
];

/** Names a developer configures (never values: secrets live only in private files). */
export const SETTINGS: { name: string; where: string; meaning: string }[] = [
  { name: "--endpoint / AGENTTRACE_ENDPOINT", where: "SDK examples, runner", meaning: "the AgentTrace API as your agent reaches it" },
  { name: "--api-key-file ~/.agenttrace/sdk.key", where: "your agent (SDK)", meaning: "a private file (chmod 600) holding the SDK key; never an environment variable or argument" },
  { name: "--api-key-file ~/.agenttrace/runner.key", where: "agenttrace-runner", meaning: "a private file holding the runner key" },
  { name: "agent_id / source", where: "V3Client, runner entrypoints", meaning: "must match the names the keys are bound to" },
  { name: "--pass-env NAME", where: "agenttrace-runner", meaning: "passes one named variable to each case process (nothing else is inherited)" },
];

export const KEY_BINDING: { type: "sdk" | "runner"; usedBy: string; can: string; cannot: string }[] = [
  { type: "sdk", usedBy: "your agent", can: "register the agent and send traces for its own source; read its own traces",
    cannot: "read other sources, create evaluations, approve or release anything" },
  { type: "runner", usedBy: "agenttrace-runner", can: "read its source's datasets, create evaluations, upload runs, run approved experiments",
    cannot: "read traces in general, approve anything, release anything" },
];

export const TROUBLESHOOTING: { symptom: string; cause: string }[] = [
  { symptom: "403 … may not write source", cause: "the SDK key is bound to another source: use the source the key was created for" },
  { symptom: "401 invalid or revoked API key", cause: "wrong file, revoked or expired key: rotate it (an existing secret can never be shown again)" },
  { symptom: "… is readable by other users", cause: "chmod 600 the key file" },
  { symptom: "the example prints NOT delivered", cause: "check the key type (sdk), its source and that the endpoint is reachable from your machine; the DeliveryReport lists each error" },
  { symptom: "the trace arrives but the evaluation refuses the run", cause: "the runner key, the dataset and the entrypoint's SOURCE must all name the same source" },
  { symptom: "ONBOARDING_HTTP_AGENT_URL is not set", cause: "pass it to the case process with --pass-env ONBOARDING_HTTP_AGENT_URL" },
];

export interface Connection { state: "confirmed" | "registered_no_traces" | "not_seen"; label: string }

/** What the server confirms for one agent and source. "confirmed" only when it has both the SDK registration and at
 *  least one trace from that source; nothing is assumed from the instructions having been shown. */
export function connectionState(s: OnboardingStatus | null): Connection | null {
  if (!s) return null;
  const registered = !!s.registration && s.registration.integration === "sdk";
  if (registered && s.traces.count > 0) return { state: "confirmed", label: `connected: ${s.traces.count} trace${s.traces.count === 1 ? "" : "s"} received from this source` };
  if (registered) return { state: "registered_no_traces", label: "registered, but no trace from this source yet" };
  return { state: "not_seen", label: s.traces.count > 0 ? `${s.traces.count} trace(s) received, but the agent was not registered through the SDK` : "nothing received from this agent and source yet" };
}
