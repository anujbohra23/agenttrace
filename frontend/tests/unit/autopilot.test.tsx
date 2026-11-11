import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { DecisionBadge, DiffChips, ParetoChart, StageStepper } from "@/components/autopilot";
import type { AutopilotEvent, AutopilotJob, Pareto } from "@/lib/api";

const job = (over: Partial<AutopilotJob>): AutopilotJob => ({
  job_id: "j", agent_id: "research_agent", status: "RUNNING", stage: "run_regression_search", goal: "fix_failure",
  source_trace_id: "t", source_execution_id: "e", target_case_key: "multi-09", decision: null, allowed_dimensions: ["prompt"],
  budget: {}, budget_used: {}, policy: {}, use_llm: true, baseline_version_id: null, optimizer_trace_id: null, family: "synthesis",
  review: null, error_message: null, created_at: "", started_at: null, finished_at: null, question: "q", ...over,
});
const ev = (stage: string, kind: string, id: number): AutopilotEvent => ({ id, stage, kind, message: "", data: {}, created_at: "" });

describe("Autopilot components", () => {
  it("DiffChips shows exact from/to values", () => {
    render(<DiffChips diff={{ synthesis_instructions: { from: [], to: ["enumerate_specifics"] }, top_k: { from: 5, to: 10 } }} />);
    expect(screen.getByText("enumerate_specifics")).toBeTruthy();
    expect(screen.getByText("none")).toBeTruthy();
    expect(screen.getByText("10")).toBeTruthy();
  });

  it("DecisionBadge never shows an inconclusive result as a recommendation", () => {
    render(<><DecisionBadge decision="INCONCLUSIVE" /><DecisionBadge decision="NEEDS_MORE_EVIDENCE" /></>);
    expect(screen.queryByText("Recommend")).toBeNull();
    expect(screen.getByText("Inconclusive")).toBeTruthy();
  });

  it("StageStepper derives progress only from persisted events", () => {
    const events = [ev("load_target", "stage_started", 1), ev("load_target", "stage_completed", 2),
      ev("reconstruct_evidence", "stage_started", 3), ev("reconstruct_evidence", "stage_completed", 4),
      ev("run_regression_search", "stage_started", 5)];
    render(<StageStepper job={job({})} events={events} />);
    expect(screen.getByText("Evidence reconstruction")).toBeTruthy();
    // a finished job that stopped early marks unreached stages as skipped
    render(<StageStepper job={job({ status: "COMPLETED", stage: "await_human_review" })} events={events.slice(0, 4)} />);
    expect(screen.getAllByText(/skipped/).length).toBeGreaterThan(0);
  });

  it("ParetoChart refuses to draw without enough measured points", () => {
    const p: Pareto = { objectives: [], nondominated: ["a"], missing_metrics: {}, latency_basis: "end_to_end",
      points: { a: { cases: 3, completed: 3, success_rate: 1, citation_validity: 1, latency_p50_ms: null, latency_p95_ms: null, tokens_mean: null, ndcg5: null } },
      labels: { a: { name: "Baseline", role: "baseline" } } };
    render(<ParetoChart pareto={p} />);
    expect(screen.getByText(/Not enough candidates/)).toBeTruthy();
  });
});
