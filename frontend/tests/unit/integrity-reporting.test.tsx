// M1 PR 4: the runs table reports tool executions (not tool spans) and flags incomplete telemetry.
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import TraceTable from "@/components/TraceTable";
import { ReportedMetricBadge } from "@/components/v3/CausalEvents";
import type { TraceSummary } from "@/lib/api";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

function trace(over: Partial<TraceSummary>): TraceSummary {
  return {
    trace_id: "a".repeat(32), execution_id: null, agent_id: "external_react_agent", agent_version: "1", name: "react",
    status: "COMPLETED", started_at: new Date().toISOString(), ended_at: null, duration_ms: 1200, model_name: null,
    model_provider: null, input_preview: "q", output_preview: null, error_category: null, error_message: null,
    span_count: 17, llm_call_count: 3, tool_call_count: 4, error_span_count: 4, input_tokens: null, output_tokens: null,
    cost_usd: null, synthetic_fault: null, experiment_id: null, eval_run_id: null, retrieval_strategy: null, evaluation: null,
    ...over,
  };
}

describe("TraceTable tool executions and telemetry", () => {
  it("shows top-level executions, with tool spans only in the tooltip", () => {
    render(<TraceTable traces={[trace({ tool_execution_count: 2, failed_tool_execution_count: 2, nested_tool_call_count: 2 })]} />);
    const cell = screen.getByTitle("4 tool span(s)");
    expect(cell.textContent).toBe("2");
    expect(screen.getByText("Tool runs")).toBeTruthy();
    expect(screen.getByText("4 error spans")).toBeTruthy(); // spans are labelled as spans, not "issues"
  });

  it("falls back to the span count for payloads without execution fields", () => {
    render(<TraceTable traces={[trace({ tool_execution_count: undefined, error_span_count: 0 })]} />);
    expect(screen.getByTitle("4 tool span(s)").textContent).toBe("4");
  });

  it("flags incomplete telemetry and never flags complete or unknown telemetry", () => {
    const { rerender } = render(<TraceTable traces={[trace({ telemetry_status: "incomplete", error_span_count: 0 })]} />);
    expect(screen.getByText("telemetry incomplete")).toBeTruthy();
    for (const s of ["complete", null]) {
      rerender(<TraceTable traces={[trace({ telemetry_status: s, error_span_count: 0 })]} />);
      expect(screen.queryByText("telemetry incomplete")).toBeNull();
    }
  });
});

describe("agent-reported evaluations", () => {
  const m = { id: "m1", span_id: null, name: "task_passed", kind: "evaluation", value: 1, unit: null, passed: true,
    details: {}, recorded_at: "" } as unknown as Parameters<typeof ReportedMetricBadge>[0]["m"];
  it("never shows a reported pass on an incomplete trace as a pass", () => {
    render(<ReportedMetricBadge m={m} telemetryStatus="incomplete" />);
    const el = screen.getByText(/task_passed/);
    expect(el.textContent).toContain("(not scorable)");
    expect(el.getAttribute("title")).toMatch(/incomplete telemetry/);
  });
  it("shows a reported pass on a complete trace normally, and a reported failure as a failure", () => {
    const { rerender } = render(<ReportedMetricBadge m={m} telemetryStatus="complete" />);
    expect(screen.getByText(/task_passed/).textContent).not.toContain("not scorable");
    rerender(<ReportedMetricBadge m={{ ...m, passed: false }} telemetryStatus="incomplete" />);
    expect(screen.getByText(/task_passed/).textContent).toContain("✗");
  });
});
