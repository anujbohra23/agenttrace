export function ms(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  if (v < 1) return `${v.toFixed(2)} ms`;
  if (v < 1000) return `${v.toFixed(digits)} ms`;
  if (v < 60_000) return `${(v / 1000).toFixed(v < 10_000 ? 2 : 1)} s`;
  return `${Math.floor(v / 60000)}m ${Math.round((v % 60000) / 1000)}s`;
}

export function pct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `${(v * 100).toFixed(digits)}%`;
}

export function num(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return v.toFixed(digits);
}

export function int(v: number | null | undefined): string {
  if (v === null || v === undefined) return "unknown";
  return v.toLocaleString();
}

export function signed(v: number | null | undefined, digits = 3, suffix = ""): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const s = v > 0 ? "+" : v < 0 ? "−" : "±";
  return `${s}${Math.abs(v).toFixed(digits)}${suffix}`;
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = (Date.now() - new Date(iso).getTime()) / 1000;
  if (d < 5) return "just now";
  if (d < 60) return `${Math.floor(d)}s ago`;
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function datetime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

export function shortId(id: string | null | undefined, n = 8): string {
  return id ? id.slice(0, n) : "—";
}

const LABELS: Record<string, string> = {
  provider_timeout: "Provider timeout", provider_connection: "Provider unreachable", provider_error: "Provider error",
  rate_limited: "Rate limited (429)", invalid_model_output: "Invalid model output", schema_validation: "Schema validation",
  tool_exception: "Tool exception", tool_timeout: "Tool timeout", tool_argument_validation: "Invalid tool arguments",
  retrieval_miss: "Retrieval miss", incorrect_ranking: "Incorrect ranking", unsupported_answer: "Unsupported answer",
  invalid_citation: "Invalid citation", repeated_loop: "Repeated loop", context_exhaustion: "Context exhausted",
  step_budget_exhausted: "Budget exhausted", incorrect_answer: "Incorrect answer", interrupted: "Interrupted",
  cancelled: "Cancelled", unknown: "Unknown",
  bm25: "BM25", dense: "Dense", hybrid: "Hybrid (RRF)", hybrid_rerank: "Hybrid + rerank",
  correct: "Correct", partial: "Partially correct", incorrect: "Incorrect", correct_abstention: "Correct abstention",
  false_abstention: "False abstention", missed_abstention: "Should have abstained", not_evaluable: "Not evaluable",
  verified: "Citations verified", partially_supported: "Partially supported", unsupported: "Unsupported",
  invalid_citations: "Invalid citations", abstained: "Abstained",
  tool_timeout_fault: "Tool timeout", malformed_tool_response: "Malformed tool response",
  unsupported_citation: "Unsupported citation", repeated_tool_call: "Repeated tool call",
  budget_exhaustion: "Budget exhaustion", rate_limit: "Rate limit",
  candidate_better: "Candidate better", baseline_better: "Baseline better",
  no_significant_difference: "No significant difference", insufficient_data: "Insufficient data", incomplete: "Incomplete",
  RECOMMEND: "Recommend", REJECT: "Reject", INCONCLUSIVE: "Inconclusive", NEEDS_MORE_EVIDENCE: "Needs more evidence",
  AWAITING_REVIEW: "Awaiting review", stage_synthesis: "Stage replay (synthesis)", full: "Full replay",
  reconstruction: "Reconstruction", retrieval_probe: "Retrieval probe", fixed: "Fixed", broke: "Broke",
  same_outcome: "Same outcome", not_scored: "Not scored", synthesis: "Synthesis", retrieval: "Retrieval",
  citation_format: "Citation format", abstention: "Abstention", grounding: "Grounding", tool_policy: "Tool policy",
  infrastructure: "Infrastructure", fix_failure: "Fix the failure", improve_grounding: "Improve grounding",
  reduce_retrieval_misses: "Reduce retrieval misses",
};

export function label(key: string | null | undefined): string {
  if (!key) return "—";
  return LABELS[key] ?? key.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}
