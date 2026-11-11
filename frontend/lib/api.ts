// Typed client for the AgentTrace API (proxied at /api by next.config.ts).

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
      throw new ApiError(res.status, err?.message ?? `Request failed (${res.status})`, err?.code, err?.details);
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
};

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
}

export interface Span {
  span_id: string; parent_span_id: string | null; trace_id: string; name: string; kind: string; status: Status;
  sequence: number; started_at: string; ended_at: string | null; duration_ms: number | null; offset_ms: number;
  input_preview: string | null; output_preview: string | null; attributes: Record<string, unknown>;
  tool_name: string | null; model_name: string | null; input_tokens: number | null; output_tokens: number | null;
  error_category: string | null; error_message: string | null;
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

export interface Ready {
  ready: boolean; can_run_agents: boolean;
  checks: { database: { ok: boolean }; llm_provider: { ok: boolean; models?: string[]; error?: string; default_model?: string };
    retrieval_models: { ok: boolean; state: string }; worker: { ok: boolean } };
}
