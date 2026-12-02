// W4: release readiness and configuration history. Typed client and pure helpers over recorded records. Eligibility
// (a decision on evidence) and release status (someone recorded applying it) are separate; AgentTrace never deploys.

import { api } from "./api";
import type { ReviewAuthorization } from "./review";
import type { ReleaseProposal } from "./releases";

const e = encodeURIComponent;

export type OriginKind = "evaluation" | "proposal_candidate" | "experiment_baseline" | "experiment_candidate" |
  "release_baseline" | "release_candidate" | "released" | "rolled_back_to";

export interface Origin { kind: OriginKind | string; id: string; at: string | null; status: string | null; by: string | null; ref?: string }

export interface ConfigVersion {
  config_hash: string; names: string[]; sources: string[]; entrypoint: string | null;
  settings: Record<string, unknown> | null; settings_from: string | null; parents: string[];
  first_seen: string | null; last_seen: string | null; released: boolean; origins: Origin[];
}

export interface ConfigHistory { agent_id: string; source: string | null; items: ConfigVersion[]; truncated: string[]; labels: Record<string, string> }

export const configApi = {
  history: (agentId: string, source?: string) =>
    api.get<ConfigHistory>(`/v3/agents/${e(agentId)}/configurations${source ? `?source=${e(source)}` : ""}`),
  releaseProposals: (agentId?: string) =>
    api.get<{ items: (ReleaseProposal & { review_authorization?: ReviewAuthorization })[] }>(`/v3/release-proposals${agentId ? `?agent_id=${e(agentId)}` : ""}`),
};

/** Where each recorded origin of a configuration lives in the application (null: no page for it). */
export function originHref(o: Origin): string | null {
  switch (o.kind) {
    case "evaluation": return `/agent-evaluations/${o.id}`;
    case "proposal_candidate": return o.ref ? `/agent-evaluations/proposals/${o.ref}` : null;
    case "experiment_baseline": case "experiment_candidate": return `/agent-evaluations/experiments/${o.id}`;
    case "release_baseline": case "release_candidate": return `/agent-evaluations/releases/${o.id}`;
    case "released": case "rolled_back_to": return `/agent-evaluations/released/${o.id}`;
    default: return null;
  }
}

export const ORIGIN_LABEL: Record<string, string> = {
  evaluation: "evaluated", proposal_candidate: "proposed", experiment_baseline: "experiment baseline",
  experiment_candidate: "experiment candidate", release_baseline: "release baseline", release_candidate: "release candidate",
  released: "recorded as released", rolled_back_to: "rolled back to",
};

// ---- structured settings comparison --------------------------------------------------------------------------------

export type SettingChange = { path: string; kind: "added" | "removed" | "changed"; before?: unknown; after?: unknown };

export type Diff = { available: true; changes: SettingChange[] } | { available: false; reason: string };

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

function walk(a: unknown, b: unknown, path: string, out: SettingChange[]): void {
  if (isObj(a) && isObj(b)) {
    for (const k of [...new Set([...Object.keys(a), ...Object.keys(b)])].sort()) {
      const p = path ? `${path}.${k}` : k;
      if (!(k in a)) out.push({ path: p, kind: "added", after: b[k] });
      else if (!(k in b)) out.push({ path: p, kind: "removed", before: a[k] });
      else walk(a[k], b[k], p, out);
    }
    return;
  }
  if (JSON.stringify(a) !== JSON.stringify(b)) out.push({ path: path || "(root)", kind: "changed", before: a, after: b });
}

/** A structural comparison of two recorded settings objects. Unavailable (never guessed) when either side has no
 *  recorded settings. */
export function diffSettings(from: ConfigVersion | null | undefined, to: ConfigVersion | null | undefined): Diff {
  if (!from || !to) return { available: false, reason: "the other configuration is not in this history" };
  if (from.settings === null) return { available: false, reason: `no readable record stores the settings of ${from.config_hash.slice(0, 10)}` };
  if (to.settings === null) return { available: false, reason: `no readable record stores the settings of ${to.config_hash.slice(0, 10)}` };
  const changes: SettingChange[] = [];
  walk(from.settings, to.settings, "", changes);
  return { available: true, changes };
}

// ---- release status ----------------------------------------------------------------------------------------------

export interface ReleaseState {
  decision: string;               // the release proposal's review state
  heldout: string | null;         // the validation decision it rests on
  gate: string | null;            // the improvement experiment's gate verdict
  measured: string | null;
  released: boolean;              // someone recorded applying it (a released configuration exists)
  releaseLabel: string;
}

export function releaseState(p: ReleaseProposal): ReleaseState {
  const pv = p.provenance;
  const released = !!p.released_configuration_id;
  return { decision: p.status, heldout: pv?.validation?.decision ?? null, gate: pv?.improvement_experiment?.gate_verdict ?? null,
    measured: pv?.improvement_experiment?.measured_outcome ?? null, released,
    releaseLabel: released ? "recorded as released (applied by a person; AgentTrace never deploys)"
      : p.status === "APPROVED" ? "approved, not recorded as released" : "not released" };
}
