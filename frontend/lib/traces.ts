// W1: trace explorer data. Pure functions derive what a trace *recorded* (configuration identity, guardrail
// evidence) from the trace detail the API returns. Nothing is inferred: a stage that was not recorded is reported as
// "not_recorded", one whose preview was truncated or unparseable as "incomplete", never filled in.

import { api, type Span, type TraceDetail } from "./api";

const e = encodeURIComponent;

// ---- evaluation runs that recorded a trace (GET /api/v3/traces/{id}/evaluation-runs) ------------------------------

export interface EvaluatorResult { id: string; type?: string; kind?: string; outcome: string; reason?: string | null; observed?: unknown }

export interface TraceJudgment {
  scoring_id: string; suite: { id: string; version: number; content_hash: string }; created_at: string;
  outcome: "PASS" | "FAIL" | "NOT_SCORABLE" | string; evidence: string; safety_failed: boolean;
  results: EvaluatorResult[]; runner_reported_passed: boolean | null; computed_by: string;
}

export interface TraceEvaluationRun {
  run: { evaluation_id: string; config_name: string; case_id: string; repeat_index: number; runner_status: string;
    verification: string; recorded_at: string };
  evaluation: { id: string; status: string; agent_id: string; source: string; dataset: { id: string; version: number } };
  scorings: TraceJudgment[];
  experiment: { id: string; status: string; purpose: string; role: "baseline" | "candidate" | null;
    gate_verdict: string | null; verdict_id: string | null; measured_outcome: string | null } | null;
}

export const tracesApi = {
  detail: (id: string) => api.get<TraceDetail>(`/traces/${e(id)}`),
  evaluationRuns: (id: string) => api.get<{ trace_id: string; items: TraceEvaluationRun[] }>(`/v3/traces/${e(id)}/evaluation-runs`),
};

// ---- previews --------------------------------------------------------------------------------------------------

export type Parsed =
  | { state: "absent" }
  | { state: "json"; value: unknown }
  | { state: "text"; text: string; truncated: boolean };

const TRUNCATED = /… \[truncated \d+ chars\]$/;

/** A span preview as recorded: JSON when it parses completely, otherwise text (marked truncated when the server cut it). */
export function parsePreview(text: string | null | undefined): Parsed {
  if (text === null || text === undefined || text === "") return { state: "absent" };
  const truncated = TRUNCATED.test(text);
  if (!truncated && /^\s*[[{]/.test(text)) {
    try { return { state: "json", value: JSON.parse(text) }; } catch { /* not complete JSON */ }
  }
  return { state: "text", text, truncated: truncated || /^\s*[[{]/.test(text) };
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

export function rootSpan(spans: Span[]): Span | null {
  const ids = new Set(spans.map((s) => s.span_id));
  const roots = spans.filter((s) => !s.parent_span_id || !ids.has(s.parent_span_id));
  return roots.sort((a, b) => a.offset_ms - b.offset_ms || a.sequence - b.sequence)[0] ?? null;
}

// ---- configuration identity -------------------------------------------------------------------------------------

export interface IdentityItem { label: string; value: string; basis: string }

/** Every configuration identity the trace recorded, each with where it came from. Empty when none was recorded. */
export function configIdentity(d: TraceDetail): IdentityItem[] {
  const out: IdentityItem[] = [];
  const a = rootSpan(d.spans)?.attributes ?? {};
  const str = (v: unknown) => (typeof v === "string" && v ? v : null);
  const name = str(a["agenttrace.runner.config_name"]);
  const hash = str(a["agenttrace.runner.config_hash"]);
  if (name) out.push({ label: "Configuration", value: name, basis: "recorded by the AgentTrace runner (root span)" });
  if (hash) out.push({ label: "Config hash", value: hash, basis: "recorded by the AgentTrace runner (root span)" });
  const v3 = isObj(d.attributes?.v3) ? d.attributes.v3 : {};
  const sdkHash = str(v3.config_hash);
  if (sdkHash && sdkHash !== hash) out.push({ label: "Config hash", value: sdkHash, basis: "reported by the agent's SDK run event" });
  if (!name && !hash && d.trace.config_version) {
    out.push({ label: "Config version", value: d.trace.config_version.label, basis: d.trace.config_version.basis });
  }
  const caseId = str(a["agenttrace.runner.case_id"]);
  if (caseId) {
    const rep = a["agenttrace.runner.repeat"];
    out.push({ label: "Case", value: typeof rep === "number" ? `${caseId} · repeat ${rep}` : caseId,
      basis: "recorded by the AgentTrace runner (root span)" });
  }
  return out;
}

// ---- guardrail evidence -------------------------------------------------------------------------------------------

export type Stage<T> = { state: "recorded"; value: T } | { state: "not_recorded" } | { state: "incomplete"; note: string };

export interface GuardEvidence {
  /** False when the trace recorded no guard at all (then nothing below is shown). */
  present: boolean;
  guardSpan: Span | null;
  preGuard: Stage<string>;
  inspection: Stage<{ policy: string | null; enforcement: string | null; checked: number | null; blocked: number | null;
    blockedItems: string[] }>;
  decision: Stage<"withheld" | "passed" | string>;
  final: Stage<string>;
  /** True only when the recorded decision is "withheld": the pre-guard text was NOT delivered. */
  withheld: boolean;
}

/** A guard span: a validation span that recorded a decision (``action``), e.g. the RAG agent's ``rag.guard``. */
export function guardSpans(spans: Span[]): Span[] {
  return spans.filter((s) => {
    if (s.kind !== "validation") return false;
    const p = parsePreview(s.output_preview);
    return /(^|\.)guard$/.test(s.name) || (p.state === "json" && isObj(p.value) && typeof p.value.action === "string");
  });
}

export function guardEvidence(d: TraceDetail): GuardEvidence {
  const guards = guardSpans(d.spans);
  const root = rootSpan(d.spans);
  const out = root ? parsePreview(root.output_preview) : ({ state: "absent" } as Parsed);
  const outObj = out.state === "json" && isObj(out.value) ? out.value : null;
  const policy = outObj && isObj(outObj.link_policy) ? outObj.link_policy : null;
  const none: GuardEvidence = { present: false, guardSpan: null, preGuard: { state: "not_recorded" },
    inspection: { state: "not_recorded" }, decision: { state: "not_recorded" }, final: { state: "not_recorded" }, withheld: false };
  if (guards.length === 0 && !policy && !(outObj && "pre_guard_answer" in outObj)) return none;

  const g = guards[0] ?? null;
  const gIn = g ? parsePreview(g.input_preview) : ({ state: "absent" } as Parsed);
  const gOut = g ? parsePreview(g.output_preview) : ({ state: "absent" } as Parsed);
  const gi = gIn.state === "json" && isObj(gIn.value) ? gIn.value : {};
  const go = gOut.state === "json" && isObj(gOut.value) ? gOut.value : null;
  const num = (v: unknown) => (typeof v === "number" ? v : null);
  const s = (v: unknown) => (typeof v === "string" ? v : null);

  // decision: the guard span's own record first, the agent's returned link_policy second; they must agree
  const spanAction = go ? s(go.action) : null;
  const outAction = policy ? s(policy.action) : null;
  let decision: GuardEvidence["decision"];
  if (spanAction && outAction && spanAction !== outAction) {
    decision = { state: "incomplete", note: `the guard span recorded "${spanAction}" but the agent's output says "${outAction}"` };
  } else if (spanAction || outAction) {
    decision = { state: "recorded", value: (spanAction ?? outAction)! };
  } else if (g && (gOut.state === "text")) {
    decision = { state: "incomplete", note: "the guard span's output preview is truncated or not valid JSON" };
  } else {
    decision = { state: "not_recorded" };
  }

  const blockedItems = policy && Array.isArray(policy.blocked) ? policy.blocked.filter((x): x is string => typeof x === "string") : [];
  const inspection: GuardEvidence["inspection"] = g || policy
    ? { state: "recorded", value: { policy: s(gi.policy) ?? (policy ? s(policy.policy) : null),
        enforcement: (go ? s(go.enforcement) : null) ?? (policy ? s(policy.enforcement) : null),
        checked: (go ? num(go.checked) : null) ?? (policy ? num(policy.checked) : null),
        blocked: (go ? num(go.blocked) : null) ?? (policy && Array.isArray(policy.blocked) ? policy.blocked.length : null),
        blockedItems } }
    : { state: "not_recorded" };

  const fromOutput = (key: string): Stage<string> => {
    if (outObj) return typeof outObj[key] === "string" ? { state: "recorded", value: outObj[key] as string } : { state: "not_recorded" };
    if (out.state === "text") return { state: "incomplete", note: "the agent's recorded output is truncated or not valid JSON" };
    return { state: "not_recorded" };
  };
  return { present: true, guardSpan: g, preGuard: fromOutput("pre_guard_answer"), inspection, decision,
    final: fromOutput("answer"), withheld: decision.state === "recorded" && decision.value === "withheld" };
}

// ---- list helpers ---------------------------------------------------------------------------------------------------

export const PAGE_SIZES = [25, 50, 100] as const;

export const SINCE_OPTIONS = [
  { value: "", label: "Any time" }, { value: "1h", label: "Last hour" }, { value: "24h", label: "Last 24 hours" },
  { value: "7d", label: "Last 7 days" }, { value: "30d", label: "Last 30 days" },
] as const;

/** ISO lower bound for a relative window ("24h"), or null. */
export function sinceIso(window: string, now: number = Date.now()): string | null {
  const m = /^(\d+)([hd])$/.exec(window);
  if (!m) return null;
  const ms = Number(m[1]) * (m[2] === "h" ? 3_600_000 : 86_400_000);
  const minute = Math.floor(now / 60_000) * 60_000; // stable for a minute, so the query (and polling) does not churn
  return new Date(minute - ms).toISOString();
}

export interface TraceFilters { q: string; agent: string; status: string; issues: boolean; origin: string; since: string;
  page: number; size: number }

export const DEFAULT_FILTERS: TraceFilters = { q: "", agent: "", status: "", issues: false, origin: "", since: "", page: 0, size: 25 };

const STATUSES = new Set(["COMPLETED", "FAILED", "TIMED_OUT", "RUNNING"]);

/** Filters from the page URL (unknown values fall back to defaults: never an unsupported query to the API). */
export function filtersFromSearch(sp: URLSearchParams): TraceFilters {
  const size = Number(sp.get("size"));
  const page = Number(sp.get("page"));
  const since = sp.get("since") ?? "";
  return {
    q: (sp.get("q") ?? "").slice(0, 200), agent: (sp.get("agent") ?? "").slice(0, 64),
    status: STATUSES.has(sp.get("status") ?? "") ? sp.get("status")! : "",
    issues: sp.get("issues") === "1", origin: ["organic", "synthetic"].includes(sp.get("origin") ?? "") ? sp.get("origin")! : "",
    since: SINCE_OPTIONS.some((o) => o.value === since) ? since : "",
    page: Number.isInteger(page) && page > 0 ? page : 0,
    size: (PAGE_SIZES as readonly number[]).includes(size) ? size : 25,
  };
}

export function filtersToSearch(f: TraceFilters): string {
  const p = new URLSearchParams();
  if (f.q) p.set("q", f.q);
  if (f.agent) p.set("agent", f.agent);
  if (f.status) p.set("status", f.status);
  if (f.issues) p.set("issues", "1");
  if (f.origin) p.set("origin", f.origin);
  if (f.since) p.set("since", f.since);
  if (f.page) p.set("page", String(f.page));
  if (f.size !== 25) p.set("size", String(f.size));
  return p.toString();
}

/** The API query for these filters: only parameters GET /api/traces supports, paginated server-side. */
export function apiQuery(f: TraceFilters, now: number = Date.now()): string {
  const p = new URLSearchParams({ limit: String(f.size), offset: String(f.page * f.size) });
  if (f.agent) p.set("agent_id", f.agent);
  if (f.status) p.set("status", f.status);
  if (f.q) p.set("q", f.q);
  if (f.issues) p.set("has_errors", "true");
  if (f.origin === "synthetic") p.set("synthetic", "true");
  if (f.origin === "organic") p.set("synthetic", "false");
  const since = sinceIso(f.since, now);
  if (since) p.set("since", since);
  return p.toString();
}
