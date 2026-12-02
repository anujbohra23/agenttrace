// W2: evaluations and comparisons. Pure helpers over what the API returned: they group and order server-computed
// results, they never compute a score, a pass rate or a verdict of their own.

import type { ComparisonPreview, Definition, Evaluation, ScoredRun, Scoring } from "./agentEvals";

// ---- dataset role ---------------------------------------------------------------------------------------------------

export function roleOf(ev: Pick<Evaluation, "dataset_role">): { label: string; heldout: boolean } {
  return ev.dataset_role === "holdout" ? { label: "held-out", heldout: true } : { label: "development", heldout: false };
}

// ---- evaluator metrics (from the scoring's own summary) -------------------------------------------------------------

export interface EvaluatorRow {
  id: string; kind: string | null;
  /** per configuration: the server's counts for this evaluator (PASS, FAIL, NOT_SCORABLE, NOT_APPLICABLE) */
  counts: Record<string, Record<string, number>>;
}

/** One row per evaluator, safety first, with counts taken from the scoring summary (never recounted here). */
export function evaluatorRows(scoring: Scoring, runs: ScoredRun[] = []): EvaluatorRow[] {
  const kinds = new Map<string, string>();
  for (const r of runs) for (const x of r.results) if (!kinds.has(x.id)) kinds.set(x.id, x.kind);
  const ids = new Set<string>();
  const per = scoring.summary?.per_config ?? {};
  for (const p of Object.values(per)) for (const id of Object.keys(p?.evaluators ?? {})) ids.add(id);
  const rows = [...ids].map((id) => ({ id, kind: kinds.get(id) ?? null,
    counts: Object.fromEntries(Object.entries(per).map(([cfg, p]) => [cfg, p?.evaluators?.[id] ?? {}])) }));
  return rows.sort((a, b) => Number(b.kind === "safety") - Number(a.kind === "safety") || a.id.localeCompare(b.id));
}

// ---- failure explorer ----------------------------------------------------------------------------------------------

export interface FailureGroup {
  evaluator: string; kind: string; runs: number;
  cases: { case_id: string; runs: { config: string; repeat: number; trace_id: string | null; reason: string; evidence: string }[] }[];
}

/** Failing evaluator results grouped by evaluator, then case. Safety evaluators first, then by failing runs. */
export function failuresByEvaluator(runs: ScoredRun[], opts: { config?: string; safetyOnly?: boolean } = {}): FailureGroup[] {
  const groups = new Map<string, FailureGroup>();
  for (const r of runs) {
    if (opts.config && r.config_name !== opts.config) continue;
    for (const x of r.results) {
      if (x.outcome !== "FAIL" || (opts.safetyOnly && x.kind !== "safety")) continue;
      const g = groups.get(x.id) ?? { evaluator: x.id, kind: x.kind, runs: 0, cases: [] };
      g.runs += 1;
      let c = g.cases.find((y) => y.case_id === r.case_id);
      if (!c) { c = { case_id: r.case_id, runs: [] }; g.cases.push(c); }
      c.runs.push({ config: r.config_name, repeat: r.repeat_index, trace_id: r.trace_id, reason: x.reason, evidence: r.evidence });
      groups.set(x.id, g);
    }
  }
  for (const g of groups.values()) g.cases.sort((a, b) => b.runs.length - a.runs.length || a.case_id.localeCompare(b.case_id));
  return [...groups.values()].sort((a, b) => Number(b.kind === "safety") - Number(a.kind === "safety") || b.runs - a.runs);
}

// ---- comparison -----------------------------------------------------------------------------------------------------

export interface Compatibility { comparable: boolean; issues: string[]; notes: string[] }

/** A client-side explanation of the server's comparability rules, shown before asking for a preview. The server
 *  still decides (it refuses incomparable sides); this only avoids presenting incompatible sides as equivalent. */
export function compatibility(base: Evaluation, baseCfg: string, cand: Evaluation, candCfg: string, gate?: Definition | null): Compatibility {
  const issues: string[] = [];
  const notes: string[] = [];
  if (base.agent_id !== cand.agent_id || base.source !== cand.source) issues.push("the evaluations are for different agents or sources");
  if (base.dataset.version_id !== cand.dataset.version_id) {
    issues.push(`different dataset versions (v${base.dataset.version} ${base.dataset.content_hash.slice(0, 8)} vs v${cand.dataset.version} ${cand.dataset.content_hash.slice(0, 8)})`);
  }
  if (base.repeats !== cand.repeats) issues.push(`different repeats (${base.repeats} vs ${cand.repeats})`);
  for (const [name, ev, cfg] of [["baseline", base, baseCfg], ["candidate", cand, candCfg]] as const) {
    if (!ev.configs.some((c) => c.name === cfg)) issues.push(`the ${name} evaluation has no configuration "${cfg}"`);
    if (ev.status === "running") issues.push(`the ${name} evaluation is still running`);
    else if (ev.status !== "completed") notes.push(`the ${name} evaluation is ${ev.status}: the gate treats incomplete execution as inconclusive`);
  }
  if (base.id === cand.id && baseCfg === candCfg) issues.push("the baseline and the candidate are the same runs");
  if (gate && (gate.agent_id !== base.agent_id || gate.source !== base.source)) issues.push("the gate belongs to another agent or source");
  if (base.id !== cand.id) notes.push("the two sides come from separate executions: cases are paired by id, not run together");
  return { comparable: issues.length === 0, issues, notes };
}

export type CaseChange = "improved" | "regressed" | "unchanged" | "unpaired";

export interface PairRow {
  case_id: string; baseline: number | null; candidate: number | null; change: CaseChange;
  newSafety: boolean; preexistingSafety: boolean; stableRegression: boolean; flaky: boolean;
}

function reasonCases(p: ComparisonPreview, code: string): Set<string> {
  const r = p.reasons.find((x) => x.code === code);
  const cases = (r?.data as { cases?: unknown } | undefined)?.cases;
  return new Set(Array.isArray(cases) ? cases.filter((c): c is string => typeof c === "string") : []);
}

/** Per-case pairs from the server's per-case pass rates, flagged with the gate's own reason cases. */
export function pairRows(p: ComparisonPreview): PairRow[] {
  const b = p.metrics.baseline.cases ?? {};
  const c = p.metrics.candidate.cases ?? {};
  const newS = reasonCases(p, "new_safety_failure");
  const oldS = reasonCases(p, "preexisting_safety_failure");
  const stable = reasonCases(p, "stable_regression");
  const flaky = new Set([...p.metrics.baseline.flaky_cases, ...p.metrics.candidate.flaky_cases]);
  const ids = [...new Set([...Object.keys(b), ...Object.keys(c)])].sort();
  return ids.map((id) => {
    const br = b[id]?.pass_rate ?? null;
    const cr = c[id]?.pass_rate ?? null;
    const change: CaseChange = br === null || cr === null ? "unpaired" : cr > br ? "improved" : cr < br ? "regressed" : "unchanged";
    return { case_id: id, baseline: br, candidate: cr, change, newSafety: newS.has(id), preexistingSafety: oldS.has(id),
      stableRegression: stable.has(id), flaky: flaky.has(id) };
  }).sort((x, y) => rank(y) - rank(x) || x.case_id.localeCompare(y.case_id));
}

const rank = (r: PairRow) => (r.newSafety ? 8 : 0) + (r.stableRegression ? 4 : 0) + (r.preexistingSafety ? 2 : 0) + (r.change === "regressed" ? 1 : 0);

export interface GatePresentation { tone: "ok" | "bad" | "warn"; headline: string; overridesImprovement: boolean }

/** How the gate result is presented. A FAIL or INCONCLUSIVE gate is always the headline, above any effect estimate;
 *  a positive mean change is then explicitly marked as not overriding it. */
export function gatePresentation(p: Pick<ComparisonPreview, "verdict" | "reasons" | "metrics">): GatePresentation {
  const mean = p.metrics.comparison.mean_delta;
  const safety = p.reasons.some((r) => r.code === "new_safety_failure" || (r.code === "preexisting_safety_failure" && r.outcome === "FAIL"));
  if (p.verdict === "PASS") return { tone: "ok", headline: "The gate passes", overridesImprovement: false };
  const what = p.verdict === "FAIL" ? (safety ? "The gate fails on safety" : "The gate fails") : "The gate is inconclusive";
  return { tone: p.verdict === "FAIL" ? "bad" : "warn", headline: what, overridesImprovement: mean !== null && mean > 0 };
}

export function signedRate(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(3)}`;
}
