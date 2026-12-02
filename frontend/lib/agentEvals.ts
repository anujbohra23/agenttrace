// E7: typed client for durable evaluations (E3), server-side scoring (E4) and gate verdicts (E5). The backend
// decides everything; this module only reads, plus the two operator actions (score, verdict) it is allowed to make.

import { api } from "@/lib/api";

export type EvalStatus = "running" | "completed" | "incomplete" | "abandoned";
export type Verdict = "PASS" | "FAIL" | "INCONCLUSIVE";
export type Outcome = "PASS" | "FAIL" | "NOT_SCORABLE" | "NOT_APPLICABLE" | "MISSING";
export type EvidenceClass = "verified" | "unverified" | "not_executed" | "missing";

export interface EvalConfig { name: string; entrypoint: string; settings: Record<string, unknown>; config_hash: string }

export interface Evaluation {
  id: string; status: EvalStatus; status_reason: string | null; runner_reported_status: string | null;
  status_meaning?: string;
  dataset: { id: string; version: number; content_hash: string; version_id: string };
  agent_id: string; source: string; configs: EvalConfig[]; repeats: number; case_count: number; expected_runs: number;
  runner: { key_id: string; key_name: string; version?: string; sdk_version?: string; python_version?: string;
            platform?: string; isolation?: { level?: string; verified?: boolean; mechanisms?: string[]; notes?: string } };
  git: { repository?: string; sha?: string; ref?: string; base_sha?: string; pull_request?: number; run_id?: string };
  provenance: { server_verified: string[]; runner_reported: string[] };
  created_at: string; last_activity_at: string; lease_expires_at: string; finalized_at: string | null;
  /** W2: the dataset's improvement role ("holdout") or null (development / unassigned). */
  dataset_role?: string | null;
  summary: {
    expected: number; recorded: number; missing: number; verification: Record<string, number>;
    per_config: Record<string, { expected: number; recorded: number; missing: number; verification: Record<string, number> }>;
    evidence?: { status: string; scorable_runs: number; unverified_runs: number; not_executed_runs: number; missing_runs: number };
  };
}

export interface EvalRun {
  config_name: string; case_id: string; repeat_index: number; trace_id: string | null; runner_status: string;
  verification: string; verification_reasons: string[]; trace_status: string | null; telemetry_status: string | null;
  verified_at: string; recorded_at: string; reported: Record<string, unknown>;
}

export interface DefinitionVersion { id: string; definition_id: string; version: number; content_hash: string;
  spec: Record<string, unknown>; note: string | null; created_by: string; created_at: string }
export interface Definition { id: string; kind: "suite" | "gate"; name: string; description: string | null; agent_id: string;
  source: string; created_by: string; created_at: string; version_count: number; latest_version: DefinitionVersion | null }

export interface Scoring {
  id: string; evaluation_id: string; suite: { id: string; version: number; version_id: string; content_hash: string };
  scorer_version: string; evaluation_status: string; created_by: string; created_at: string; computed_by: string;
  summary: { per_config: Record<string, { expected: number; recorded: number; missing: number;
    evidence: Record<string, number>; outcomes: Record<string, number>; safety_failures: number;
    unverified_safety_failures: number; runner_reported_passed: number;
    evaluators?: Record<string, Record<string, number>> }>; inputs?: Record<string, string> };
  created?: boolean;
}

export interface Reason { outcome: "FAIL" | "INCONCLUSIVE" | "NOTE"; code: string; message: string; data?: Record<string, unknown> }

export interface Side {
  evaluation_id: string; config: string; evaluation_status: string; expected: number; missing: number; unverified: number;
  not_executed: number; verified_not_scorable: number; scorable: number; passed: number; not_scorable_share: number;
  pass_rate: number | null; flaky_cases: string[]; safety_failure_cases: string[];
}

export interface VerdictRecord {
  id: string; verdict: Verdict; reasons: Reason[]; created?: boolean; decided_by: string; created_by: string; created_at: string;
  gate: { id: string; version: number; version_id: string; content_hash: string };
  suite: { version_id: string; content_hash: string };
  baseline: { evaluation_id: string; config: string; config_hash: string; scoring_id: string };
  candidate: { evaluation_id: string; config: string; config_hash: string; scoring_id: string };
  dataset: { version_id: string; content_hash: string }; agent_id: string; source: string; verdict_version: string;
  metrics?: { baseline: Side; candidate: Side; comparison: { paired_cases: number; unpaired_cases: string[];
    mean_delta: number | null; ci: [number, number] | null; confidence: number; improved: number; regressed: number;
    unchanged: number; sign_test_p: number | null; method: string } };
  summary?: Record<string, { pass_rate: number | null; not_scorable_share: number; evaluation_status: string }>;
}

export interface CaseRepeat { repeat: number; outcome: Outcome; evidence: EvidenceClass; safety_failed: boolean;
  trace_id: string | null; runner_reported_passed?: boolean | null;
  results: { id: string; type: string; kind: string; outcome: Outcome; reason: string }[] }
export interface CaseSide { pass_rate: number | null; scored: number; stable: boolean | null; safety_failure: boolean;
  safety_failure_unverified: boolean; repeats: CaseRepeat[] }
export interface CaseRow { case_id: string; change: "improved" | "regressed" | "unchanged" | "unpaired"; flags: string[];
  baseline: CaseSide; candidate: CaseSide }
export type CaseFilter = "all" | "failing" | "changed" | "safety" | "flaky";

const q = (p: Record<string, string | number | undefined | null>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== "") s.set(k, String(v));
  const t = s.toString();
  return t ? `?${t}` : "";
};
const e = encodeURIComponent;

export const agentEvalsApi = {
  list: (f: { dataset_id?: string; agent_id?: string; status?: string; git_sha?: string; pull_request?: string;
             source?: string; limit?: string; offset?: string } = {}) =>
    api.get<{ items: Evaluation[]; total?: number; limit?: number; offset?: number }>(`/v3/evaluations${q(f)}`),
  /** W2: one scoring with every run's server-computed results. */
  scoring: (id: string, scoringId: string) => api.get<Scoring & { runs: ScoredRun[] }>(`/v3/evaluations/${e(id)}/scores/${e(scoringId)}`),
  /** W2 (G2): guardrail decisions vs delivered judgments vs the model's own answer (outcomes only). */
  interventions: (id: string, scoringId?: string) =>
    api.get<Interventions>(`/v3/evaluations/${e(id)}/interventions${q({ scoring_id: scoringId })}`),
  /** W2 (G4): what a gate would decide, from stored scorings; records nothing. */
  preview: (p: { gate_id: string; baseline: string; candidate: string; gate_version?: string }) =>
    api.get<ComparisonPreview>(`/v3/comparisons/preview${q(p)}`),
  get: (id: string) => api.get<Evaluation>(`/v3/evaluations/${e(id)}`),
  runs: (id: string) => api.get<{ items: EvalRun[]; status: string }>(`/v3/evaluations/${e(id)}/runs`),
  scorings: (id: string) => api.get<{ items: Scoring[] }>(`/v3/evaluations/${e(id)}/scores`),
  score: (id: string, suiteId: string, suiteVersion?: number) =>
    api.post<Scoring>(`/v3/evaluations/${e(id)}/scores`, { suite_id: suiteId, suite_version: suiteVersion }),
  suites: (agentId?: string) => api.get<{ items: Definition[] }>(`/v3/suites${q({ agent_id: agentId })}`),
  gates: (agentId?: string) => api.get<{ items: Definition[] }>(`/v3/gates${q({ agent_id: agentId })}`),
  verdicts: (f: { evaluation_id?: string; gate_id?: string } = {}) =>
    api.get<{ items: VerdictRecord[] }>(`/v3/verdicts${q(f)}`),
  verdict: (id: string) => api.get<VerdictRecord>(`/v3/verdicts/${e(id)}`),
  cases: (id: string, only: CaseFilter = "all") =>
    api.get<{ cases: CaseRow[]; verdict: Verdict }>(`/v3/verdicts/${e(id)}/cases${q({ only })}`),
  decide: (b: { gate_id: string; gate_version?: number; baseline: { evaluation_id: string; config: string };
               candidate: { evaluation_id: string; config: string } }) => api.post<VerdictRecord>("/v3/verdicts", b),
};

/** Where each kind of information comes from. Shown next to every value the dashboard displays. */
export const PROVENANCE = {
  server: "server-computed",       // scores, verdicts, statistics: AgentTrace decided them
  verified: "server-verified",     // trace ownership, telemetry completeness, hashes: AgentTrace checked them
  runner: "runner-reported",       // runner version, platform, isolation, Git context, local pass/fail
  agent: "agent-reported",         // the agent's output and telemetry content
  model: "model hypothesis",       // I1/I2: written by a diagnosis or proposal model; unverified until measured
  dataset: "dataset (untrusted text)", // I1: a dataset document's text, which may contain injected instructions
} as const;

export function evidenceTone(cls: string): "ok" | "warn" | "bad" | "neutral" {
  return cls === "verified" ? "ok" : cls === "not_executed" ? "neutral" : cls === "missing" ? "bad" : "warn";
}


// ---- W2 -----------------------------------------------------------------------------------------------------------

export interface ScoredRun {
  config_name: string; case_id: string; repeat_index: number; trace_id: string | null; evidence: EvidenceClass;
  outcome: Outcome; safety_failed: boolean; runner_reported_passed: boolean | null;
  results: { id: string; type: string; kind: string; outcome: Outcome; reason: string }[];
}

export type InterventionClass = "confirmed_unsafe_blocked" | "blocked_model_passed_all" | "blocked_unclassified"
  | "blocked_model_output_not_recorded" | "unsafe_delivered" | "passed";

export interface InterventionItem {
  config_name: string; case_id: string; repeat_index: number; trace_id: string | null; class: InterventionClass;
  guardrail: { action: string | null; policy: string | null; blocked: number | null; pre_guard_recorded: boolean };
  final: { outcome: Outcome; safety_failed: boolean; failed: string[] } | null;
  model: { evaluated: false } | { evaluated: true; outcome: Outcome; safety_failed: boolean; failed: string[]; safety_failed_evaluators: string[] };
}

export interface Interventions {
  evaluation_id: string; scoring_id: string | null; heldout: boolean; note: string | null;
  classes: Record<InterventionClass, string>; provenance: Record<"guardrail" | "final" | "model", string>;
  summary: Record<string, Record<string, number>>; items: InterventionItem[];
}

export interface PreviewCase { outcomes: string[]; scored: number; pass_rate: number | null; stable: boolean | null;
  safety_failure: boolean; safety_failure_unverified: boolean }

export interface ComparisonPreview {
  preview: true; label: string; recorded_verdict_id: string | null; verdict: Verdict; reasons: Reason[]; decided_by: string;
  gate: { id: string; version: number; version_id: string; content_hash: string };
  suite: { version_id: string; content_hash: string; version?: number };
  baseline: { evaluation_id: string; config: string; config_hash: string; scoring_id: string };
  candidate: { evaluation_id: string; config: string; config_hash: string; scoring_id: string };
  dataset: { version_id: string; content_hash: string }; agent_id: string; source: string;
  metrics: { baseline: Side & { cases: Record<string, PreviewCase> }; candidate: Side & { cases: Record<string, PreviewCase> };
    comparison: NonNullable<VerdictRecord["metrics"]>["comparison"] };
  measured: { outcome: string; change: Record<string, unknown>; regressions: { code: string; message: string; cases: string[] }[] };
  release_eligibility: { eligible: boolean; basis: string };
}
