// Validated categorical slots (dataviz reference palette, dark steps) used in fixed order.
export const SERIES = { baseline: "#3987e5", candidate: "#d95926" } as const;
export const KIND_COLORS: Record<string, string> = {
  agent: "#9085e9", node: "#5c6478", llm: "#3987e5", tool: "#d95926", retrieval: "#199e70",
  rerank: "#c98500", validation: "#d55181", evaluation: "#e66767", custom: "#8b93a7",
};
export const STATUS = { ok: "#34d399", bad: "#f87171", warn: "#fbbf24" } as const;
export const SINGLE = "#3987e5";
