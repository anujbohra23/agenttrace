// I5: held-out validations, reviewed release proposals, recorded releases and production signals. The server decides
// everything (rule i5-validate/1, approvals, hashes); this module only calls it. AgentTrace never deploys.

import { api } from "@/lib/api";
import type { PatchEntry, RunConfigJson } from "@/lib/improve";

const e = encodeURIComponent;

export type ValidationStatus = "PENDING" | "RUNNING" | "DECIDED" | "CANCELLED";
export type Decision = "PASS" | "FAIL" | "INCONCLUSIVE";
export interface DecisionReason { code: string; kind: "fail" | "inconclusive"; message: string }

export interface Validation {
  id: string; status: ValidationStatus; agent_id: string; source: string; rule: string;
  source_experiment: { id: string; gate_verdict: string | null; verdict_id: string | null; measured_outcome: string | null;
    dataset_version_id: string; label: string } | null;
  loop_id: string | null; proposal_id: string; baseline_config: RunConfigJson; baseline_hash: string;
  candidate_config: RunConfigJson; candidate_hash: string;
  holdout: { dataset_id: string; version_id: string; version: number; content_hash: string; cases: number;
    consumed_at: string | null; rule: string };
  gate: { id: string; version_id: string; content_hash: string }; repeats: number;
  experiment: { id: string; status: string; status_reason: string | null; approved_by: string | null; created_by: string;
    gate_verdict: string | null; verdict_id: string | null; measured_outcome: string | null; evaluation_id: string | null } | null;
  decision: Decision | null; decision_reasons: DecisionReason[] | null;
  decision_detail: { mean_delta: number | null; ci: [number, number] | null; paired_cases: number | null;
    candidate_safety_cases: number | null; evidence_gaps: number; gate_verdict: string | null; label: string } | null;
  decided_at: string | null; created_by: string; created_at: string | null; release_eligible: boolean;
  labels: Record<string, string>; created?: boolean; changed?: boolean;
}

export type ReleaseStatus = "PROPOSED" | "APPROVED" | "REJECTED" | "RELEASED" | "WITHDRAWN";
export interface ReleaseProposal {
  id: string; status: ReleaseStatus; validation_id: string; agent_id: string; source: string;
  baseline_config: RunConfigJson; baseline_hash: string; candidate_config: RunConfigJson; candidate_hash: string;
  ops: Record<string, unknown>[]; patch: PatchEntry[];
  provenance: {
    diagnosis_id: string; generation_id: string; proposal_id: string; proposal_author: string; loop_id: string | null;
    improvement_experiment: { id: string; verdict_id: string; gate_verdict: string; measured_outcome: string };
    validation: { id: string; decision: Decision; rule: string; experiment_id: string; verdict_id: string;
      holdout_dataset_hash: string };
  };
  bundle_hash: string; created_by: string; created_at: string | null; reviewed_by: string | null;
  review_note: string | null; reviewed_at: string | null; closed_by: string | null; close_note: string | null;
  closed_at: string | null; released_configuration_id: string | null; labels: Record<string, string>;
}

export interface ReleasedConfiguration {
  id: string; kind: "release" | "rollback"; agent_id: string; source: string; release_proposal_id: string | null;
  rolled_back_id: string | null; config: RunConfigJson; config_hash: string; previous_config_hash: string;
  released_by: string; note: string | null; released_at: string;
}

export interface SignalSide {
  runs: number; match_basis: { exact: number; prefix: number }; errors: number; error_rate: number | null;
  runs_with_high_severity_policy_fail: number; safety_rate: number | null;
  quality: { evaluations: number; pass_rate: number | null; label: string };
  latency_ms: { median: number | null; p90: number | null }; telemetry_incomplete: number;
}
export interface Signals {
  released_configuration_id: string; kind: string; agent_id: string; source: string; config_hash: string;
  previous_config_hash: string; released_at: string; window_end: string | null; rule: string; min_runs: number;
  released: SignalSide; previous: SignalSide;
  signals: { code: string; severity: string; message: string }[];
  recommendation: { action: "consider_rollback" | "investigate" | "insufficient_data" | "no_action"; message: string;
    to_config_hash?: string };
  labels: Record<string, string>;
}

export const releasesApi = {
  validate: (b: { source_experiment_id: string; dataset_id: string; dataset_version?: number; idempotency_key: string }) =>
    api.post<Validation>("/v3/heldout-validations", b),
  validations: (sourceExperimentId: string) =>
    api.get<{ items: Validation[] }>(`/v3/heldout-validations?source_experiment_id=${e(sourceExperimentId)}`),
  validation: (id: string) => api.get<Validation>(`/v3/heldout-validations/${e(id)}`),
  /** W0: decision records only (most recent first); never held-out cases. */
  recentValidations: () => api.get<{ items: Validation[] }>("/v3/heldout-validations"),
  cancelValidation: (id: string, note?: string) => api.post<Validation>(`/v3/heldout-validations/${e(id)}/cancel`, { note }),
  propose: (validationId: string, idempotencyKey: string) =>
    api.post<ReleaseProposal>("/v3/release-proposals", { validation_id: validationId, idempotency_key: idempotencyKey }),
  proposals: (validationId: string) =>
    api.get<{ items: ReleaseProposal[] }>(`/v3/release-proposals?validation_id=${e(validationId)}`),
  proposal: (id: string) => api.get<ReleaseProposal>(`/v3/release-proposals/${e(id)}`),
  recentProposals: () => api.get<{ items: ReleaseProposal[] }>("/v3/release-proposals"),
  review: (id: string, decision: "approve" | "reject", note?: string) =>
    api.post<ReleaseProposal>(`/v3/release-proposals/${e(id)}/${decision}`, { note }),
  released: (id: string, configHash: string, note?: string) =>
    api.post<ReleaseProposal & { released_configuration: ReleasedConfiguration }>(
      `/v3/release-proposals/${e(id)}/released`, { config_hash: configHash, note }),
  withdraw: (id: string, note?: string) => api.post<ReleaseProposal>(`/v3/release-proposals/${e(id)}/withdraw`, { note }),
  bundleUrl: (id: string) => `/api/v3/release-proposals/${e(id)}/bundle`,
  releasedList: (agentId: string, source: string) =>
    api.get<{ items: ReleasedConfiguration[] }>(`/v3/released-configurations?agent_id=${e(agentId)}&source=${e(source)}`),
  signals: (releasedId: string) => api.get<Signals>(`/v3/released-configurations/${e(releasedId)}/signals`),
  rollback: (releasedId: string, note?: string) =>
    api.post<ReleasedConfiguration>(`/v3/released-configurations/${e(releasedId)}/rollback`, { note }),
  datasetRole: (datasetId: string) => api.get<{ dataset_id: string; role: string | null }>(`/v3/datasets/${e(datasetId)}/role`),
};

export function decisionTone(d: Decision | null): "ok" | "bad" | "warn" | "neutral" {
  return d === "PASS" ? "ok" : d === "FAIL" ? "bad" : d === "INCONCLUSIVE" ? "warn" : "neutral";
}

export const RECOMMENDATION_TEXT: Record<Signals["recommendation"]["action"], string> = {
  consider_rollback: "consider rolling back (a person decides)",
  investigate: "investigate the flagged runs",
  insufficient_data: "not enough production runs yet",
  no_action: "no regression signal",
};
