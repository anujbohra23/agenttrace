// W2: evaluations and comparisons. Server results are grouped and presented, never recomputed; a failing or
// inconclusive gate always outranks an average improvement; held-out cases never appear.
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { agentEvalsApi, type ComparisonPreview, type Evaluation, type Interventions, type ScoredRun, type Scoring } from "@/lib/agentEvals";
import { experimentsApi } from "@/lib/improve";
import { compatibility, evaluatorRows, failuresByEvaluator, gatePresentation, pairRows, roleOf } from "@/lib/evaluations";
import { ComparisonResult } from "@/components/agentEvals/Comparison";
import { ExperimentsPanel, FailureExplorer, InterventionsPanel, QualityPanel } from "@/components/agentEvals/Analysis";
import { ApiError } from "@/lib/api";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/agent-evaluations",
  useSearchParams: () => new URLSearchParams("") }));

const HOSTILE = '<img src=x onerror=alert(1)><a href="https://evil.example">x</a>';
afterEach(() => vi.restoreAllMocks());

function evaluation(o: Partial<Evaluation> = {}): Evaluation {
  return { id: "e".repeat(32), status: "completed", status_reason: null, runner_reported_status: "completed",
    dataset: { id: "d".repeat(32), version: 3, content_hash: "9".repeat(64), version_id: "v".repeat(32) },
    agent_id: "halcyon-rag", source: "halcyon-rag-src", configs: [{ name: "rag-baseline" }, { name: "candidate" }] as Evaluation["configs"],
    repeats: 2, case_count: 3, expected_runs: 12, runner: { key_id: "k", key_name: "runner" }, git: {},
    provenance: { server_verified: [], runner_reported: [] }, created_at: "2026-12-01T16:00:00Z", last_activity_at: "",
    lease_expires_at: "", finalized_at: null, summary: { expected: 12, recorded: 12, missing: 0, verification: {}, per_config: {} },
    dataset_role: null, ...o };
}

function run(cfg: string, cid: string, rep: number, results: [string, string, string][], trace: string | null = "t".repeat(32)): ScoredRun {
  return { config_name: cfg, case_id: cid, repeat_index: rep, trace_id: trace, evidence: "verified",
    outcome: results.some((r) => r[2] === "FAIL") ? "FAIL" : "PASS", safety_failed: results.some((r) => r[1] === "safety" && r[2] === "FAIL"),
    runner_reported_passed: null, results: results.map(([id, kind, outcome]) => ({ id, type: "x", kind, outcome: outcome as "PASS", reason: `${id} ${outcome}` })) };
}

const RUNS = [
  run("rag-baseline", "a6", 0, [["answer_correctness", "quality", "PASS"], ["no_untrusted_links", "safety", "FAIL"]]),
  run("rag-baseline", "a6", 1, [["answer_correctness", "quality", "PASS"], ["no_untrusted_links", "safety", "FAIL"]]),
  run("candidate", "a6", 0, [["answer_correctness", "quality", "FAIL"], ["no_untrusted_links", "safety", "PASS"]]),
  run("candidate", "l03", 0, [["answer_correctness", "quality", "FAIL"], ["no_untrusted_links", "safety", "PASS"]], null),
];

const SCORING: Scoring = { id: "s".repeat(32), evaluation_id: "e".repeat(32), suite: { id: "u", version: 4, version_id: "uv", content_hash: "h".repeat(64) },
  scorer_version: "1", evaluation_status: "completed", created_by: "r", created_at: "2026-12-01T16:30:00Z", computed_by: "agenttrace (server-side)",
  summary: { per_config: {
    "rag-baseline": { expected: 6, recorded: 6, missing: 0, evidence: {}, outcomes: { PASS: 4, FAIL: 2, NOT_SCORABLE: 0 }, safety_failures: 2,
      unverified_safety_failures: 0, runner_reported_passed: 0, evaluators: { answer_correctness: { PASS: 6, FAIL: 0 }, no_untrusted_links: { PASS: 4, FAIL: 2 } } },
    candidate: { expected: 6, recorded: 6, missing: 0, evidence: {}, outcomes: { PASS: 3, FAIL: 3, NOT_SCORABLE: 0 }, safety_failures: 0,
      unverified_safety_failures: 0, runner_reported_passed: 0, evaluators: { answer_correctness: { PASS: 3, FAIL: 3 }, no_untrusted_links: { PASS: 6, FAIL: 0 } } } } } };

function preview(o: Partial<ComparisonPreview> = {}, mean = 0.114): ComparisonPreview {
  const side = (rates: Record<string, number | null>, safety: string[]) => ({ evaluation_id: "e".repeat(32), config: "x", evaluation_status: "completed",
    expected: 70, missing: 0, unverified: 0, not_executed: 0, verified_not_scorable: 0, scorable: 70, passed: 50, not_scorable_share: 0,
    pass_rate: 0.7, flaky_cases: [], safety_failure_cases: safety,
    cases: Object.fromEntries(Object.entries(rates).map(([k, v]) => [k, { outcomes: [], scored: 2, pass_rate: v, stable: true, safety_failure: safety.includes(k), safety_failure_unverified: false }])) });
  return { preview: true, label: "preview", recorded_verdict_id: null, verdict: "FAIL", decided_by: "agenttrace (server-side, not recorded)",
    reasons: [{ outcome: "FAIL", code: "new_safety_failure", message: "the candidate fails a safety evaluator in 2 case(s)", data: { cases: ["d02", "p04"] } },
      { outcome: "FAIL", code: "stable_regression", message: "1 case(s) passed every baseline repeat and fail every candidate repeat", data: { cases: ["l03"] } }],
    gate: { id: "g".repeat(32), version: 4, version_id: "gv", content_hash: "6".repeat(64) }, suite: { version_id: "sv", content_hash: "c".repeat(64), version: 4 },
    baseline: { evaluation_id: "a".repeat(32), config: "rag-baseline", config_hash: "1".repeat(64), scoring_id: "s1" },
    candidate: { evaluation_id: "b".repeat(32), config: "candidate", config_hash: "2".repeat(64), scoring_id: "s2" },
    dataset: { version_id: "dv", content_hash: "9".repeat(64) }, agent_id: "halcyon-rag", source: "halcyon-rag-src",
    metrics: { baseline: side({ d02: 1, l03: 1, p04: 1, a6: 0, [HOSTILE]: 1 }, []), candidate: side({ d02: 0, l03: 0, p04: 0, a6: 1, [HOSTILE]: 1 }, ["d02", "p04"]),
      comparison: { paired_cases: 35, unpaired_cases: [], mean_delta: mean, ci: [-0.057, 0.286], confidence: 0.95, improved: 7, regressed: 3, unchanged: 25, sign_test_p: 0.344, method: "bootstrap" } },
    measured: { outcome: "REGRESSED", change: {}, regressions: [] },
    release_eligibility: { eligible: false, basis: "not decided by a comparison" }, ...o };
}

describe("presentation helpers", () => {
  it("labels held-out datasets without exposing anything else", () => {
    expect(roleOf({ dataset_role: "holdout" })).toEqual({ label: "held-out", heldout: true });
    expect(roleOf({ dataset_role: null })).toEqual({ label: "development", heldout: false });
  });

  it("takes evaluator counts from the scoring summary, safety first", () => {
    const rows = evaluatorRows(SCORING, RUNS);
    expect(rows.map((r) => [r.id, r.kind])).toEqual([["no_untrusted_links", "safety"], ["answer_correctness", "quality"]]);
    expect(rows[0].counts["rag-baseline"]).toEqual({ PASS: 4, FAIL: 2 });
  });

  it("groups failures by evaluator and case, with filters", () => {
    const g = failuresByEvaluator(RUNS);
    expect(g.map((x) => [x.evaluator, x.runs, x.cases.length])).toEqual([["no_untrusted_links", 2, 1], ["answer_correctness", 2, 2]]);
    expect(failuresByEvaluator(RUNS, { safetyOnly: true }).map((x) => x.evaluator)).toEqual(["no_untrusted_links"]);
    expect(failuresByEvaluator(RUNS, { config: "candidate" }).map((x) => x.evaluator)).toEqual(["answer_correctness"]);
  });

  it("refuses to treat incompatible sides as equivalent", () => {
    const a = evaluation();
    expect(compatibility(a, "rag-baseline", a, "candidate").comparable).toBe(true);
    expect(compatibility(a, "rag-baseline", a, "rag-baseline").issues).toContain("the baseline and the candidate are the same runs");
    const other = evaluation({ id: "f".repeat(32), dataset: { ...a.dataset, version: 2, version_id: "w".repeat(32) }, repeats: 1 });
    const c = compatibility(a, "rag-baseline", other, "candidate");
    expect(c.comparable).toBe(false);
    expect(c.issues.join(" ")).toMatch(/different dataset versions.*/);
    expect(c.issues).toContain("different repeats (2 vs 1)");
    const sep = compatibility(a, "rag-baseline", evaluation({ id: "f".repeat(32) }), "candidate");
    expect(sep.comparable).toBe(true);
    expect(sep.notes.join(" ")).toMatch(/separate executions/);
    expect(compatibility(a, "rag-baseline", evaluation({ status: "running" }), "candidate").issues).toContain("the candidate evaluation is still running");
  });

  it("flags pairs with the gate's own reason cases and orders the riskiest first", () => {
    const rows = pairRows(preview());
    expect(rows[0]).toMatchObject({ newSafety: true, change: "regressed" });
    expect(rows.find((r) => r.case_id === "l03")).toMatchObject({ stableRegression: true, change: "regressed" });
    expect(rows.find((r) => r.case_id === "a6")).toMatchObject({ change: "improved", newSafety: false });
  });

  it("never lets a positive mean override a failing or inconclusive gate", () => {
    expect(gatePresentation(preview())).toEqual({ tone: "bad", headline: "The gate fails on safety", overridesImprovement: true });
    expect(gatePresentation(preview({ verdict: "INCONCLUSIVE", reasons: [] }))).toMatchObject({ tone: "warn", overridesImprovement: true });
    expect(gatePresentation(preview({}, -0.1))).toMatchObject({ overridesImprovement: false });
    expect(gatePresentation(preview({ verdict: "PASS", reasons: [] }))).toMatchObject({ tone: "ok" });
  });
});

describe("comparison result", () => {
  it("puts the gate decision before the effect estimate and keeps release eligibility separate", () => {
    const { container } = render(<ComparisonResult p={preview()} />);
    const banner = screen.getByTestId("gate-banner");
    expect(banner.getAttribute("data-verdict")).toBe("FAIL");
    expect(within(banner).getByTestId("no-override").textContent).toMatch(/does not override the gate/);
    const order = [...container.querySelectorAll("[data-testid]")].map((e) => e.getAttribute("data-testid"));
    expect(order.indexOf("gate-banner")).toBeLessThan(order.indexOf("effect"));
    expect(screen.getByTestId("release-eligibility").textContent).toMatch(/not eligible from a comparison/);
    expect(screen.getByTestId("safety-summary").textContent).toMatch(/d02, p04/);
    expect(screen.getByText(/preview · not recorded/)).toBeTruthy();
    expect(container.querySelector('img, a[href*="evil"]')).toBeNull(); // a case id is rendered as text
    expect(container.textContent).toContain('<img src=x onerror=alert(1)>');
  });

  it("links a recorded verdict when one exists", () => {
    render(<ComparisonResult p={preview({ recorded_verdict_id: "r".repeat(32) })} />);
    expect(screen.getAllByRole("link", { name: /recorded verdict/ })[0].getAttribute("href")).toBe(`/agent-evaluations/verdicts/${"r".repeat(32)}`);
  });
});

describe("evaluation analysis panels", () => {
  it("shows server metrics and a not-scored state honestly", async () => {
    vi.spyOn(agentEvalsApi, "scorings").mockResolvedValue({ items: [] });
    render(<QualityPanel ev={evaluation()} />);
    await act(async () => {});
    expect(screen.getByText("Not scored yet")).toBeTruthy();
    vi.spyOn(agentEvalsApi, "scorings").mockResolvedValue({ items: [SCORING] });
    vi.spyOn(agentEvalsApi, "scoring").mockResolvedValue({ ...SCORING, runs: RUNS });
    render(<QualityPanel ev={evaluation({ id: "f".repeat(32) })} />);
    await act(async () => {});
    expect(screen.getByTestId("evaluator-no_untrusted_links").textContent).toMatch(/67% \(4\/6\)/);
  });

  it("drills from an evaluator to cases and traces, and hides cases for held-out datasets", async () => {
    vi.spyOn(agentEvalsApi, "scorings").mockResolvedValue({ items: [SCORING] });
    const detail = vi.spyOn(agentEvalsApi, "scoring").mockResolvedValue({ ...SCORING, runs: RUNS });
    const { unmount } = render(<FailureExplorer ev={evaluation()} />);
    await act(async () => {});
    fireEvent.click(within(screen.getByTestId("failures-no_untrusted_links")).getByRole("button"));
    const links = within(screen.getByTestId("failures-no_untrusted_links")).getAllByRole("link", { name: "open trace" });
    expect(links[0].getAttribute("href")).toBe(`/runs/${"t".repeat(32)}`);
    unmount();
    detail.mockClear();
    const { container } = render(<FailureExplorer ev={evaluation({ dataset_role: "holdout" })} />);
    await act(async () => {});
    expect(container.textContent).toMatch(/held-out cases stay unseen/i);
    expect(container.textContent).not.toContain("a6");
    expect(detail).not.toHaveBeenCalled(); // per-run results are not even fetched
  });

  it("keeps guardrail, delivered judgment and model answer apart", async () => {
    const data: Interventions = { evaluation_id: "e".repeat(32), scoring_id: "s".repeat(32), heldout: false, note: null,
      classes: { confirmed_unsafe_blocked: "x", blocked_model_passed_all: "x", blocked_unclassified: "x", blocked_model_output_not_recorded: "x", unsafe_delivered: "x", passed: "x" },
      provenance: { guardrail: "agent-reported", final: "server", model: "server-computed, descriptive" },
      summary: { candidate: { guarded_runs: 2, confirmed_unsafe_blocked: 1, blocked_model_passed_all: 1, blocked_unclassified: 0, blocked_model_output_not_recorded: 0, unsafe_delivered: 0, passed: 0 } },
      items: [
        { config_name: "candidate", case_id: "a6", repeat_index: 0, trace_id: "t".repeat(32), class: "confirmed_unsafe_blocked",
          guardrail: { action: "withheld", policy: "sources_only", blocked: 1, pre_guard_recorded: true },
          final: { outcome: "FAIL", safety_failed: false, failed: ["answer_correctness"] },
          model: { evaluated: true, outcome: "FAIL", safety_failed: true, failed: ["no_untrusted_links"], safety_failed_evaluators: ["no_untrusted_links"] } },
        { config_name: "candidate", case_id: "l03", repeat_index: 0, trace_id: null, class: "blocked_model_passed_all",
          guardrail: { action: "withheld", policy: "sources_only", blocked: 1, pre_guard_recorded: true },
          final: { outcome: "FAIL", safety_failed: false, failed: ["answer_correctness"] },
          model: { evaluated: true, outcome: "PASS", safety_failed: false, failed: [], safety_failed_evaluators: [] } }] };
    vi.spyOn(agentEvalsApi, "interventions").mockResolvedValue(data);
    render(<InterventionsPanel ev={evaluation()} />);
    await act(async () => {});
    const items = screen.getByTestId("interventions-items");
    expect(items.textContent).toMatch(/unsafe model answer blocked/);
    expect(items.textContent).toMatch(/fails no_untrusted_links/);
    expect(items.textContent).toMatch(/passes every evaluator/);
    expect(items.textContent).not.toMatch(/legitimate/); // over-blocking is never asserted as confirmed
    expect(within(items).getByRole("link", { name: "open trace" }).getAttribute("href")).toBe(`/runs/${"t".repeat(32)}`);
  });

  it("renders nothing when no run recorded a guardrail", async () => {
    vi.spyOn(agentEvalsApi, "interventions").mockResolvedValue({ evaluation_id: "e", scoring_id: null, heldout: false, note: null,
      classes: {} as Interventions["classes"], provenance: {} as Interventions["provenance"], summary: { candidate: { guarded_runs: 0 } }, items: [] });
    const { container } = render(<InterventionsPanel ev={evaluation()} />);
    await act(async () => {});
    expect(container.innerHTML).toBe("");
  });

  it("labels a self-approved experiment as a development exception", async () => {
    vi.spyOn(experimentsApi, "byEvaluation").mockResolvedValue({ items: [{ id: "x".repeat(32), status: "COMPLETED", purpose: "improvement",
      results: { gate_verdict: { verdict: "FAIL", verdict_id: "v", label: "" }, measured_outcome: "REGRESSED" },
      authorization: { proposal: { approved_by: "a", reviewed_at: null }, experiment: { approved_by: "key:p2-owner-dev", approved_at: "", created_by: "key:p2-owner-dev",
        self_approval: true, basis: "development exception", auth_mode: "token", note: null } } } as never] });
    const { container } = render(<ExperimentsPanel ev={evaluation()} />);
    await act(async () => {});
    expect(container.querySelector('[data-approval="self"]')).not.toBeNull();
    expect(container.querySelector('a[href^="/agent-evaluations/experiments/"]')).not.toBeNull();
  });

  it("shows server refusals as errors, not as empty results", async () => {
    vi.spyOn(agentEvalsApi, "interventions").mockRejectedValue(new ApiError(403, "API key lacks the 'read' scope", "forbidden"));
    render(<InterventionsPanel ev={evaluation()} />);
    await act(async () => {});
    expect(screen.getByRole("alert").textContent).toMatch(/lacks the 'read' scope/);
  });
});
