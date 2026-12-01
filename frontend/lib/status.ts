// W0: one status vocabulary for the whole application. Every badge that shows a lifecycle or outcome status maps the
// server's value to one of these kinds, so "failed" or "inconclusive" look the same on every page. The server's own
// value is always shown as text; the kind only chooses colour and icon. Unknown values are neutral, never "ok".

export type StatusKind =
  | "draft" | "approved" | "running" | "completed" | "failed" | "inconclusive" | "ineligible" | "cancelled" | "unknown";

export type Tone = "neutral" | "ok" | "bad" | "warn" | "info" | "accent" | "violet";

const KINDS: Record<Exclude<StatusKind, "unknown">, string[]> = {
  draft: ["CREATED", "DRAFT", "PROPOSED", "PENDING", "QUEUED", "AWAITING_REVIEW", "OPEN"],
  approved: ["APPROVED", "AUTHORIZED"],
  running: ["RUNNING", "IN_PROGRESS", "STARTED", "ACTIVE"],
  completed: ["COMPLETED", "OK", "PASS", "PASSED", "SUCCEEDED", "ELIGIBLE", "RELEASED", "IMPROVED", "RECOMMEND", "DECIDED", "STOPPED"],
  failed: ["FAILED", "FAIL", "ERROR", "TIMED_OUT", "REJECT", "REJECTED", "REGRESSED", "BLOCKED", "BLOCKED_UNSAFE"],
  inconclusive: ["INCONCLUSIVE", "NEEDS_MORE_EVIDENCE", "NOT_MEASURABLE", "UNKNOWN"],
  ineligible: ["INELIGIBLE", "NOT_ELIGIBLE"],
  cancelled: ["CANCELLED", "CANCELED", "ABANDONED", "INTERRUPTED", "SUPERSEDED", "WITHDRAWN"],
};

const LOOKUP = new Map<string, StatusKind>(
  Object.entries(KINDS).flatMap(([kind, values]) => values.map((v) => [v, kind as StatusKind] as const)));

export function statusKind(status: string | null | undefined): StatusKind {
  if (!status) return "unknown";
  return LOOKUP.get(status.trim().toUpperCase().replace(/[\s-]+/g, "_")) ?? "unknown";
}

export const KIND_TONE: Record<StatusKind, Tone> = {
  draft: "neutral", approved: "accent", running: "info", completed: "ok", failed: "bad", inconclusive: "warn",
  ineligible: "warn", cancelled: "neutral", unknown: "neutral",
};

export function statusToneOf(status: string | null | undefined): Tone {
  return KIND_TONE[statusKind(status)];
}

/** "TIMED_OUT" → "Timed out"; the server's value, readable. */
export function statusText(status: string | null | undefined): string {
  if (!status) return "—";
  const s = status.replace(/_/g, " ").toLowerCase();
  return s[0].toUpperCase() + s.slice(1);
}
