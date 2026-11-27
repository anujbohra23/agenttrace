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
