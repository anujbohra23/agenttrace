// W3: the improvement review workspace. Typed client for the cross-generation lists and pure helpers that order and
// label recorded records: a provenance chain (stages that were not recorded say so) and the three outcomes that must
// never be confused (measured change, gate verdict, release eligibility). Nothing here computes a result.

import { api } from "./api";
import type { Diagnosis, Experiment } from "./improve";
import type { ReleaseProposal, Validation } from "./releases";

const e = encodeURIComponent;
const q = (p: Record<string, string | number | undefined | null>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== "") s.set(k, String(v));
  const t = s.toString();
  return t ? `?${t}` : "";
};

export type ReviewStatus = "PROPOSED" | "APPROVED_FOR_EXPERIMENT" | "REJECTED";
export type ScreenStatus = "VALID" | "INVALID" | "REDUNDANT";

export interface ProposalListItem {
  id: string; title: string; agent_id: string; source: string; author_kind: "model" | "human"; author: string;
  review_status: ReviewStatus; screen_status: ScreenStatus; risk: string; dimension: string | null; rank: number | null;
  selected: boolean; content_hash: string; reviewed_by: string | null; reviewed_at: string | null; created_at: string | null;
  generation: { id: string; diagnosis_id: string; evaluation_id: string; status: string; requested_by: string; created_at: string | null };
  experiment_count: number;
}

export interface Paged<T> { items: T[]; total: number; limit: number; offset: number }

export type ReviewAuthStatus = "not_reviewed" | "unknown" | "self_review" | "independent" | "unverified";
export interface ReviewAuthorization { status: ReviewAuthStatus; requested_by: string | null; reviewed_by: string | null; basis: string | null }

export const reviewApi = {
  proposals: (f: { agent_id?: string; source?: string; review_status?: string; screen_status?: string; author_kind?: string;
    limit?: number; offset?: number } = {}) => api.get<Paged<ProposalListItem>>(`/v3/proposals${q(f)}`),
  diagnoses: (f: { agent_id?: string; source?: string; evaluation_id?: string; limit?: number; offset?: number } = {}) =>
    api.get<Paged<Diagnosis & { generation_count: number }>>(`/v3/agent-diagnoses${q(f)}`),
  experiments: (f: { status?: string; limit?: number } = {}) => api.get<{ items: Experiment[] }>(`/v3/improvement-experiments${q(f)}`),
  validations: (experimentId: string) => api.get<{ items: Validation[] }>(`/v3/heldout-validations?source_experiment_id=${e(experimentId)}`),
  releaseProposals: (validationId: string) => api.get<{ items: ReleaseProposal[] }>(`/v3/release-proposals?validation_id=${e(validationId)}`),
};

// ---- tabs and filters (kept in the URL) -----------------------------------------------------------------------------

export const TABS = ["queue", "diagnoses", "experiments", "loops"] as const;
export type Tab = (typeof TABS)[number];

export function tabOf(value: string | null): Tab {
  return (TABS as readonly string[]).includes(value ?? "") ? (value as Tab) : "queue";
}

export interface QueueFilters { agent_id: string; source: string; review_status: string; screen_status: string; author_kind: string; page: number }

const REVIEW = new Set(["PROPOSED", "APPROVED_FOR_EXPERIMENT", "REJECTED"]);
const SCREEN = new Set(["VALID", "INVALID", "REDUNDANT"]);

/** Filters from the URL; unknown values fall back to "any" so the API is never sent an unsupported value. */
export function queueFilters(sp: URLSearchParams): QueueFilters {
  const page = Number(sp.get("page"));
  return {
    agent_id: (sp.get("agent") ?? "").slice(0, 64), source: (sp.get("source") ?? "").slice(0, 64),
    review_status: REVIEW.has(sp.get("review") ?? "") ? sp.get("review")! : "",
    screen_status: SCREEN.has(sp.get("screen") ?? "") ? sp.get("screen")! : "",
    author_kind: ["model", "human"].includes(sp.get("author") ?? "") ? sp.get("author")! : "",
    page: Number.isInteger(page) && page > 0 ? page : 0,
  };
}

// ---- review authorization -------------------------------------------------------------------------------------------

export function reviewLabel(a: ReviewAuthorization | undefined | null): { text: string; tone: "warn" | "ok" | "neutral"; kind: string } | null {
  if (!a || a.status === "not_reviewed") return null;
  switch (a.status) {
    case "self_review": return { text: "Self-review · development exception", tone: "warn", kind: "self" };
    case "independent": return { text: "Independent review", tone: "ok", kind: "independent" };
    case "unverified": return { text: "Reviewer independence not verified", tone: "neutral", kind: "unverified" };
    default: return { text: "Reviewer provenance unknown", tone: "neutral", kind: "unknown" };
  }
}

// ---- outcomes -------------------------------------------------------------------------------------------------------

export interface Outcomes {
  measured: string | null;
  gate: "PASS" | "FAIL" | "INCONCLUSIVE" | null;
  gateVerdictId: string | null;
  eligible: boolean | null;
  blocking: { code: string; message: string }[];
  /** A measured improvement that the gate does not pass: shown as a failed (or undecided) gate, never as success. */
  improvementBlocked: boolean;
}

export function outcomesOf(x: Pick<Experiment, "results">): Outcomes {
  const r = x.results;
  const measured = r?.measured_outcome ?? null;
  const gate = r?.gate_verdict.verdict ?? null;
  const el = r?.release_eligibility ?? null;
  return { measured, gate, gateVerdictId: r?.gate_verdict.verdict_id ?? null, eligible: el ? el.eligible : null,
    blocking: (el?.blocking ?? []).map((b) => ({ code: b.code, message: b.message })),
    improvementBlocked: measured === "IMPROVED" && gate !== null && gate !== "PASS" };
}

// ---- provenance chain -----------------------------------------------------------------------------------------------

export interface Stage {
  key: string; label: string;
  state: "recorded" | "none_yet" | "not_recorded";
  id?: string | null; href?: string | null; status?: string | null; hash?: string | null; at?: string | null; by?: string | null;
  note?: string;
}

export interface ChainInput {
  evaluationId: string | null;
  diagnosis: { id: string; status?: string | null; hash?: string | null; at?: string | null; by?: string | null } | null;
  generation: { id: string; status?: string | null; at?: string | null; by?: string | null; feedbackHash?: string | null } | null;
  proposal: { id: string; review_status: string; content_hash: string; reviewed_by: string | null; reviewed_at: string | null } | null;
  experiment: Experiment | null;
  validation: Validation | null;
  release: ReleaseProposal | null;
}

const none = (key: string, label: string, note: string): Stage => ({ key, label, state: "none_yet", note });

/** The evidence chain, in order. A stage that does not exist yet says so; nothing is inferred. */
export function provenanceChain(c: ChainInput): Stage[] {
  const out: Stage[] = [];
  out.push(c.evaluationId ? { key: "evaluation", label: "Evaluation", state: "recorded", id: c.evaluationId, href: `/agent-evaluations/${c.evaluationId}` }
    : { key: "evaluation", label: "Evaluation", state: "not_recorded" });
  out.push(c.diagnosis ? { key: "diagnosis", label: "Diagnosis", state: "recorded", id: c.diagnosis.id, href: `/agent-evaluations/diagnoses/${c.diagnosis.id}`,
    status: c.diagnosis.status, hash: c.diagnosis.hash, at: c.diagnosis.at, by: c.diagnosis.by } : { key: "diagnosis", label: "Diagnosis", state: "not_recorded" });
  out.push(c.generation ? { key: "generation", label: "Generation", state: "recorded", id: c.generation.id, href: `/agent-evaluations/proposals/${c.generation.id}`,
    status: c.generation.status, hash: c.generation.feedbackHash, at: c.generation.at, by: c.generation.by,
    note: c.generation.feedbackHash ? "feedback hash shown" : undefined } : { key: "generation", label: "Generation", state: "not_recorded" });
  out.push(c.proposal ? { key: "proposal", label: "Proposal", state: "recorded", id: c.proposal.id, status: c.proposal.review_status,
    hash: c.proposal.content_hash, at: c.proposal.reviewed_at, by: c.proposal.reviewed_by } : { key: "proposal", label: "Proposal", state: "not_recorded" });
  const x = c.experiment;
  if (!x) {
    out.push(none("experiment", "Experiment", "not run"), none("verdict", "Gate verdict", "no experiment"),
      none("measured", "Measured result", "no experiment"));
  } else {
    out.push({ key: "experiment", label: "Experiment", state: "recorded", id: x.id, href: `/agent-evaluations/experiments/${x.id}`, status: x.status,
      at: x.approved_at, by: x.authorization?.experiment.approved_by ?? null });
    const v = x.results?.gate_verdict;
    out.push(v?.verdict_id ? { key: "verdict", label: "Gate verdict", state: "recorded", id: v.verdict_id, href: `/agent-evaluations/verdicts/${v.verdict_id}`, status: v.verdict }
      : none("verdict", "Gate verdict", x.status === "COMPLETED" ? "not recorded" : "not concluded"));
    out.push(x.results?.measured_outcome ? { key: "measured", label: "Measured result", state: "recorded", status: x.results.measured_outcome, note: x.measure_rule }
      : none("measured", "Measured result", "not concluded"));
  }
  out.push(c.validation ? { key: "validation", label: "Held-out validation", state: "recorded", id: c.validation.id, href: `/agent-evaluations/validations/${c.validation.id}`,
    status: c.validation.decision ?? c.validation.status, at: c.validation.decided_at, by: c.validation.created_by }
    : none("validation", "Held-out validation", "none yet"));
  out.push(c.release ? { key: "release", label: "Release proposal", state: "recorded", id: c.release.id, href: `/agent-evaluations/releases/${c.release.id}`,
    status: c.release.status, hash: c.release.bundle_hash, at: c.release.created_at, by: c.release.reviewed_by }
    : none("release", "Release proposal", "none yet"));
  return out;
}
