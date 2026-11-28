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
  experiment: { status: string; note: string }; labels: Record<string, string>; changed?: boolean;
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
