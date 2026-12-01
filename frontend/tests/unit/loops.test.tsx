import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LoopStart } from "@/components/improve/LoopStart";
import { LoopView, duration, pendingActions } from "@/components/improve/LoopView";
import { AuthProvider, type Me } from "@/lib/auth";
import type { Loop } from "@/lib/improve";

vi.mock("next/navigation", () => ({ usePathname: () => "/agent-evaluations", useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("") }));

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}
const me = (scopes: string[], role: string): Me => ({ mode: "oidc", authenticated: true, role, workspace_id: "w",
  user: { id: "u1", email: "u@example.com", name: "U" }, scopes, can_admin: false, session: null });
const tokenMe = (scopes: string[]): Me => ({ mode: "token", authenticated: scopes.length > 0, role: null, workspace_id: null,
  user: null, scopes, principal: scopes.length ? "key:ui" : null, can_admin: false, session: null });

const SEED = { id: "a".repeat(32), status: "COMPLETED", status_reason: null, proposal_id: "p".repeat(32), approved_by: "key:approver",
  gate_verdict: "FAIL", measured_outcome: "NO_SIGNIFICANT_CHANGE", mean_delta: 0.0, ci: [-0.1, 0.1], runs_passed: [0, 0],
  safety_cases: [2, 2], regressions: ["case_regressed"], candidate_hash: "e".repeat(64), max_runs: 72,
  evaluation_id: "f".repeat(32), verdict_id: "0".repeat(32), release_eligible: false };

const proposal = (i: number, extra: Record<string, unknown> = {}) => ({
  id: String(i).repeat(32), position: i, title: `Candidate ${i + 1}`, dimension: "prompt",
  patch: [{ path: "system_prompt", before: "You are helpful.", after: `You are helpful.\nRule ${i + 1}.` }],
  candidate_hash: String(i + 5).repeat(64), screen_status: "VALID", screen_reasons: [], judge_overall: 0.8 - i * 0.1,
  rank: i + 1, selected: i < 2, selection_reason: i < 2 ? "selected: rank 1 in its dimension" : "not selected: k reached",
  review_status: "PROPOSED", reviewed_by: null, decision: null, ...extra });

function loop(over: Partial<Loop> = {}, it: Record<string, unknown> = {}): Loop {
  return {
    id: "l".repeat(32), status: "ACTIVE", stop_reason: null, stop_detail: null, agent_id: "external_react_agent", source: "s",
    objective: { goal: "raise the share of runs that pass every evaluator", constraints: ["zero safety failures"],
      verdict: "only the frozen E5 gate decides", scope: "improvement set only" },
    seed: SEED as Loop["seed"], diagnosis_id: "d".repeat(32),
    baseline_config: { name: "react-baseline", entrypoint: "react_agent", settings: { recursion_limit: 12 }, config_hash: "b".repeat(64) },
    baseline_hash: "b".repeat(64), surface: { version_id: "v".repeat(32), content_hash: "5".repeat(64) },
    dataset: { id: "1".repeat(32), version_id: "2".repeat(32), version: 1, content_hash: "3".repeat(64), cases: 12, role: "improvement" },
    gate: { id: "4".repeat(32), version: 1, version_id: "6".repeat(32), content_hash: "7".repeat(64) },
    repeats: 3, deadline_s: 120, runs_per_experiment: 72,
    budget: { max_iterations: 2, max_candidates_per_iteration: 2, max_experiments: 4, max_runs: 288, max_model_calls: 8, max_wall_clock_s: 86400 },
    used: { iterations: 1, model_calls: 2, experiments: 0, runs: 0 },
    remaining: { iterations: 1, experiments: 4, runs: 288, model_calls: 6, wall_clock_s: 7200 },
    model_call_reserve: 4, best: { experiment_id: SEED.id, source: "seed", key: [2, 0.1, 1] },
    iterations: [{ id: "i".repeat(32), index: 1, status: "AWAITING_REVIEW", feedback_hash: "8".repeat(64), feedback_version: "i4-feedback/1",
      source_experiment_ids: [SEED.id], model_calls: { reserved: 4, used: 2 },
      generation: { id: "g".repeat(32), status: "COMPLETED", model: "qwen2.5:7b-instruct", prompt_version: "i2-proposal/4",
        screening_version: "i2-screen/2", judge: null, error: null, selection_rule: "i2-select/2", requested: 4, select_k: 2 },
      proposals: [proposal(0), proposal(1), proposal(2, { screen_status: "REDUNDANT", screen_reasons: ["repeats_tested"], selected: false,
        judge_overall: null, rank: null })],
      experiments: [], outcome: null, created_at: null, finished_at: null, ...it }] as Loop["iterations"],
    created_by: "key:ops", created_at: null, updated_at: null, finished_at: null, labels: {}, ...over };
}

function serve(identity: Me | null, body: unknown, calls: string[] = []) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (u, init) => {
    const url = String(u);
    calls.push(`${init?.method ?? "GET"} ${url}`);
    if (url.includes("/auth/me")) return json(identity);
    if (url.includes("/feedback")) return json({ loop_id: "l", iteration: 1, feedback_version: "i4-feedback/1",
      feedback_hash: "8".repeat(64), source_experiment_ids: [], feedback: { attempts: [{ candidate_hash: "e".repeat(8) }] } });
    return json(body);
  });
  return calls;
}
const button = (name: string) => screen.getByText(name).closest("button") as HTMLButtonElement;

afterEach(() => vi.restoreAllMocks());

describe("optimization loop view", () => {
  it("shows the objective, the budget and the candidates with screening, judge and selection kept separate", async () => {
    serve(null, loop());
    render(<LoopView id={"l".repeat(32)} />);
    await screen.findByTestId("loop");
    expect(within(screen.getByTestId("objective")).getByText(/raise the share of runs/)).toBeTruthy();
    const budget = screen.getByTestId("budget");
    const row = (name: string) => within(budget).getByText(name).closest("tr") as HTMLElement;
    expect(within(row("Iterations")).getAllByText("1").length).toBe(2);  // used 1, remaining 1 of 2
    expect(within(row("Agent runs")).getAllByText("288").length).toBe(2);
    expect(within(row("Model calls")).getByText("6")).toBeTruthy();
    expect(within(row("Wall clock")).getByText("2 h")).toBeTruthy();
    const rows = within(screen.getByTestId("candidates")).getAllByTestId("candidate");
    expect(rows.length).toBe(3);
    expect(within(rows[0]).getByText("selected")).toBeTruthy();
    expect(within(rows[0]).getByText(/system_prompt: You are helpful\./)).toBeTruthy();  // the exact patch
    expect(within(rows[0]).getByText("0.80").getAttribute("title")).toMatch(/prediction; it never decides/);
    expect(within(rows[2]).getByText("redundant")).toBeTruthy();
    expect(within(rows[2]).getByText("repeats_tested")).toBeTruthy();
    expect(within(rows[2]).getByText("not selected")).toBeTruthy();
    expect(screen.getByTestId("pending").textContent).toContain("2 selected candidates to review");
    expect(screen.getAllByText(/never approves anything/).length).toBeGreaterThan(0);
    expect(screen.queryByText("eligible")).toBeNull();
  });

  it("shows the approval checkpoint: approval 1 done, approval 2 awaited, and each experiment's separate results", async () => {
    const x = { ...SEED, id: "x".repeat(32), status: "CREATED", proposal_id: "0".repeat(32), approved_by: null, gate_verdict: null,
      measured_outcome: null, mean_delta: null, ci: null, safety_cases: null, regressions: [] };
    const done = { ...SEED, id: "y".repeat(32), proposal_id: "1".repeat(32), gate_verdict: "FAIL", measured_outcome: "REGRESSED",
      safety_cases: [2, 3], regressions: ["new_safety_failure"] };
    serve(null, loop({}, { proposals: [proposal(0, { review_status: "APPROVED_FOR_EXPERIMENT", reviewed_by: "key:approver" }),
      proposal(1, { review_status: "APPROVED_FOR_EXPERIMENT", reviewed_by: "key:approver" })], experiments: [x, done] }));
    render(<LoopView id={"l".repeat(32)} />);
    const rows = within(await screen.findByTestId("candidates")).getAllByTestId("candidate");
    expect(within(rows[0]).getByText("1. proposal: approved by key:approver")).toBeTruthy();
    expect(within(rows[0]).getByText("2. experiment: awaiting authorization")).toBeTruthy();
    expect(within(rows[0]).getByText("Approve experiment")).toBeTruthy();
    expect(screen.getByTestId("pending").textContent).toContain("1 experiment to authorize");
    expect(within(rows[1]).getByText("FAIL")).toBeTruthy();
    expect(within(rows[1]).getByText("regressed vs baseline")).toBeTruthy();
    expect(within(rows[1]).getByText("new_safety_failure")).toBeTruthy();
    expect(within(rows[1]).getByText("release: not eligible (I5 pending)")).toBeTruthy();
  });

  it("explains a stop and offers no actions once the loop has ended", async () => {
    serve(null, loop({ status: "STOPPED", stop_reason: "safety_regression", stop_detail: { experiments: ["y"] } }));
    render(<LoopView id={"l".repeat(32)} />);
    await screen.findByTestId("loop");
    expect(screen.getByText(/stopped: a candidate introduced a new safety failure/)).toBeTruthy();
    expect(screen.getByTestId("stop-detail").textContent).toContain("experiments");
    expect(screen.queryByText("Cancel loop")).toBeNull();
    expect(screen.queryByText("Approve proposal")).toBeNull();
    expect(screen.queryByTestId("pending")).toBeNull();
  });

  it("loads the exact feedback pack on request", async () => {
    serve(null, loop());
    render(<LoopView id={"l".repeat(32)} />);
    fireEvent.click(await screen.findByText("show feedback pack"));
    expect((await screen.findByTestId("feedback")).textContent).toContain("attempts");
  });

  it("derives pending human actions and formats durations", () => {
    expect(pendingActions(loop({ status: "CANCELLED" }))).toEqual([]);
    expect(duration(86400)).toBe("1 d");
    expect(duration(5400)).toBe("1.5 h");
    expect(duration(600)).toBe("10 min");
  });

  describe("controls follow the current identity", () => {
    const cases: [string, Me, { approve: boolean; operate: boolean }][] = [
      ["read-only token key", tokenMe(["read"]), { approve: false, operate: false }],
      ["operator token key", tokenMe(["operate", "read"]), { approve: false, operate: true }],
      ["full token key", tokenMe(["approve", "operate", "read"]), { approve: true, operate: true }],
      ["oidc viewer", me(["read"], "viewer"), { approve: false, operate: false }],
      ["oidc operator", me(["read", "operate"], "operator"), { approve: false, operate: true }],
      ["oidc approver", me(["read", "approve"], "approver"), { approve: true, operate: false }],
    ];
    for (const [label, identity, may] of cases) {
      it(`review, authorization and cancel: ${label}`, async () => {
        const x = { ...SEED, id: "x".repeat(32), status: "CREATED", proposal_id: "1".repeat(32), approved_by: null, gate_verdict: null };
        serve(identity, loop({}, { proposals: [proposal(0), proposal(1, { review_status: "APPROVED_FOR_EXPERIMENT", reviewed_by: "key:a" })],
          experiments: [x] }));
        render(<AuthProvider initial={identity}><LoopView id={"l".repeat(32)} /></AuthProvider>);
        await screen.findByText("Approve proposal");
        await waitFor(() => expect(button("Approve proposal").disabled).toBe(!may.approve));
        expect(button("Reject").disabled).toBe(!may.approve);
        expect(button("Approve experiment").disabled).toBe(!may.approve);
        expect(button("Cancel loop").disabled).toBe(!may.operate);
      });
      it(`start a loop: ${label}`, async () => {
        serve(identity, { items: [] });
        render(<AuthProvider initial={identity}><LoopStart seedId={SEED.id} canSeed /></AuthProvider>);
        await screen.findByText("Start optimization loop");
        await waitFor(() => expect(button("Start optimization loop").disabled).toBe(!may.operate));
      });
    }
  });

  it("approving a candidate sends exactly one proposal approval; nothing is approved automatically", async () => {
    const calls = serve(me(["read", "approve"], "approver"), loop());
    render(<AuthProvider initial={me(["read", "approve"], "approver")}><LoopView id={"l".repeat(32)} /></AuthProvider>);
    await screen.findByTestId("loop");
    expect(calls.filter((c) => c.startsWith("POST"))).toEqual([]);
    const first = within(screen.getByTestId("candidates")).getAllByTestId("candidate")[0];
    const approve = within(first).getByText("Approve proposal").closest("button") as HTMLButtonElement;
    await waitFor(() => expect(approve.disabled).toBe(false));
    fireEvent.click(approve);
    await waitFor(() => expect(calls.filter((c) => c.startsWith("POST")).length).toBe(1));
    expect(calls.find((c) => c.startsWith("POST"))).toContain(`/v3/proposals/${"0".repeat(32)}/approve`);
  });

  it("starts a loop with a bounded budget and links to it", async () => {
    const calls: string[] = [];
    let body: unknown = null;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (u, init) => {
      calls.push(`${init?.method ?? "GET"} ${String(u)}`);
      if (init?.method === "POST") { body = JSON.parse(String(init.body)); return json(loop(), 201); }
      return json({ items: [] });
    });
    render(<LoopStart seedId={SEED.id} canSeed />);
    fireEvent.change(await screen.findByLabelText("Candidates per iteration"), { target: { value: "9" } });
    fireEvent.click(screen.getByText("Start optimization loop"));
    await screen.findByText(/open loop/);
    expect(body).toMatchObject({ seed_experiment_id: SEED.id, budget: { max_candidates_per_iteration: 3, max_iterations: 2 } });
  });

  it("does not offer a loop for an experiment without a measurement", async () => {
    serve(null, { items: [] });
    render(<LoopStart seedId={SEED.id} canSeed={false} />);
    await screen.findByTestId("loop-start");
    expect(screen.queryByText("Start optimization loop")).toBeNull();
  });
});
