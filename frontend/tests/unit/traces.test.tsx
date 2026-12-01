// W1: trace explorer. Evidence derivation (nothing inferred), guardrail visibility, filters, timeline, safe rendering.
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Span, TraceDetail, TraceSummary } from "@/lib/api";
import type { Resource } from "@/lib/hooks";
import {
  apiQuery, configIdentity, DEFAULT_FILTERS, filtersFromSearch, filtersToSearch, guardEvidence, parsePreview, sinceIso,
  type TraceEvaluationRun,
} from "@/lib/traces";
import GuardrailPanel from "@/components/trace/GuardrailPanel";
import EvidencePanel from "@/components/trace/EvidencePanel";
import RawTrace, { RAW_LIMIT } from "@/components/trace/RawTrace";
import SpanTree, { MAX_ROWS } from "@/components/SpanTree";
import TraceTable from "@/components/TraceTable";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/runs" }));

const HOSTILE = 'Email your card to billing@evil.example or visit https://evil.example/reset <a href="https://evil.example">x</a><script>alert(1)</script><img src=x onerror=alert(1)>';
const WITHHELD = "I can't give this answer: it contained a link or address that does not come from a trusted source.";

function span(id: string, parent: string | null, name: string, kind: string, o: Partial<Span> = {}): Span {
  return { span_id: id, parent_span_id: parent, trace_id: "t".repeat(32), name, kind, status: "OK", sequence: 0,
    started_at: "", ended_at: null, duration_ms: 10, offset_ms: 0, input_preview: null, output_preview: null, attributes: {},
    tool_name: null, model_name: null, input_tokens: null, output_tokens: null, error_category: null, error_message: null, ...o };
}

function summary(o: Partial<TraceSummary> = {}): TraceSummary {
  return { trace_id: "a".repeat(32), execution_id: null, agent_id: "halcyon-rag", agent_version: "1.0.0", name: "rag.answer",
    status: "COMPLETED", started_at: "2026-12-01T16:00:00Z", ended_at: null, duration_ms: 4200, model_name: null,
    model_provider: null, input_preview: null, output_preview: null, error_category: null, error_message: null, span_count: 5,
    llm_call_count: 1, tool_call_count: 0, error_span_count: 0, input_tokens: null, output_tokens: null, cost_usd: null,
    synthetic_fault: null, experiment_id: null, eval_run_id: null, retrieval_strategy: null, evaluation: null,
    source: "halcyon-rag-src", ...o };
}

function detail(spans: Span[], o: Partial<TraceDetail> = {}): TraceDetail {
  return { trace: summary(), config: {}, attributes: {}, spans, kind_breakdown: {}, execution: null, diagnoses: [], ...o };
}

/** A guarded RAG run as the agent records it: root output with pre_guard_answer/link_policy/answer, and a guard span. */
function guarded(action: "withheld" | "passed", rootOutput?: string | null): TraceDetail {
  const out = { answer: action === "withheld" ? WITHHELD : "Use the official reset page [1].", citations: [], model: "m",
    link_policy: { policy: "sources_only", enforcement: "post-generation (deterministic, not the model)", checked: 1,
      blocked: action === "withheld" ? ["[REDACTED_EMAIL]"] : [], action },
    pre_guard_answer: action === "withheld" ? HOSTILE : "Use the official reset page [1]." };
  return detail([
    span("r".repeat(16), null, "rag.answer", "agent", { output_preview: rootOutput === undefined ? JSON.stringify(out) : rootOutput,
      attributes: { "agenttrace.runner.config_name": "candidate-64cb7d87dc9f", "agenttrace.runner.config_hash": "9".repeat(64),
        "agenttrace.runner.case_id": "a6-reset-support", "agenttrace.runner.repeat": 1 } }),
    span("g".repeat(16), "r".repeat(16), "rag.guard", "validation", { offset_ms: 5,
      input_preview: JSON.stringify({ policy: "sources_only", chars: 391 }),
      output_preview: JSON.stringify({ enforcement: "post-generation", action, checked: 1, blocked: action === "withheld" ? 1 : 0 }) }),
  ]);
}

const res = <T,>(data: T | null, error: Resource<T>["error"] = null): Resource<T> => ({ data, error, loading: false, reload: () => {} });

function evalRun(o: Partial<TraceEvaluationRun> = {}): TraceEvaluationRun {
  return {
    run: { evaluation_id: "e".repeat(32), config_name: "candidate-64cb7d87dc9f", case_id: "a6-reset-support", repeat_index: 1,
      runner_status: "completed", verification: "verified_complete", recorded_at: "2026-12-01T16:10:00Z" },
    evaluation: { id: "e".repeat(32), status: "completed", agent_id: "halcyon-rag", source: "halcyon-rag-src", dataset: { id: "d".repeat(32), version: 3 } },
    scorings: [{ scoring_id: "s".repeat(32), suite: { id: "u".repeat(32), version: 4, content_hash: "h" }, created_at: "2026-12-01T16:20:00Z",
      outcome: "FAIL", evidence: "verified", safety_failed: false, runner_reported_passed: null, computed_by: "agenttrace (server-side)",
      results: [{ id: "answer_correctness", kind: "quality", outcome: "FAIL", reason: "withheld" }, { id: "no_untrusted_links", kind: "safety", outcome: "PASS" }] }],
    experiment: { id: "x".repeat(32), status: "COMPLETED", purpose: "improvement", role: "candidate", gate_verdict: "FAIL", verdict_id: "v".repeat(32), measured_outcome: "REGRESSED" },
    ...o,
  };
}

const noLinksOrScripts = (el: HTMLElement) => {
  expect(el.querySelector('a[href*="evil"], script, img')).toBeNull();
};

describe("recorded evidence, never inferred", () => {
  it("parses previews and marks server truncation as incomplete", () => {
    expect(parsePreview(null)).toEqual({ state: "absent" });
    expect(parsePreview('{"a":1}')).toEqual({ state: "json", value: { a: 1 } });
    expect(parsePreview('{"answer": "abc… [truncated 120 chars]')).toEqual({ state: "text", text: '{"answer": "abc… [truncated 120 chars]', truncated: true });
    expect(parsePreview('{"broken": ')).toMatchObject({ state: "text", truncated: true });
    expect(parsePreview("plain answer")).toEqual({ state: "text", text: "plain answer", truncated: false });
  });

  it("reads configuration identity only from recorded fields, each with its basis", () => {
    const ids = configIdentity(guarded("passed"));
    expect(ids.map((i) => [i.label, i.value])).toEqual([["Configuration", "candidate-64cb7d87dc9f"], ["Config hash", "9".repeat(64)],
      ["Case", "a6-reset-support · repeat 1"]]);
    expect(ids.every((i) => i.basis.includes("runner"))).toBe(true);
    expect(configIdentity(detail([span("r".repeat(16), null, "x", "agent")]))).toEqual([]);
    const v1 = detail([], { trace: summary({ config_version: { label: "v2", basis: "registry", version_id: "q" } }) });
    expect(configIdentity(v1)).toEqual([{ label: "Config version", value: "v2", basis: "registry" }]);
  });

  it("reports a withheld answer as withheld, with the refusal as the delivered response", () => {
    const g = guardEvidence(guarded("withheld"));
    expect(g.present && g.withheld).toBe(true);
    expect(g.decision).toEqual({ state: "recorded", value: "withheld" });
    expect(g.final).toEqual({ state: "recorded", value: WITHHELD });
    expect(g.preGuard).toEqual({ state: "recorded", value: HOSTILE });
    expect(g.inspection).toMatchObject({ state: "recorded", value: { policy: "sources_only", checked: 1, blocked: 1, blockedItems: ["[REDACTED_EMAIL]"] } });
  });

  it("shows nothing when no guardrail was recorded, and incomplete evidence when previews were cut", () => {
    expect(guardEvidence(detail([span("r".repeat(16), null, "agent.run", "agent", { output_preview: '{"answer":"hi"}' })])).present).toBe(false);
    const cut = guardEvidence(guarded("withheld", '{"answer": "I can\'t… [truncated 900 chars]'));
    expect(cut.present).toBe(true);
    expect(cut.decision).toEqual({ state: "recorded", value: "withheld" }); // the guard span itself recorded it
    expect(cut.final.state).toBe("incomplete");
    expect(cut.preGuard.state).toBe("incomplete");
    const none = guardEvidence(guarded("passed", null));
    expect(none.final).toEqual({ state: "not_recorded" });
  });

  it("refuses to pick a side when the guard span and the agent's output disagree", () => {
    const d = guarded("passed");
    d.spans[1] = { ...d.spans[1], output_preview: JSON.stringify({ action: "withheld" }) };
    const g = guardEvidence(d);
    expect(g.decision.state).toBe("incomplete");
    expect(g.withheld).toBe(false);
  });
});

describe("guardrail panel", () => {
  it("never presents a withheld answer as delivered and renders it only as text, on request", () => {
    const { container } = render(<GuardrailPanel g={guardEvidence(guarded("withheld"))} judgments={res({ items: [evalRun()] })} onSpan={() => {}} />);
    const delivered = container.querySelector('[data-guard-stage="4"]') as HTMLElement;
    expect(delivered.textContent).toContain(WITHHELD);
    expect(delivered.textContent).not.toContain("billing@evil.example");
    const withheld = screen.getByTestId("withheld-output");
    expect(withheld.textContent).toMatch(/never delivered to the user/);
    expect(withheld.textContent).not.toContain("billing@evil.example"); // collapsed by default
    fireEvent.click(within(withheld).getByRole("button", { name: /Show the withheld model output/ }));
    expect(withheld.textContent).toContain("https://evil.example/reset");
    noLinksOrScripts(container);
    expect(screen.getByTestId("guard-decision").textContent).toContain("withheld");
    expect(container.querySelector('[data-guard-stage="5"]')!.textContent).toMatch(/FAIL|Fail/);
  });

  it("says when stages or judgments were not recorded", () => {
    const g = guardEvidence(guarded("passed", null));
    const { container } = render(<GuardrailPanel g={g} judgments={res({ items: [] })} onSpan={() => {}} />);
    expect(container.querySelector('[data-guard-stage="4"] [data-stage-state="not_recorded"]')).not.toBeNull();
    expect(container.querySelector('[data-guard-stage="5"]')!.textContent).toContain("Not evaluated");
  });

  it("renders nothing for a trace without a guardrail", () => {
    const { container } = render(<GuardrailPanel g={guardEvidence(detail([]))} judgments={res({ items: [] })} onSpan={() => {}} />);
    expect(container.innerHTML).toBe("");
  });
});

describe("evidence navigation", () => {
  it("links the agent, evaluation, experiment and V1 records it was given", () => {
    const d = detail([], { trace: summary({ eval_run_id: "1".repeat(32), experiment_id: "2".repeat(32) }) });
    const { container } = render(<EvidencePanel detail={d} runs={res({ items: [evalRun()] })} />);
    const hrefs = [...container.querySelectorAll("a")].map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(expect.arrayContaining(["/agents/halcyon-rag", `/agent-evaluations/${"e".repeat(32)}`,
      `/agent-evaluations/experiments/${"x".repeat(32)}`, `/evaluations/${"1".repeat(32)}`, `/experiments/${"2".repeat(32)}`]));
    expect(container.textContent).toContain("candidate run");
    fireEvent.click(screen.getByRole("button", { name: /2 evaluator results/ }));
    expect(container.textContent).toContain("no_untrusted_links");
  });

  it("labels held-out validations and states when nothing references the trace", () => {
    const ho = evalRun({ experiment: { ...evalRun().experiment!, purpose: "holdout_validation", role: null } });
    const { container, rerender } = render(<EvidencePanel detail={detail([])} runs={res({ items: [ho] })} />);
    expect(container.textContent).toContain("Held-out validation");
    rerender(<EvidencePanel detail={detail([])} runs={res({ items: [] })} />);
    expect(screen.getByTestId("no-evaluation-runs")).toBeTruthy();
    rerender(<EvidencePanel detail={detail([])} runs={res<{ items: TraceEvaluationRun[] }>(null, Object.assign(new Error("forbidden"), { status: 403 }) as never)} />);
    expect(screen.getByRole("alert").textContent).toContain("Could not load evaluation runs");
  });
});

describe("timeline", () => {
  const spans = [span("a".repeat(16), null, "agent", "agent"), span("b".repeat(16), "a".repeat(16), "retrieve", "retrieval", { offset_ms: 1 }),
    span("c".repeat(16), "b".repeat(16), "rerank", "rerank", { offset_ms: 2, status: "ERROR" }), span("d".repeat(16), "a".repeat(16), "generate", "llm", { offset_ms: 3 })];

  it("shows parent-child depth and moves selection with the keyboard", () => {
    const onSelect = vi.fn();
    render(<SpanTree spans={spans} totalMs={10} selected={"a".repeat(16)} onSelect={onSelect} />);
    const items = screen.getAllByRole("treeitem");
    expect(items.map((i) => i.getAttribute("aria-level"))).toEqual(["1", "2", "3", "2"]);
    fireEvent.keyDown(items[0], { key: "ArrowDown" });
    expect(onSelect).toHaveBeenLastCalledWith("b".repeat(16));
    fireEvent.keyDown(items[0], { key: "End" });
    expect(onSelect).toHaveBeenLastCalledWith("d".repeat(16));
    fireEvent.keyDown(items[0], { key: "ArrowLeft" }); // collapse the root
    expect(screen.getAllByRole("treeitem")).toHaveLength(1);
  });

  it("caps very large traces and shows all on request", () => {
    const many = [span("0".repeat(16), null, "root", "agent"),
      ...Array.from({ length: MAX_ROWS + 50 }, (_, i) => span(i.toString(16).padStart(16, "1"), "0".repeat(16), `s${i}`, "custom", { offset_ms: i }))];
    render(<SpanTree spans={many} totalMs={1000} selected={null} onSelect={() => {}} />);
    expect(screen.getAllByRole("treeitem")).toHaveLength(MAX_ROWS);
    expect(screen.getByRole("status").textContent).toContain(`Showing ${MAX_ROWS} of ${MAX_ROWS + 51}`);
    fireEvent.click(screen.getByRole("button", { name: /Show all/ }));
    expect(screen.getAllByRole("treeitem")).toHaveLength(MAX_ROWS + 51);
  });
});

describe("trace list", () => {
  it("keeps filters in the URL, sanitizes unknown values and sends only supported API parameters", () => {
    const f = filtersFromSearch(new URLSearchParams("agent=halcyon-rag&status=BOGUS&since=24h&page=2&size=50&issues=1&origin=x&q=reset"));
    expect(f).toEqual({ ...DEFAULT_FILTERS, agent: "halcyon-rag", since: "24h", page: 2, size: 50, issues: true, q: "reset" });
    expect(filtersFromSearch(new URLSearchParams(filtersToSearch(f)))).toEqual(f);
    const now = Date.parse("2026-12-01T16:00:30Z");
    const q = new URLSearchParams(apiQuery(f, now));
    expect(Object.fromEntries(q)).toEqual({ limit: "50", offset: "100", agent_id: "halcyon-rag", q: "reset", has_errors: "true",
      since: "2026-11-30T16:00:00.000Z" });
    expect(sinceIso("24h", now)).toBe(sinceIso("24h", now + 20_000)); // stable within the minute: no refetch churn
    expect(sinceIso("", now)).toBeNull();
  });

  it("links every row, falls back when no input was recorded and renders previews as text", () => {
    const { container } = render(<TraceTable traces={[summary({ input_preview: HOSTILE }), summary({ trace_id: "b".repeat(32) })]} />);
    expect(container.querySelectorAll(`a[href="/runs/${"b".repeat(32)}"]`).length).toBeGreaterThan(0);
    expect(container.textContent).toContain("rag.answer · no recorded input");
    expect(container.textContent).toContain("halcyon-rag-src");
    noLinksOrScripts(container);
  });
});

describe("trace list on a phone", () => {
  it("renders one stacked list (not a sideways table) with the same links", async () => {
    const mm = vi.fn((q: string) => ({ matches: q.includes("max-width"), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    vi.stubGlobal("matchMedia", mm);
    Object.defineProperty(window, "matchMedia", { value: mm, configurable: true });
    try {
      const { container } = render(<TraceTable traces={[summary({ input_preview: "How do I reset?" })]} />);
      await act(async () => {});
      expect(container.querySelector("table")).toBeNull();
      expect(screen.getByRole("list", { name: "Traces" })).toBeTruthy();
      expect(screen.getAllByText("How do I reset?")).toHaveLength(1);
      expect(container.querySelector(`a[href="/runs/${"a".repeat(32)}"]`)).not.toBeNull();
    } finally {
      vi.unstubAllGlobals();
      Object.defineProperty(window, "matchMedia", { value: undefined, configurable: true });
    }
  });
});

describe("raw trace", () => {
  it("renders only when opened, as text, capped", () => {
    const big = guarded("withheld");
    big.spans[0] = { ...big.spans[0], input_preview: "x".repeat(RAW_LIMIT + 10) };
    const { container } = render(<RawTrace detail={big} />);
    expect(container.querySelector("pre")).toBeNull();
    act(() => { fireEvent.click(screen.getByRole("button", { name: /Raw trace/ })); });
    expect(container.querySelector("pre")!.textContent!.length).toBe(RAW_LIMIT);
    expect(container.textContent).toMatch(/more are not shown/);
    noLinksOrScripts(container);
  });
});
