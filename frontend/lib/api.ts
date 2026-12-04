// Typed client for the AgentTrace API (same-origin /api, served by the proxy in app/api/[...path]/route.ts).

import { REAUTH_EVENT, UNAUTHENTICATED_EVENT } from "@/lib/auth";

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string, public details?: unknown) {
    super(message);
  }
}

const TIMEOUT_MS = 15_000;

async function request<T>(path: string, init?: RequestInit & { idempotencyKey?: string }): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (init?.idempotencyKey) headers["Idempotency-Key"] = init.idempotencyKey;
  try {
    const res = await fetch(`/api${path}`, { ...init, headers, signal: ctrl.signal, cache: "no-store" });
    const text = await res.text();
    let body: unknown = null;
    try { body = text ? JSON.parse(text) : null; } catch { body = null; }
    if (!res.ok) {
      const err = (body as { error?: { message?: string; code?: string; details?: unknown } } | null)?.error;
      const message = friendlyMessage(res.status, err?.code, err?.message);
      announce(res.status, err?.code, message);
      throw new ApiError(res.status, message, err?.code, err?.details);
    }
    return body as T;
  } catch (e) {
    if (e instanceof ApiError) throw e;
    if ((e as Error).name === "AbortError") throw new ApiError(0, "The API did not respond within 15 s.");
    throw new ApiError(0, "Cannot reach the AgentTrace API. Is the backend running on :8000?");
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body: unknown, idempotencyKey?: string) =>
    request<T>(path, { method: "POST", body: JSON.stringify(body), idempotencyKey }),
  patch: <T>(path: string, body: unknown) => request<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  put: <T>(path: string, body: unknown) => request<T>(path, { method: "PUT", body: JSON.stringify(body) }),
};

// ---- S1.3b: authentication outcomes, explained once for every page ------------------------------------------------

/** A clear message for authentication and authorization refusals; other errors keep the API's own message. */
export function friendlyMessage(status: number, code: string | undefined, message: string | undefined): string {
  const m = message ?? `Request failed (${status})`;
  if (status === 401) {
    return code === "unauthenticated" && /expired|revoked/i.test(m)
      ? "Your session has ended (expired, signed out or revoked). Sign in again to continue."
      : "You are not signed in. Sign in to continue.";
  }
  if (status === 413) return "The request is larger than this deployment accepts. Send smaller batches.";
  if (status === 429) {
    return code === "quota_exceeded" ? `Ingestion quota reached. ${m}` : "Too many requests. Wait a moment and retry.";
  }
  if (status === 403) {
    if (code === "demo_disabled") return "The built-in demo agents are disabled in this deployment.";
    if (code === "csrf_rejected") return "The request was blocked by cross-site protection. Reload the page and retry.";
    if (code === "reauth_required") return "For your security, sign in again to do this (a recent sign-in is required).";
    if (code === "forbidden" || code === "actor_not_admin") return `You don't have permission to do this. ${m}`;
  }
  return m;
}

function announce(status: number, code: string | undefined, message: string): void {
  if (typeof window === "undefined") return;
  if (status === 401) window.dispatchEvent(new CustomEvent(UNAUTHENTICATED_EVENT));
  else if (status === 403 && code === "reauth_required") {
    window.dispatchEvent(new CustomEvent(REAUTH_EVENT, { detail: { message } }));
  }
}

export function newKey(prefix: string): string {
  return `${prefix}-${crypto.randomUUID()}`;
}

// ---- types -------------------------------------------------------------------------------

export type Status = "PENDING" | "RUNNING" | "COMPLETED" | "FAILED" | "TIMED_OUT" | "OK" | "ERROR";

export interface EvalOutcome {
  passed: boolean | null; correctness: string | null; case_key: string; failure_category: string | null; run_id: string;
}

export interface TraceSummary {
  trace_id: string; execution_id: string | null; agent_id: string; agent_version: string; name: string;
  status: Status; started_at: string; ended_at: string | null; duration_ms: number | null;
  model_name: string | null; model_provider: string | null; input_preview: string | null; output_preview: string | null;
  error_category: string | null; error_message: string | null; span_count: number; llm_call_count: number;
  tool_call_count: number; error_span_count: number; input_tokens: number | null; output_tokens: number | null;
  cost_usd: number | null; synthetic_fault: string | null; experiment_id: string | null; eval_run_id: string | null;
  retrieval_strategy: string | null; evaluation: EvalOutcome | null;
  environment?: string | null; source?: string | null; workflow_id?: string | null;
  /** AD-16: open | complete | incomplete; null for traces recorded before integrity tracking. */
  telemetry_status?: string | null; telemetry_issues?: { kind?: string; count?: number }[] | null;
  config_version?: { label: string; basis: string; version_id: string | null } | null;
  /** M1 PR 4: top-level tool executions (a tool span with no tool-kind ancestor); tool_call_count counts spans. */
  tool_execution_count?: number | null; failed_tool_execution_count?: number | null; nested_tool_call_count?: number | null;
}

/** M1 PR 4: the backend's read-only answer to "can this recommendation be approved now?" (same checks as approval). */
export interface Promotability {
  promotable: boolean; code: string | null; message: string | null; release_decision_id: string | null;
  candidate_version_id: string | null; stale: boolean;
}

export interface Span {
  span_id: string; parent_span_id: string | null; trace_id: string; name: string; kind: string; status: Status;
  sequence: number; started_at: string; ended_at: string | null; duration_ms: number | null; offset_ms: number;
  input_preview: string | null; output_preview: string | null; attributes: Record<string, unknown>;
  tool_name: string | null; model_name: string | null; input_tokens: number | null; output_tokens: number | null;
  error_category: string | null; error_message: string | null;
  actor?: string | null; source?: string | null;
}

export interface Citation {
  passage_id: string; exists: boolean; retrieved_in_run: boolean; support_score: number; supported: boolean;
  claim: string; matched_terms: string[]; missing_numbers: string[]; format_issue?: boolean; raw_passage_id?: string;
}

export interface ResearchOutput {
  answer: string; abstained: boolean; uncertainty: string; uncertainty_reason: string;
  conflicting_evidence: string | null; grounding: string; citations: Citation[]; queries: string[];
  retrieved_passage_ids: string[]; passages_used: string[]; followups_used: number;
  budget: Record<string, number>; fault_activations: Record<string, unknown>[];
  ranked_passage_ids?: string[];
}

export interface Execution {
  execution_id: string; agent_id: string; status: Status; input: { question: string }; config: Record<string, unknown>;
  output: ResearchOutput | null; error_category: string | null; error_message: string | null; trace_id: string | null;
  synthetic_fault: string | null; created_at: string; started_at: string | null; finished_at: string | null;
  created?: boolean;
}

export interface TraceDetail {
  trace: TraceSummary; config: Record<string, unknown>; attributes: Record<string, unknown>; spans: Span[];
  kind_breakdown: Record<string, { count: number; total_ms: number }>;
  execution: { execution_id: string; status: Status; input: { question: string }; output: ResearchOutput | null;
    error_category: string | null; error_message: string | null } | null;
  diagnoses: { diagnosis_id: string; status: Status; created_at: string; method: string | null }[];
}

export interface Page<T> { items: T[]; total?: number; limit?: number; offset?: number }

export interface Agent {
  agent_id: string; name: string; description: string; version: string; uses_llm: boolean; graph_nodes: string[];
  default_config: Record<string, unknown>; retrieval_strategies: { value: string; label: string }[];
  faults: { value: string; description: string }[];
}

export interface Dataset {
  dataset_id: string; name: string; version: string; description: string; case_count: number; content_hash: string;
  corpus_hash: string | null; created_at: string;
}

export interface DatasetCase {
  case_id: string; case_key: string; question: string; answerable: boolean; expected_answer: string | null;
  difficulty: string; tags: string[]; relevant_passages: Record<string, number>;
}

export interface Aggregate {
  mode: string; cases: number; completed: number; evaluable: number; passed: number; task_success_rate: number | null;
  reliability: Record<string, number | null>; retrieval: Record<string, number | null>;
  latency_ms: Record<string, number | null>; retrieval_latency_ms: Record<string, number | null>;
  tokens: { input_total: number | null; output_total: number | null; known_for_all_cases: boolean };
  tools: Record<string, number | null>; failure_categories: Record<string, number>;
  correctness?: Record<string, number>; grounding?: { verdicts: Record<string, number>;
    citation_validity: number | null; supported_citation_rate: number | null };
  by_tag: Record<string, { cases: number; passed: number; success_rate: number | null; "ndcg@5": number | null }>;
  cost_usd: null; cost_note: string;
}

export interface EvalRun {
  run_id: string; dataset_id: string; name: string; mode: string; config: Record<string, unknown>; config_hash: string;
  status: Status; experiment_id: string | null; arm: string | null; progress_done: number; progress_total: number;
  error_message: string | null; created_at: string; started_at: string | null; finished_at: string | null;
  aggregate?: Aggregate | null;
}

export interface EvalResult {
  result_id: string; case_key: string; execution_id: string | null; trace_id: string | null; execution_status: Status;
  passed: boolean | null; correctness: string | null; failure_category: string | null; latency_ms: number | null;
  metrics: { retrieval?: Record<string, number | boolean | null>; tools?: Record<string, unknown>;
    grounding?: Record<string, unknown>; performance?: Record<string, number | null> };
  details: { question: string; expected_answer: string | null; tags: string[]; answer?: string; top_ranked?: string[];
    correctness?: { missing_groups: string[][] } };
}

export interface MetricDelta { baseline: number | null; candidate: number | null; delta: number | null }

export interface CaseComparison {
  case_key: string; classification: string; primary_delta: number | null; question: string; tags: string[];
  baseline: CaseSide | null; candidate: CaseSide | null;
}
export interface CaseSide {
  passed: boolean | null; correctness: string | null; execution_status: Status; failure_category: string | null;
  trace_id: string | null; latency_ms: number | null; "ndcg@5": number | null; "mrr@10": number | null;
  "recall@5": number | null; top_ranked: string[]; answer: string | null;
}

export interface Comparison {
  mode: string; primary_metric: string; threshold: number | null; complete: boolean; paired_cases: number;
  counts: Record<string, number>; metrics: Record<string, MetricDelta>; primary_delta_mean: number | null;
  primary_delta_ci95: [number, number] | null; ndcg5_delta_ci95: [number, number] | null;
  sign_test_p: number | null; verdict: string; cases: CaseComparison[];
  baseline_aggregate: Aggregate | null; candidate_aggregate: Aggregate | null;
}

export interface Experiment {
  experiment_id: string; name: string; description: string | null; dataset_id: string; mode: string;
  baseline_label: string; candidate_label: string; baseline_config: Record<string, unknown>;
  candidate_config: Record<string, unknown>; status: Status; baseline_run_id: string | null;
  candidate_run_id: string | null; error_message: string | null; created_at: string; finished_at: string | null; case_keys: string[] | null;
  summary: { verdict: string; counts: Record<string, number>; primary_metric: string; primary_delta_mean: number | null;
    primary_delta_ci95: [number, number] | null; paired_cases: number } | null;
  comparison?: Comparison | null;
  runs?: { baseline: EvalRun | null; candidate: EvalRun | null };
}

export interface Finding {
  category: string; title: string; observed: string; hypothesis: string; severity: string; confidence: number;
  method: "deterministic" | "model_inferred"; rule_id: string | null; evidence_span_ids: string[]; evidence: string[];
  alternatives: string[]; verification: string; remediation: string; validated: boolean; contradicted_by?: string | null;
}

export interface DiagnosisReport {
  failure_observed: boolean; summary: string;
  target: { trace_id: string; agent_id: string; status: Status; error_category: string | null; synthetic_fault: string | null;
    input: string | null; duration_ms: number | null };
  observed_facts: { status: Status; error_category: string | null; error_message: string | null; failed_span_count: number;
    earliest_error: { span_id: string; name: string; error_category: string; error_message: string; offset_ms: number } | null;
    error_chain: string[]; evaluation: Record<string, unknown>; tool_calls: number;
    repeated_calls: unknown[]; llm_calls: number };
  findings: Finding[]; primary_finding: Finding | null; method: string;
  llm: { enabled: boolean; used: boolean; model: string | null; summary: string | null; rejected_span_refs: string[]; reason: string };
  evidence_timeline: { span_id: string; name: string; status: Status; offset_ms: number | null; duration_ms: number | null;
    error_category?: string | null; error_message?: string | null; role: string }[];
  reference: { successful: Record<string, unknown> } | null;
  validated: boolean; validation_note: string; synthetic_fault: string | null;
}

export interface Diagnosis {
  diagnosis_id: string; target_trace_id: string; status: Status; use_llm: boolean; model_name: string | null;
  investigator_trace_id: string | null; report: DiagnosisReport | null; error_message: string | null;
  created_at: string; finished_at: string | null;
  target: { input_preview: string | null; status: Status; error_category: string | null; synthetic_fault: string | null } | null;
  summary?: string; method?: string; primary?: { category: string; title: string; confidence: number; method: string } | null;
}

export interface Overview {
  total_executions: number; completed: number; failed: number; running: number; success_rate: number | null;
  failure_rate: number | null; completed_with_issues: number; synthetic_fault_runs: number;
  latency_ms: { avg: number | null; p50: number | null; p95: number | null }; tool_calls: number; llm_calls: number;
  completed_with_complete_telemetry?: number; telemetry?: { incomplete: number; unknown: number; of: number };
  tool_executions?: { total: number; failed: number; nested_tool_spans: number };
  tokens: { input: number | null; output: number | null };
  model_usage: { model: string; traces: number; llm_calls: number }[];
  failure_distribution: { category: string; count: number }[];
  span_issue_distribution: { category: string; count: number }[];
  eval_failure_distribution: { category: string; count: number }[];
  daily: { date: string; executions: number; failed: number }[];
  recent: TraceSummary[];
  recent_experiments: { experiment_id: string; name: string; status: Status; mode: string; baseline_label: string;
    candidate_label: string; verdict: string | null; created_at: string }[];
}

// GET /api/ready. P5: the body depends on the caller. Administrators get every field; signed-in members get the
// booleans (no provider, models, revision or errors); anonymous callers get `ready` alone (hence `checks?`).
export interface Ready {
  ready: boolean; can_run_agents?: boolean; can_process_jobs?: boolean;
  model_features?: boolean; // whether AgentTrace offers model-backed features (separate from provider connectivity)
  checks?: { database: { ok: boolean }; llm_provider: { ok: boolean; models?: string[]; error?: string; default_model?: string;
    default_model_available?: boolean };
    retrieval_models: { ok: boolean; state?: string }; worker: { ok: boolean } };
}

// ---- v2: Autopilot, replay, configuration registry --------------------------------------------

export interface ConfigVersion {
  version_id: string; agent_id: string; version: number; parent_id: string | null; config: Record<string, unknown>;
  config_hash: string; prompt_hashes: Record<string, string>; agent_version: string; source: string;
  source_job_id: string | null; evaluation_refs: Record<string, unknown>; note: string | null; created_by: string;
  created_at: string; is_active: boolean; was_approved: boolean; revision?: number; activated_at?: string;
}

export interface ConfigHistory {
  active: { version_id: string; revision: number; updated_at: string } | null;
  versions: ConfigVersion[];
  events: { id: number; event: string; from_version_id: string | null; to_version_id: string | null; actor: string;
    reason: string | null; job_id: string | null; created_at: string }[];
}

export interface Gate { gate: string; status: "pass" | "fail" | "not_applicable"; detail: string }

export interface Paired {
  metric: string; n: number; improved: string[]; regressed: string[]; unchanged: string[]; inconclusive: string[];
  mean_delta: number | null; ci95: [number, number] | null; sign_test_p: number | null;
}
export interface SideMetrics {
  cases: number; completed: number; success_rate: number | null; citation_validity: number | null;
  latency_p50_ms: number | null; latency_p95_ms: number | null; tokens_mean: number | null; ndcg5: number | null;
}

export interface AutopilotJob {
  job_id: string; agent_id: string; status: string; stage: string | null; goal: string; source_trace_id: string;
  source_execution_id: string | null; target_case_key: string | null; decision: string | null;
  allowed_dimensions: string[]; budget: Record<string, number | number[]>; budget_used: Record<string, unknown>;
  policy: Record<string, unknown>; use_llm: boolean; baseline_version_id: string | null; optimizer_trace_id: string | null;
  family: string | null; review: Record<string, unknown> | null; error_message: string | null; created_at: string;
  started_at: string | null; finished_at: string | null; question: string | null;
  baseline_config?: Record<string, unknown>; partition_id?: string | null;
  diagnosis?: { family?: string; family_reason?: string; findings?: Finding[];
    evaluation?: { case_key: string; passed: boolean | null; correctness: string | null; failure_category: string | null;
      retrieval?: Record<string, number | null>; correctness_detail?: { missing_groups?: string[][] } };
    reconstruction_replay_id?: string; reconstruction?: Record<string, unknown> } | null;
  pareto?: Pareto | null;
  promotability?: Promotability | null;
}

export interface Pareto {
  objectives: { metric: string; direction: string }[]; nondominated: string[];
  missing_metrics: Record<string, string[]>; points: Record<string, SideMetrics>;
  labels: Record<string, { name: string; role: string }>; latency_basis: string;
}

export interface AutopilotEvent { id: number; stage: string; kind: string; message: string; data: Record<string, unknown>; created_at: string }

export interface Hypothesis {
  hypothesis_id: string; dimension: string; observed_failure: string; evidence: { type: string; ref: string; note: string }[];
  change: Record<string, unknown> | null; proposed_change: string; predicted_improvement: string; tradeoff: string;
  verification: string; confidence: number; method: string; status: string; rejection_reason: string | null;
}

export interface CandidateCase {
  case_key: string; partition: string; rung: number; mode: string; trace_id: string | null; status: string;
  passed: boolean | null; correctness: string | null; failure_category: string | null; latency_ms: number | null;
  replay_id: string | null;
}

export interface Candidate {
  candidate_id: string; name: string; role: string; status: string; diff: Record<string, { from: unknown; to: unknown }>;
  config: Record<string, unknown>; config_hash: string; hypothesis_id: string | null;
  target_outcome: { replay_id: string; passed: boolean | null; correctness: string | null; trace_id: string;
    answer: string | null; mode: string; missing_facts: string[][] | null; status: string } | null;
  scores: Record<string, { cases: number; paired?: Paired; metrics: SideMetrics } | Record<string, unknown>>;
  elimination: { stage: string; reason: string } | null; validation_errors: string[]; cases: CandidateCase[];
  holdout_evaluations: number;
}

export interface Recommendation {
  decision: string; family: string | null; what_was_wrong: string | null; primary_finding: Finding | null;
  policy: { decision: string; reason: string; gates: Gate[] };
  evidence?: { optimization: { paired: Paired; baseline: SideMetrics; candidate: SideMetrics };
    holdout: { paired: Paired | null; baseline: SideMetrics; candidate: SideMetrics; cases: number };
    latency_change_pct: number | null; target_fixed: boolean | null; metric: string };
  tried: { candidate_id: string; name: string; status: string; diff: Record<string, { from: unknown; to: unknown }>;
    target: Candidate["target_outcome"]; elimination: { stage: string; reason: string } | null }[];
  finalist: { candidate_id: string; name: string; diff: Record<string, { from: unknown; to: unknown }>; config: Record<string, unknown> } | null;
  improved_cases: string[]; regressed_cases: string[]; caveats: string[];
  stop: { reason: string; decision: string; code: string } | null; ranking_rule: string; requires_human_approval: boolean;
}

export interface ExecSummary {
  execution_id: string; trace_id: string | null; status: string; error_category: string | null; answer: string | null;
  abstained: boolean | null; grounding: string | null; citations: { passage_id: string; raw_passage_id?: string; exists: boolean;
    retrieved_in_run: boolean; supported: boolean; format_issue?: boolean; claim: string }[];
  retrieved_passage_ids: string[]; passages_used: string[] | null; queries: string[] | null; passed: boolean | null;
  correctness: string | null; failure_category: string | null; missing_facts: string[][] | null;
  retrieval_metrics: Record<string, number | null> | null; tool_calls: number; llm_calls: number;
  input_tokens: number | null; output_tokens: number | null; latency_ms: number | null; node_path: string[];
}

export interface ReplayRecord {
  replay_id: string; mode: string; status: string; source_trace_id: string; source_execution_id: string | null;
  source_config_hash: string; candidate_config_hash: string | null; config_diff: Record<string, { from: unknown; to: unknown }>;
  new_execution_id: string | null; new_trace_id: string | null; autopilot_job_id: string | null;
  error_category: string | null; error_message: string | null; created_at: string; finished_at: string | null;
  verdict: string | null; provenance?: Record<string, unknown>; reconstruction?: Record<string, unknown> | null;
  comparison?: { case: { case_key: string; expected_answer: string | null } | null; original: ExecSummary; replay: ExecSummary;
    verdict: string; config_diff: Record<string, { from: unknown; to: unknown }>; answer_changed: boolean; note: string } | null;
}

// ---- v3 ------------------------------------------------------------------------------------------
export interface ConfigVersionLabel { label: string; basis: string; version_id: string | null }

export interface AgentReg {
  agent_id: string; display_name: string; agent_version: string; framework: string | null; integration: string;
  sdk_version: string | null; declared_capabilities: string[]; effective_level: "OBSERVE" | "REPLAY" | "OPTIMIZE";
  capability_notes: string[]; supported_event_types: string[]; tools: { name: string; version?: string | null; effect: string }[];
  knobs: string[]; replay_adapter: string | null; optimizer_adapter: string | null;
  adapters: { adapter_id: string; kind: string; description: string; environment: string; side_effects: string; knobs: string[] }[];
  last_seen_at: string | null; created_at: string;
  stats?: { runs: number; completed: number; failed: number; last_run_at: string | null };
}

export interface Ratio { count: number; of: number }
export interface AgentOverview {
  registration: AgentReg;
  runs: { total: number; finished_sample: number; success: Ratio; failed: Ratio; with_span_errors: Ratio;
    completed?: Ratio; completed_with_complete_telemetry?: Ratio;
    telemetry?: { complete: number; incomplete: number; unknown: number; of: number } };
  latency_ms: { p50: number | null; p95: number | null; n: number };
  tool_calls: { total: number; errors: number; writes: number; executions?: number; failed_executions?: number;
    nested_tool_spans?: number };
  evaluations: { recorded: number; passed: number; failed: number; scorable?: { passed: number; failed: number };
    not_scorable?: { count: number; reported_passed: number; reason: string }; telemetry_unknown?: number };
  recent: (TraceSummary & { config_version?: ConfigVersionLabel })[];
  config_versions: { version: number; version_id: string; source: string; created_at: string }[];
  note: string;
}

export interface TraceEvents {
  tool_calls: { id: string; span_id: string | null; agent_id: string | null; tool_name: string; effect: string;
    arguments: Record<string, unknown>; result: unknown; status: string; attempt: number; idempotency_key: string | null;
    simulated: boolean | null; attempted: boolean; applied_effect: boolean | null;
    /** As claimed by the reporter. Never authoritative (AD-16). */
    enforcement: string | null;
    /** Server-derived: true only when a server-side gateway decision matches this action. */
    enforcement_verified?: boolean | null; enforcement_basis?: string | null; gateway_ref?: string | null;
    error_category: string | null; started_at: string | null }[];
  handoffs: { id: string; from_agent: string; to_agent: string; from_span_id: string | null; to_span_id: string | null;
    payload_schema: string | null; fields: { name: string; value: unknown; unit: string | null; source_ref: string | null }[];
    transformations: string[]; delivery: string; sent_at: string | null }[];
  state_transitions: { id: string; span_id: string | null; agent_id: string | null; entity: string;
    changes: { field: string; before: unknown; after: unknown }[]; observation: string; at: string | null }[];
  links: { id: string; from_span_id: string; to_span_id: string; to_trace_id: string | null; link_type: string;
    attributes?: Record<string, unknown> }[];
  metrics: { id: string; span_id: string | null; name: string; kind: string; value: number | null; unit: string | null;
    passed: boolean | null; details: Record<string, unknown> }[];
  incoming_links: { id: string; from_trace_id: string; from_span_id: string; link_type: string }[];
}

export type PolicyResult = "PASS" | "FAIL" | "UNKNOWN" | "NOT_APPLICABLE";
export interface PolicyVersionT {
  policy_id: string; version: number; title: string; severity: string; stage: string; definition: Record<string, unknown>;
  content_hash: string; created_by: string; created_at: string; retired_at: string | null;
  posthoc_counts?: Record<PolicyResult, number>;
}
export interface Finding {
  id: string; trace_id: string; policy_id: string; policy_version: number; stage: "posthoc" | "preflight";
  tool_call_ref: string | null; result: PolicyResult; severity: string; enforced: boolean; decision: "ALLOW" | "DENY" | null;
  message: string; witness: Record<string, unknown>[]; evaluated_at: string;
}
export interface TraceFindings {
  items: Finding[];
  simulator: null | { env_id: string; ledger: { order_id: string; amount: number; idempotency_key: string }[];
    attempts: { operation: string; order_id: string | null; amount: number | null; outcome: string }[];
    outcome: { decision: string; expected_decision: string; refunded_delta: number; expected_refunded: number; correct: boolean } | null };
}
export interface RefundCase { case_key: string; tags: string[]; message: string; partition: string | null }
export interface RefundRunResult {
  trace_id: string; case_key: string; decision: string; refunded_delta: number; outcome_correct: boolean;
  policy_failures: string[]; policy_unknown: string[]; blocked: boolean; error: string | null;
}

export interface FieldCheckT { field: string; status: "ok" | "corrupt" | "unverifiable"; reason: string; observed: unknown; expected: unknown; evidence: Record<string, unknown> }
export interface RootCause { agent: string; span_id: string | null; handoff_id: string; field: string; reason: string; status: string;
  observed?: unknown; expected?: unknown; evidence?: Record<string, unknown>; downstream_corruption?: RootCause }
export interface Localization {
  status: "clean" | "corruption_found" | "unverifiable" | "no_handoffs"; basis: string; root: RootCause | null;
  chain: { handoff_id: string; from_agent: string; to_agent: string; span_id: string | null; payload_schema: string | null;
    status: "ok" | "corrupt" | "unverifiable" | "propagated" | "unchecked"; checks: FieldCheckT[] }[];
  unchecked_schemas?: string[];
}
export interface IncidentT {
  id: string; trace_id: string; workflow_id: string | null; agent_id: string | null; kind: string; severity: string;
  status: "open" | "acknowledged" | "resolved"; title: string; summary: string; root_cause: Record<string, unknown>;
  basis: string; created_at: string; updated_at: string;
}

export interface ReplaySpecT { available: boolean; agent_id: string; reason?: string; stages?: string[]; knob_stage?: Record<string, string>;
  knobs?: Record<string, unknown[]>; partitions?: { optimization: string[]; holdout: string[] } | null }
export interface ReplayResultT { replay_trace_id: string; source_trace_id: string; environment: string;
  plan: { start_stage: string; reused: string[]; invalidated: string[]; changed_knobs: Record<string, unknown>; reasons: string[] };
  original_outcome: Record<string, unknown> | null; replay_outcome: Record<string, unknown> | null; notes: string[] }
export interface V3Gate { name: string; group?: "quality" | "safety" | "evidence"; status: "pass" | "fail" | "warn" | "insufficient_evidence";
  detail: string; evidence?: { offenders?: { case_key: string; partition: string; value: unknown; trace_id: string | null }[]; missing?: string[]; kind?: string } }
export interface ReleaseDecisionT {
  id: string; job_id: string | null; agent_id: string; candidate_version_id: string | null; baseline_version_id: string | null;
  policy_id: string; policy_version: number; policy_hash: string;
  quality: "IMPROVED" | "NON_INFERIOR" | "REGRESSED" | "INCONCLUSIVE" | "NO_IMPROVEMENT";
  safety: "COMPLIANT" | "VIOLATION" | "INSUFFICIENT_EVIDENCE" | "NOT_DEFINED"; deployment: "ELIGIBLE" | "BLOCKED";
  label: string; gates: V3Gate[]; reasons: string[]; created_at: string; disclaimer: string | null;
}
export interface OptJob {
  job_id: string; agent_id: string; status: string; decision: string | null; stage: string | null; source_trace_id: string; knobs: string[];
  owner: string | null; progress: { case_runs?: number; max_case_runs?: number; candidates?: number; max_candidates?: number; reused_results?: number; done?: boolean };
  cancel_requested_at: string | null; started_at: string | null;
  baseline_config: Record<string, unknown>; baseline_version_id: string | null; error_message: string | null;
  recommendation: null | { decision: string | null; diff?: Record<string, { from: unknown; to: unknown }>; version_id?: string | null; gates?: V3Gate[];
    release?: ReleaseDecisionT; reasons: string[]; budget_note?: string | null;
    holdout?: { improved: string[]; regressed: string[]; unchanged: string[]; inconclusive: string[]; n: number } | null;
    optimization?: { baseline: number; finalist: number; n: number }; candidates_evaluated?: number };
  review: { action: string; actor: string; reason: string | null; at: string } | null; created_at: string; finished_at: string | null;
  budget_used?: Record<string, number>;
  promotability?: Promotability | null;
}
export interface OptEvents { job_id: string; status: string; stage: string | null; decision: string | null; progress: OptJob["progress"];
  events: { id: number; stage: string; kind: string; message: string; at: string }[] }
export interface OptJobDetail extends OptJob {
  candidates: { id: string; name: string; role: string; status: string; diff: Record<string, unknown>; scores: Record<string, { passed: number; n: number }> }[];
  case_results: { candidate_id: string; case_key: string; partition: string; rung: number; passed: boolean | null; trace_id: string | null; metrics: Record<string, unknown> }[];
  events: { stage: string; kind: string; message: string; at: string }[];
}
