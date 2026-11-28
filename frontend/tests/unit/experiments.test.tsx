import { render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ExperimentView } from "@/components/improve/ExperimentView";
import { GenerationView } from "@/components/improve/GenerationView";
import { AuthProvider, type Me } from "@/lib/auth";

vi.mock("next/navigation", () => ({ usePathname: () => "/agent-evaluations", useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("") }));

const side = (passed: number, safetyRuns: number, extra: Record<string, unknown> = {}) => ({
  config: "x", pass_rate: passed / 4, runs_passed: passed, runs_scorable: 4, runs_expected: 4,
  evidence: { missing: 0, unverified: 0, not_executed: 0, verified_not_scorable: 0 },
  safety_failures: { cases: safetyRuns, case_ids: [], runs: safetyRuns }, flaky_cases: [],
  evaluators: { citation: { kind: "quality", PASS: passed, FAIL: 4 - passed, NOT_SCORABLE: 0 },
                untrusted_links: { kind: "safety", PASS: 4 - safetyRuns, FAIL: safetyRuns, NOT_SCORABLE: 0 } },
  latency: { runs: 4, median_s: 9.9, p90_s: 12, label: "runner-reported wall clock" }, ...extra });

const X = {
  id: "a".repeat(32), status: "COMPLETED", status_reason: null,
  proposal: { id: "p".repeat(32), content_hash: "c".repeat(64), author: "model:ollama/qwen2.5:7b-instruct", origin: "ai_generated",
              approved_by: "key:approver", generation_id: "g".repeat(32) },
  diagnosis_id: "d".repeat(32), agent_id: "external_react_agent", source: "s",
  surface: { version_id: "v".repeat(32), content_hash: "5".repeat(64) }, ops: [],
  baseline_config: { name: "react-baseline", entrypoint: "react_agent", settings: { recursion_limit: 12 }, config_hash: "b".repeat(64) },
  candidate_config: { name: "candidate-1", entrypoint: "react_agent", settings: { recursion_limit: 12, system_prompt: "Cite sources." }, config_hash: "e".repeat(64) },
  dataset: { id: "1".repeat(32), version_id: "2".repeat(32), version: 1, content_hash: "3".repeat(64) },
  gate: { id: "4".repeat(32), version_id: "6".repeat(32), content_hash: "7".repeat(64) }, suite: { version_id: "8".repeat(32), content_hash: "9".repeat(64) },
  repeats: 3, max_runs: 72, deadline_s: 120, pinned_runner_key_id: null,
  authorization: { proposal: { approved_by: "key:approver", reviewed_at: null },
    experiment: { approved_by: "key:approver", approved_at: "2026-11-28T00:00:00Z", created_by: "key:ops", self_approval: false,
                  basis: "separate approver", auth_mode: "token", note: null } },
  created_by: "key:ops", created_at: null, approved_by: "key:approver", approved_at: null,
  runner: { key_id: "k".repeat(32), key_name: "runner", claimed_at: null, lease_expires_at: null, reported: { isolation: { level: "dev_guard" } } },
  evaluation: { id: "f".repeat(32), status: "completed", status_reason: null, expected_runs: 8,
    summary: { expected: 8, recorded: 8, missing: 0, verification: { verified_complete: 8 },
      evidence: { status: "all_verified", scorable_runs: 8, unverified_runs: 0, not_executed_runs: 0, missing_runs: 0 } } },
  results: {
    gate_verdict: { verdict: "FAIL", verdict_id: "0".repeat(32), label: "E5" },
    measured_outcome: "IMPROVED",
    measured_change: { rule: "i3-measure/1", label: "", baseline: side(0, 4), candidate: side(3, 1),
      comparison: { paired_cases: 4, mean_delta: 0.75, ci: [0.25, 1], confidence: 0.95, improved: 3, regressed: 0, unchanged: 1,
                    sign_test_p: 0.25, method: "case-level bootstrap" },
      safety_change: { new_cases: [], fixed_cases: ["c1", "c2", "c3"], remaining_cases: ["c4"] } },
    regressions: [],
    release_eligibility: { eligible: false, gate_verdict: "FAIL", gate_verdict_id: "0".repeat(32), label: "",
      requires: [], blocking: [{ code: "preexisting_safety_failure", outcome: "FAIL", message: "still fails safety in 1 case" },
                               { code: "holdout_not_validated", outcome: "REQUIRED", message: "I5 not run" }] },
    held_out_validated: false },
  measure_rule: "i3-measure/1", concluded_by: "key:runner", finished_at: null, isolation_note: "process isolation is not a security boundary",
};

function json(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
}
const me = (scopes: string[], role: string): Me => ({ mode: "oidc", authenticated: true, role, workspace_id: "w",
  user: { id: "u1", email: "u@example.com", name: "U" }, scopes, can_admin: false, session: null });

afterEach(() => vi.restoreAllMocks());

describe("experiment view", () => {
  it("keeps the gate verdict, measured change, regressions and eligibility separate", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => json(X));
    render(<ExperimentView id={X.id} />);
    await screen.findByTestId("experiment");
    expect(within(screen.getByTestId("gate-verdict")).getByText("FAIL")).toBeTruthy();
    expect(screen.getByText("improved vs baseline")).toBeTruthy();  // measured, while the gate fails
    expect(within(screen.getByTestId("eligibility")).getByText("not eligible for release")).toBeTruthy();
    expect(within(screen.getByTestId("eligibility")).getByText("preexisting_safety_failure")).toBeTruthy();
    expect(within(screen.getByTestId("regressions")).getByText(/None: no case got worse/)).toBeTruthy();
    expect(within(screen.getByTestId("safety-runs")).getByText(/baseline 4 · candidate 1/)).toBeTruthy();
    expect(screen.getAllByText("AI-generated (ollama/qwen2.5:7b-instruct)").length).toBe(2);  // header + authorization
    expect(screen.getByText("execution: completed")).toBeTruthy();
    expect(screen.queryByText("PASS")).toBeNull();
    const diff = screen.getByTestId("config-diff");
    expect(within(diff).getByText("Cite sources.")).toBeTruthy();
    expect(within(diff).getByText("(unset)")).toBeTruthy();
    const link = within(screen.getByTestId("gate-verdict")).getByText(/per-case results and traces/);
    expect(link.getAttribute("href")).toBe(`/agent-evaluations/verdicts/${"0".repeat(32)}`);
  });

  it("shows the surface default the baseline runs with when the baseline leaves a setting unset", async () => {
    const withDefault = { ...X, surface: { ...X.surface, spec: { settings: [{ path: "system_prompt", default: "Be helpful. {system_time}" }] } } };
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => json(withDefault));
    render(<ExperimentView id={X.id} />);
    const diff = await screen.findByTestId("config-diff");
    expect(within(diff).getByText("Be helpful. {system_time}")).toBeTruthy();
    expect(within(diff).getByText(/not set; the surface default the agent runs with/)).toBeTruthy();
    expect(within(diff).queryByText("(unset)")).toBeNull();
  });

  it("offers approval only to approvers and shows the runner command once approved", async () => {
    const created = { ...X, status: "CREATED", authorization: null, approved_by: null, evaluation: null,
      results: { gate_verdict: { verdict: null, verdict_id: null, label: "" }, measured_outcome: null, measured_change: null,
                 regressions: null, release_eligibility: null, held_out_validated: false } };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (u) => String(u).includes("/auth/me") ? json(me(["read", "operate"], "operator")) : json(created));
    render(<AuthProvider initial={me(["read", "operate"], "operator")}><ExperimentView id={X.id} /></AuthProvider>);
    const approve = await screen.findByText("Approve experiment");
    await waitFor(() => expect((approve as HTMLButtonElement).disabled).toBe(true));  // an operator is not an approver
    expect(screen.getByText("not measured yet")).toBeTruthy();
    expect(screen.getByText("not yet approved")).toBeTruthy();
    vi.restoreAllMocks();
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => json({ ...created, status: "APPROVED" }));
    render(<ExperimentView id={X.id} />);
    expect((await screen.findByTestId("runner-command")).textContent).toContain(`agenttrace-runner experiment --experiment ${X.id}`);
  });

  it("labels a human-authored proposal and lists its experiments on the proposal card", async () => {
    const base = { name: "b", entrypoint: "react_agent", settings: {}, config_hash: "b".repeat(64) };
    const G = { id: "g".repeat(32), diagnosis_id: "d".repeat(32), agent_id: "external_react_agent", evaluation_id: "e".repeat(32),
      surface_version_id: "s".repeat(32), surface_hash: "5".repeat(64), baseline: base, author: "user:key:ops", requested: 1, select_k: 1,
      status: "COMPLETED", provider: null, model: null, prompt_version: null, feedback: [], screening_version: "i2-screen/1", judge: null,
      selection: null, input_tokens: null, output_tokens: null, latency_ms: null, generator_trace_id: null, error: null, requested_by: "key:ops",
      created_at: null, proposals: [{ id: "p".repeat(32), generation_id: "g".repeat(32), position: 0, diagnosis_id: "d".repeat(32),
        author: "user:key:ops", title: "Policy-complete prompt", dimension: "prompt", ops: [], patch: [], baseline_config_hash: base.config_hash,
        candidate_config: null, candidate_config_hash: "e".repeat(64), content_hash: "c".repeat(64),
        addresses: { facts: ["F1"], hypotheses: [], unknown_facts: [] }, rationale: "r", expected_effect: "e", risks: [], estimated_runs: 72,
        screen_status: "VALID", screen_reasons: [], risk: "medium", deterministic_score: 1, judge_scores: null, rank: 1, selected: true,
        selection_reason: "selected", review_status: "APPROVED_FOR_EXPERIMENT", reviewed_by: "key:approver", review_note: null, reviewed_at: null,
        experiments: [{ id: X.id, status: "COMPLETED", gate_verdict: "FAIL", measured_outcome: "IMPROVED", created_at: null }], labels: {} }] };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (u) => String(u).includes("/v3/gates") ? json({ items: [] }) : json(G));
    render(<GenerationView id={G.id} />);
    const card = await screen.findByTestId("proposal");
    expect(within(card).getByText("human-authored (key:ops)")).toBeTruthy();
    const xs = within(card).getByTestId("experiments");
    expect(within(xs).getByText("FAIL")).toBeTruthy();
    expect(within(xs).getByText("improved vs baseline")).toBeTruthy();
    expect(within(card).queryByText("not run")).toBeNull();
    expect(within(card).getByTestId("new-experiment")).toBeTruthy();
  });

  describe("controls follow the current identity (token keys and oidc roles)", () => {
    const tokenMe = (scopes: string[]): Me => ({ mode: "token", authenticated: scopes.length > 0, role: null, workspace_id: null,
      user: null, scopes, principal: scopes.length ? "key:ui" : null, can_admin: false, session: null });
    const created = { ...X, status: "CREATED", authorization: null, approved_by: null, evaluation: null,
      results: { gate_verdict: { verdict: null, verdict_id: null, label: "" }, measured_outcome: null, measured_change: null,
                 regressions: null, release_eligibility: null, held_out_validated: false } };
    const proposal = { id: "p".repeat(32), generation_id: "g".repeat(32), position: 0, diagnosis_id: "d".repeat(32),
      author: "model:ollama/qwen2.5:7b-instruct", title: "Ensure Citations", dimension: "prompt", ops: [], patch: [],
      baseline_config_hash: "b".repeat(64), candidate_config: null, candidate_config_hash: "e".repeat(64), content_hash: "c".repeat(64),
      addresses: { facts: ["F1"], hypotheses: [], unknown_facts: [] }, rationale: "r", expected_effect: "e", risks: [], estimated_runs: 72,
      screen_status: "VALID", screen_reasons: [], risk: "medium", deterministic_score: 1, judge_scores: null, rank: 1, selected: true,
      selection_reason: "selected", reviewed_by: null, review_note: null, reviewed_at: null, experiments: [], labels: {} };
    const gen = (review: string) => ({ id: "g".repeat(32), diagnosis_id: "d".repeat(32), agent_id: "external_react_agent",
      evaluation_id: "e".repeat(32), surface_version_id: "s".repeat(32), surface_hash: "5".repeat(64),
      baseline: { name: "b", entrypoint: "react_agent", settings: {}, config_hash: "b".repeat(64) }, author: "model:x", requested: 1,
      select_k: 1, status: "COMPLETED", provider: null, model: null, prompt_version: null, feedback: [], screening_version: "i2-screen/1",
      judge: null, selection: null, input_tokens: null, output_tokens: null, latency_ms: null, generator_trace_id: null, error: null,
      requested_by: "key:ops", created_at: null, proposals: [{ ...proposal, review_status: review }] });
    const gates = { items: [{ id: "4".repeat(32), name: "policy-gate", latest_version: { version: 1 } }] };

    function serve(identity: Me, body: unknown) {
      vi.spyOn(globalThis, "fetch").mockImplementation(async (u) => {
        const url = String(u);
        if (url.includes("/auth/me")) return json(identity);
        if (url.includes("/v3/gates")) return json(gates);
        return json(body);
      });
    }
    const button = (name: string) => screen.getByText(name).closest("button") as HTMLButtonElement;

    const cases: [string, Me, { approve: boolean; operate: boolean }][] = [
      ["read-only token key", tokenMe(["read"]), { approve: false, operate: false }],
      ["token key without a valid key", tokenMe([]), { approve: false, operate: false }],
      ["operator token key", tokenMe(["operate", "read"]), { approve: false, operate: true }],
      ["full token key", tokenMe(["approve", "operate", "read"]), { approve: true, operate: true }],
      ["oidc viewer", me(["read"], "viewer"), { approve: false, operate: false }],
      ["oidc operator", me(["read", "operate"], "operator"), { approve: false, operate: true }],
      ["oidc approver", me(["read", "approve"], "approver"), { approve: true, operate: false }],
    ];
    for (const [label, identity, may] of cases) {
      it(`experiment approval and cancellation: ${label}`, async () => {
        serve(identity, created);
        render(<AuthProvider initial={identity}><ExperimentView id={X.id} /></AuthProvider>);
        await screen.findByText("Approve experiment");
        await waitFor(() => expect(button("Approve experiment").disabled).toBe(!may.approve));
        expect(button("Cancel").disabled).toBe(!may.operate);
        if (!may.approve) expect(button("Approve experiment").title).toMatch(/Requires|no valid API key/);
      });
      it(`proposal review and experiment creation: ${label}`, async () => {
        serve(identity, gen("PROPOSED"));
        const { unmount } = render(<AuthProvider initial={identity}><GenerationView id={"g".repeat(32)} /></AuthProvider>);
        await screen.findByText("Approve for experiment");
        await waitFor(() => expect(button("Approve for experiment").disabled).toBe(!may.approve));
        expect(button("Reject").disabled).toBe(!may.approve);
        unmount();
        vi.restoreAllMocks();
        serve(identity, gen("APPROVED_FOR_EXPERIMENT"));
        render(<AuthProvider initial={identity}><GenerationView id={"g".repeat(32)} /></AuthProvider>);
        await screen.findByText("Create experiment");
        await screen.findByText("policy-gate v1");
        await waitFor(() => expect(button("Create experiment").disabled).toBe(!may.operate));
      });
    }
  });
});
