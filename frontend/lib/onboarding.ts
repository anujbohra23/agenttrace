// P1: onboarding. The server reports what it has received for one agent and source (GET /api/v3/onboarding/status);
// everything else on the page is guidance. No key material ever passes through this module.

import { api } from "@/lib/api";

export const ID_RE = /^[a-z0-9][a-z0-9_.:-]{0,63}$/;

export interface OnboardingStep {
  key: "register" | "trace" | "dataset" | "evaluation" | "score" | "diagnose" | "improve";
  done: boolean; title: string; detail: string; next: string | null; link: string | null;
}
export interface OnboardingStatus {
  agent_id: string; source: string; steps: OnboardingStep[]; next_step: OnboardingStep["key"] | null;
  registration: { display_name: string; integration: string; framework: string | null; owner_source: string | null;
    sdk_version: string | null; effective_level: string } | null;
  traces: { count: number; by_environment: Record<string, number>;
    last: { id: string; status: string; started_at: string; environment: string | null; telemetry_status: string | null } | null };
  datasets: { id: string; name: string; role: string; latest_version: number | null; cases: number }[];
  evaluations: { id: string; status: string; dataset_id: string; created_at: string }[];
  labels: Record<string, string>;
}

export const onboardingApi = {
  status: (agentId: string, source: string) =>
    api.get<OnboardingStatus>(`/v3/onboarding/status?agent_id=${encodeURIComponent(agentId)}&source=${encodeURIComponent(source)}`),
};

export type Integration = "python" | "langgraph" | "http";

export const INTEGRATIONS: { key: Integration; title: string; module: string; summary: string }[] = [
  { key: "python", title: "Custom Python", module: "onboarding.custom_python",
    summary: "trace_run around a request and @trace_tool(effect=...) on each tool" },
  { key: "langgraph", title: "LangGraph", module: "onboarding.langgraph_agent",
    summary: "LangGraphV3Handler() in the run's callbacks, inside trace_run" },
  { key: "http", title: "Existing HTTP service", module: "onboarding.http_agent",
    summary: "trace_run in the request handler, linked to the caller through traceparent" },
];

/** Commands for the developer's own shell. Names are validated first, so they are safe to paste. */
export function commands(agentId: string, source: string, endpoint: string, integration: Integration) {
  const common = `--endpoint ${endpoint} --api-key-file ~/.agenttrace/sdk.key --agent-id ${agentId} --source ${source}`;
  const keys = [
    "cd backend",
    `python -m app.keys create --type sdk --name ${agentId}-sdk --sources ${source} --agents ${agentId}`,
    `python -m app.keys create --type runner --name ${agentId}-runner --sources ${source} --agents ${agentId}`,
  ].join("\n");
  const store = "mkdir -p ~/.agenttrace && chmod 700 ~/.agenttrace\n# paste each secret into its own file, then:\nchmod 600 ~/.agenttrace/sdk.key ~/.agenttrace/runner.key";
  const install = integration === "langgraph" ? "pip install ./sdk langgraph langchain-core" : "pip install ./sdk";
  const send = integration === "http"
    ? `export PYTHONPATH=sdk:examples\npython -m onboarding.http_agent serve --port 8765 ${common} &\npython -m onboarding.http_agent send-test-trace --url http://127.0.0.1:8765/triage ${common}`
    : `export PYTHONPATH=sdk:examples\npython -m ${INTEGRATIONS.find((i) => i.key === integration)!.module} --send-test-trace ${common}`;
  const cfg = integration === "python" ? "baseline" : integration;
  const evaluate = [
    "pip install ./sdk ./runner",
    `# in examples/onboarding/runner_entrypoints.py: AGENT_ID = "${agentId}", SOURCE = "${source}"`,
    `agenttrace-runner run --registry onboarding.runner_entrypoints:ENTRYPOINTS --dataset <dataset id> \\`,
    `  --config examples/onboarding/configs/${cfg}.json --endpoint ${endpoint} --api-key-file ~/.agenttrace/runner.key` +
      (integration === "http" ? " \\\n  --pass-env ONBOARDING_HTTP_AGENT_URL   # export ONBOARDING_HTTP_AGENT_URL=http://127.0.0.1:8765/triage" : ""),
  ].join("\n");
  return { keys, store, install: `${install}\n${send}`, evaluate };
}
