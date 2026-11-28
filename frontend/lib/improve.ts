// I1: typed client for evidence-grounded diagnoses. The server builds the evidence and validates the model's output;
// this module only reads, plus the one operator action (request a diagnosis).

import { api } from "@/lib/api";

export interface DiagnosisRun {
  type: "run"; run_id: string; case_id: string; repeat: number; trace_id: string | null; outcome: string;
  failed_evaluators?: string[]; contrast_for?: string; ref?: string;
}
export interface Fact {
  fact_id: string; evaluator: string | null; type: string; kind: string; failed_runs?: number; scored_runs?: number;
  cases?: string[]; run_refs?: string[]; verified?: number; unverified?: number; not_executed?: number; not_scorable?: number;
}
export interface Hypothesis {
  title: string; hypothesis: string; confidence: number; confidence_capped: boolean; method: "model_hypothesis";
  validated: false; fact_ids: string[]; run_refs: string[]; runs: DiagnosisRun[]; unsupported_runs: DiagnosisRun[];
  alternatives: string[]; missing_evidence: string[];
  opportunities: { dimension: string; description: string }[];
  references_normalized?: { raw: string; ref: string }[];
}
export interface Rejected { title: string; reason: string; unknown?: string[]; hypothesis: string }
export interface Diagnosis {
  id: string; agent_id: string; source: string; evaluation_id: string; scoring_id: string; config_name: string;
  case_ids: string[] | null; status: "PENDING" | "RUNNING" | "COMPLETED" | "FAILED"; provider: string; model: string;
  prompt_version: string; dataset_hash: string; suite_hash: string; evidence_hash: string | null; summary: string | null;
  counts: { facts: number; hypotheses: number; rejected: number }; input_tokens: number | null;
  output_tokens: number | null; latency_ms: number | null; cost: null; diagnoser_trace_id: string | null;
  error: string | null; requested_by: string; created_at: string | null; finished_at: string | null;
  labels: Record<string, string>; created?: boolean;
  facts?: Fact[] | null; hypotheses?: Hypothesis[] | null; rejected?: Rejected[] | null;
  evidence?: { totals: Record<string, number>; configuration: { name: string; settings: Record<string, unknown> } } | null;
}

const e = encodeURIComponent;

export const improveApi = {
  diagnose: (b: { evaluation_id: string; scoring_id: string; config_name: string; case_ids?: string[] }) =>
    api.post<Diagnosis>("/v3/agent-diagnoses", b),
  diagnoses: (evaluationId: string) =>
    api.get<{ items: Diagnosis[] }>(`/v3/agent-diagnoses?evaluation_id=${e(evaluationId)}`),
  diagnosis: (id: string) => api.get<Diagnosis>(`/v3/agent-diagnoses/${e(id)}`),
};

export function confidenceLabel(c: number): string {
  return c >= 0.7 ? "higher (model's own estimate)" : c >= 0.5 ? "moderate (model's own estimate)" : "low (model's own estimate)";
}

// ---- I2: candidate improvements ----------------------------------------------------------------------------------

export interface PatchEntry { path: string; before: unknown; after: unknown }
export interface JudgeScores {
  relevance: number; addresses_root_cause: number; surface_compatibility: number; regression_risk: number;
  scope_clarity: number; feasibility: number; uncertainty: number; rationale: string; overall: number; label: string;
}
export interface Proposal {
  id: string; generation_id: string; position: number; diagnosis_id: string; author: string; title: string;
  dimension: string | null; ops: Record<string, unknown>[]; patch: PatchEntry[]; baseline_config_hash: string;
  candidate_config: { name: string; entrypoint: string; settings: Record<string, unknown>; config_hash: string } | null;
  candidate_config_hash: string | null; content_hash: string;
  addresses: { facts: string[]; hypotheses: string[]; unknown_facts: string[] };
  rationale: string; expected_effect: string; risks: string[]; estimated_runs: number;
  screen_status: "VALID" | "INVALID" | "REDUNDANT"; screen_reasons: { code: string; detail: string }[];
  risk: "low" | "medium" | "high"; deterministic_score: number | null; judge_scores: JudgeScores | null;
  rank: number | null; selected: boolean; selection_reason: string;
  review_status: "PROPOSED" | "APPROVED_FOR_EXPERIMENT" | "REJECTED"; reviewed_by: string | null;
  review_note: string | null; reviewed_at: string | null;
  experiments?: ExperimentSummary[]; labels: Record<string, string>; changed?: boolean;
}
export interface Generation {
  id: string; diagnosis_id: string; agent_id: string; evaluation_id: string; surface_version_id: string;
  surface_hash: string; baseline: { name: string; entrypoint: string; settings: Record<string, unknown>; config_hash: string };
  author: string; requested: number; select_k: number; status: "PENDING" | "RUNNING" | "COMPLETED" | "FAILED";
  provider: string | null; model: string | null; prompt_version: string | null; feedback: unknown[];
  screening_version: string; judge: { model: string; status: string; same_model: boolean; same_family: boolean;
    proposal_model: string; error?: string; label: string } | null;
  selection: { k: number; rule: string; ranked_by: string; selected: string[]; note: string } | null;
  input_tokens: number | null; output_tokens: number | null; latency_ms: number | null;
  generator_trace_id: string | null; error: string | null; requested_by: string; created_at: string | null;
  proposals?: Proposal[]; created?: boolean;
}
export interface SurfaceDef { id: string; name: string; agent_id: string; source: string; latest_version: { version: number } | null }

export const proposalsApi = {
  surfaces: (agentId: string) => api.get<{ items: SurfaceDef[] }>(`/v3/surfaces?agent_id=${e(agentId)}`),
  generate: (b: { diagnosis_id: string; surface_id: string; candidates?: number; select_k?: number }) =>
    api.post<Generation>("/v3/proposal-generations", b),
  generations: (diagnosisId: string) =>
    api.get<{ items: Generation[] }>(`/v3/proposal-generations?diagnosis_id=${e(diagnosisId)}`),
  generation: (id: string) => api.get<Generation>(`/v3/proposal-generations/${e(id)}`),
  review: (id: string, decision: "approve" | "reject", note?: string) =>
    api.post<Proposal>(`/v3/proposals/${e(id)}/${decision}`, { note }),
};

// ---- I3: real-agent experiments ----------------------------------------------------------------------------------

export interface ExperimentSummary {
  id: string; status: ExperimentStatus; gate_verdict: "PASS" | "FAIL" | "INCONCLUSIVE" | null;
  measured_outcome: MeasuredOutcome | null; created_at: string | null;
}
export type ExperimentStatus = "CREATED" | "APPROVED" | "RUNNING" | "COMPLETED" | "FAILED" | "CANCELLED";
export type MeasuredOutcome = "IMPROVED" | "REGRESSED" | "NO_SIGNIFICANT_CHANGE" | "NOT_MEASURABLE";
export interface RunConfigJson { name: string; entrypoint: string; settings: Record<string, unknown>; config_hash: string }
export interface MeasuredSide {
  config: string; pass_rate: number | null; runs_passed: number; runs_scorable: number; runs_expected: number;
  evidence: { missing: number; unverified: number; not_executed: number; verified_not_scorable: number };
  safety_failures: { cases: number; case_ids: string[]; runs: number }; flaky_cases: string[];
  evaluators: Record<string, { kind: string; PASS: number; FAIL: number; NOT_SCORABLE: number }>;
  latency: { runs: number; median_s: number | null; p90_s: number | null; label: string };
}
export interface MeasuredChange {
  rule: string; label: string; baseline: MeasuredSide; candidate: MeasuredSide;
  comparison: { paired_cases: number; mean_delta: number | null; ci: [number, number] | null; confidence: number;
    improved: number; regressed: number; unchanged: number; sign_test_p: number | null; method: string };
  safety_change: { new_cases: string[]; fixed_cases: string[]; remaining_cases: string[] };
}
export interface Experiment {
  id: string; status: ExperimentStatus; status_reason: string | null;
  proposal: { id: string; content_hash: string; author: string; origin: "ai_generated" | "human_authored";
    approved_by: string; generation_id: string };
  diagnosis_id: string; agent_id: string; source: string;
  surface: { version_id: string; content_hash: string; spec?: { settings?: { path: string; default?: unknown }[] } };
  ops: Record<string, unknown>[];
  baseline_config: RunConfigJson; candidate_config: RunConfigJson;
  dataset: { id: string; version_id: string; version: number; content_hash: string };
  gate: { id: string; version_id: string; content_hash: string }; suite: { version_id: string; content_hash: string };
  repeats: number; max_runs: number; deadline_s: number; pinned_runner_key_id: string | null;
  authorization: { proposal: { approved_by: string; reviewed_at: string | null };
    experiment: { approved_by: string; approved_at: string; created_by: string; self_approval: boolean; basis: string;
      auth_mode: string | null; note: string | null } } | null;
  created_by: string; created_at: string | null; approved_by: string | null; approved_at: string | null;
  runner: { key_id: string | null; key_name: string | null; claimed_at: string | null; lease_expires_at: string | null;
    reported: Record<string, unknown> | null };
  evaluation: { id: string; status: string; status_reason: string | null; expected_runs: number;
    summary: { expected: number; recorded: number; missing: number; verification: Record<string, number>;
      evidence: { status: string; scorable_runs: number; unverified_runs: number; not_executed_runs: number; missing_runs: number } } } | null;
  results: {
    gate_verdict: { verdict: "PASS" | "FAIL" | "INCONCLUSIVE" | null; verdict_id: string | null; label: string };
    measured_outcome: MeasuredOutcome | null; measured_change: MeasuredChange | null;
    regressions: { code: string; message: string; cases: string[] }[] | null;
    release_eligibility: { eligible: boolean; gate_verdict: string; gate_verdict_id: string;
      blocking: { code: string; outcome: string; message: string }[]; requires: string[]; label: string } | null;
    held_out_validated: false;
  };
  measure_rule: string; concluded_by: string | null; finished_at: string | null; isolation_note: string;
  changed?: boolean; created?: boolean;
}

export const experimentsApi = {
  create: (b: { proposal_id: string; gate_id: string; repeats?: number; idempotency_key: string }) =>
    api.post<Experiment>("/v3/improvement-experiments", b),
  get: (id: string) => api.get<Experiment>(`/v3/improvement-experiments/${e(id)}`),
  approve: (id: string, note?: string) => api.post<Experiment>(`/v3/improvement-experiments/${e(id)}/approve`, { note }),
  cancel: (id: string, note?: string) => api.post<Experiment>(`/v3/improvement-experiments/${e(id)}/cancel`, { note }),
};

export function originLabel(author: string): { text: string; tone: "violet" | "info" } {
  return author.startsWith("model:") ? { text: `AI-generated (${author.slice(6)})`, tone: "violet" }
    : { text: `human-authored (${author.replace(/^user:/, "")})`, tone: "info" };
}
