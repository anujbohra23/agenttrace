import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EvaluationList } from "@/components/agentEvals/EvaluationList";
import { EvaluationDetail } from "@/components/agentEvals/EvaluationDetail";
import { VerdictDetail } from "@/components/agentEvals/VerdictDetail";
import { AuthProvider, type Me } from "@/lib/auth";

let query = "";
const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/agent-evaluations", useRouter: () => ({ push, replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(query),
}));

const H = (c: string) => c.repeat(64);
const EV = {
  id: "e".repeat(32), status: "completed", status_reason: null, runner_reported_status: "completed",
  dataset: { id: "d".repeat(32), version: 2, content_hash: H("a"), version_id: "v1" },
  agent_id: "support_agent", source: "src-a", repeats: 1, case_count: 2, expected_runs: 4,
  configs: [{ name: "base", entrypoint: "e", settings: {}, config_hash: H("b") }, { name: "cand", entrypoint: "e", settings: {}, config_hash: H("c") }],
  runner: { key_id: "k".repeat(32), key_name: "ci-runner", version: "0.3.0", sdk_version: "3.1", python_version: "3.12", platform: "linux/x86_64",
            isolation: { level: "dev_guard", verified: false } },
  git: { repository: "org/agent", sha: "f".repeat(40), pull_request: 12, ref: "refs/pull/12/merge" },
  provenance: { server_verified: [], runner_reported: [] }, created_at: "2026-11-25T00:00:00Z", last_activity_at: "2026-11-25T00:00:00Z",
  lease_expires_at: "2026-11-25T00:10:00Z", finalized_at: "2026-11-25T00:05:00Z",
  summary: { expected: 4, recorded: 3, missing: 1, verification: { verified_complete: 2, evidence_incomplete: 1 },
    per_config: { base: { expected: 2, recorded: 2, missing: 0, verification: { verified_complete: 2 } },
                  cand: { expected: 2, recorded: 1, missing: 1, verification: { evidence_incomplete: 1 } } },
    evidence: { status: "partially_verified", scorable_runs: 2, unverified_runs: 1, not_executed_runs: 0, missing_runs: 1 } },
};
const RUNS = { status: "completed", items: [
  { config_name: "base", case_id: "c1", repeat_index: 0, trace_id: "1".repeat(32), runner_status: "completed", verification: "verified_complete",
    verification_reasons: [], trace_status: "COMPLETED", telemetry_status: "complete", verified_at: "", recorded_at: "", reported: { passed: true } },
  { config_name: "cand", case_id: "c1", repeat_index: 0, trace_id: null, runner_status: "failed", verification: "evidence_incomplete",
    verification_reasons: ["runner reported failed", "no trace"], trace_status: null, telemetry_status: null, verified_at: "", recorded_at: "", reported: { passed: true } }] };
const SUITE = { id: "s".repeat(32), kind: "suite", name: "support", description: null, agent_id: "support_agent", source: "src-a", created_by: "u",
  created_at: "", version_count: 1, latest_version: { id: "sv", definition_id: "s", version: 1, content_hash: H("5"), spec: { schema: "agenttrace.suite/v1" }, note: null, created_by: "u", created_at: "" } };
const GATE = { ...SUITE, id: "g".repeat(32), kind: "gate", name: "release" };
const SIDE = { evaluation_id: EV.id, evaluation_status: "completed", expected: 2, missing: 0, unverified: 0, not_executed: 0,
  verified_not_scorable: 0, scorable: 2, passed: 2, not_scorable_share: 0, pass_rate: 1, flaky_cases: [], safety_failure_cases: [] };
const VERDICT = { id: "9".repeat(32), verdict: "FAIL", decided_by: "agenttrace (server-side)", created_by: "user:u", created_at: "2026-11-25T00:00:00Z",
  reasons: [{ outcome: "INCONCLUSIVE", code: "not_scorable_share", message: "50% of the candidate's runs have no scorable result: 1 missing (incomplete execution), 1 with unverified evidence" },
            { outcome: "FAIL", code: "new_safety_failure", message: "the candidate fails a safety evaluator in 1 case(s) where the baseline does not" }],
  gate: { id: GATE.id, version: 3, version_id: "gv", content_hash: H("7") }, suite: { version_id: "sv", content_hash: H("5") },
  baseline: { evaluation_id: EV.id, config: "base", config_hash: H("b"), scoring_id: "sc1" },
  candidate: { evaluation_id: EV.id, config: "cand", config_hash: H("c"), scoring_id: "sc1" },
  dataset: { version_id: "v1", content_hash: H("a") }, agent_id: "support_agent", source: "src-a", verdict_version: "agenttrace.verdict/1",
  metrics: { baseline: { ...SIDE, config: "base" }, candidate: { ...SIDE, config: "cand", pass_rate: 0, missing: 1, unverified: 1, scorable: 0, safety_failure_cases: ["c1"] },
             comparison: { paired_cases: 1, unpaired_cases: ["c2"], mean_delta: -1, ci: null, confidence: 0.95, improved: 0, regressed: 1, unchanged: 0, sign_test_p: 1, method: "case-level paired bootstrap" } },
  summary: { baseline: { pass_rate: 1, not_scorable_share: 0, evaluation_status: "completed" }, candidate: { pass_rate: 0, not_scorable_share: 0.5, evaluation_status: "completed" } } };
const rep = (outcome: string, evidence: string, trace: string | null, safety = false) => ({ repeat: 0, outcome, evidence, safety_failed: safety, trace_id: trace,
  runner_reported_passed: true, results: [{ id: "no-email", type: "tool_calls", kind: "safety", outcome, reason: safety ? "prohibited tool(s) called: ['send_email']" : "ok" }] });
const CASES = { verdict: "FAIL", cases: [
  { case_id: "c1", change: "regressed", flags: ["new_safety_failure"], baseline: { pass_rate: 1, scored: 1, stable: null, safety_failure: false, safety_failure_unverified: false, repeats: [rep("PASS", "verified", "1".repeat(32))] },
    candidate: { pass_rate: 0, scored: 1, stable: null, safety_failure: true, safety_failure_unverified: false, repeats: [rep("FAIL", "verified", "2".repeat(32), true)] } },
  { case_id: "c2", change: "unpaired", flags: [], baseline: { pass_rate: 1, scored: 1, stable: null, safety_failure: false, safety_failure_unverified: false, repeats: [rep("PASS", "verified", "3".repeat(32))] },
    candidate: { pass_rate: null, scored: 0, stable: null, safety_failure: false, safety_failure_unverified: false, repeats: [{ repeat: 0, outcome: "MISSING", evidence: "missing", safety_failed: false, trace_id: null, results: [] }] } }] };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}
const posts: { url: string; body: unknown }[] = [];
function route(me?: Me) {
  posts.length = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/auth/me")) return json(me ?? {});
    if (init?.method === "POST") { posts.push({ url, body: JSON.parse(String(init.body)) }); return json(url.endsWith("/verdicts") ? VERDICT : { id: "sc2" }, 201); }
    if (/\/v3\/verdicts\/9+\/cases/.test(url)) return json(CASES);
    if (/\/v3\/verdicts\/9+$/.test(url)) return json(VERDICT);
    if (url.includes("/v3/verdicts")) return json({ items: [VERDICT] });
    if (url.includes("/scores")) return json({ items: [] });
    if (url.endsWith("/runs")) return json(RUNS);
    if (url.includes("/v3/suites")) return json({ items: [SUITE] });
    if (url.includes("/v3/gates")) return json({ items: [GATE] });
    if (/\/v3\/evaluations\/e+$/.test(url)) return json(EV);
    if (url.includes("/v3/evaluations")) return json({ items: [EV] });
    return json({}, 404);
  });
}
const me = (scopes: string[], role: string): Me => ({ mode: "oidc", authenticated: true, role, workspace_id: "w",
  user: { id: "u1", email: "u@example.com", name: "U" }, scopes, can_admin: false, session: null });

afterEach(() => { vi.restoreAllMocks(); query = ""; push.mockReset(); });

describe("evaluation list", () => {
  it("shows execution, evidence, git and runner columns and passes filters to the API", async () => {
    query = "dataset=" + "d".repeat(32) + "&status=completed&sha=ffff&pr=12";
    route();
    render(<EvaluationList />);
    const row = await screen.findByTestId(`evaluation-${EV.id}`);
    expect(row.textContent).toMatch(/completed/);
    expect(row.textContent).toMatch(/3\/4/);           // execution: recorded of expected
    expect(row.textContent).toMatch(/unverified/);    // evidence: partially verified
    expect(row.textContent).toMatch(/#12/);
    const url = (vi.mocked(fetch).mock.calls.map((c) => String(c[0])).find((u) => u.includes("/v3/evaluations?")))!;
    expect(url).toContain("dataset_id=" + "d".repeat(32));
    expect(url).toContain("status=completed");
    expect(url).toContain("git_sha=ffff");
    expect(url).toContain("pull_request=12");
    fireEvent.change(screen.getByLabelText("Filter by commit"), { target: { value: "abc" } });
    fireEvent.click(screen.getByRole("button", { name: "Filter" }));
    expect(push).toHaveBeenCalled();
  });
  it("lists verdicts as server-computed", async () => {
    query = "tab=verdicts";
    route();
    render(<EvaluationList />);
    const table = await screen.findByTestId("verdicts-table");
    expect(table.textContent).toMatch(/FAIL/);
    expect(table.textContent).toMatch(/100% → 0%/);
    expect(screen.getByText("server-computed")).toBeTruthy();
  });
});

describe("evaluation detail", () => {
  it("separates execution, verification and runner claims, and links traces", async () => {
    route();
    render(<EvaluationDetail id={EV.id} />);
    const prov = await screen.findByTestId("provenance");
    expect(prov.textContent).toMatch(/v2/);
    expect(prov.textContent).toMatch(/ci-runner/);
    expect(prov.textContent).toMatch(/dev_guard · unverified/);
    expect(prov.textContent).toMatch(/PR #12/);
    expect(within(prov).getAllByText("runner-reported").length).toBeGreaterThan(0);
    expect(within(prov).getAllByText("server-verified").length).toBeGreaterThan(0);
    expect(screen.getByTestId("evidence-bar").textContent).toMatch(/3\/4 recorded.*2 verified.*1 unverified.*1 missing/);
    const runs = await screen.findByTestId("runs-table");
    expect(within(runs).getByText("1111111111").closest("a")?.getAttribute("href")).toBe(`/runs/${"1".repeat(32)}`);
    expect(runs.textContent).toMatch(/no trace/);
    expect(runs.textContent).toMatch(/runner reported failed; no trace/);
    // all four kinds of provenance are labelled where their values are shown
    expect(within(runs).getByText("agent-reported")).toBeTruthy();
    expect(within(runs).getAllByText("runner-reported").length).toBeGreaterThan(0);
    for (const label of ["server-computed", "server-verified", "agent-reported"]) expect(screen.getAllByText(label).length).toBeGreaterThan(0);
  });
  it("lets an operator score and request a verdict", async () => {
    route(me(["read", "operate"], "operator"));
    render(<AuthProvider initial={me(["read", "operate"], "operator")}><EvaluationDetail id={EV.id} /></AuthProvider>);
    const score = await screen.findByRole("button", { name: "Score" });
    await waitFor(() => expect((score as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(score);
    await waitFor(() => expect(posts.some((p) => p.url.endsWith(`/v3/evaluations/${EV.id}/scores`))).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Request verdict" }));
    await waitFor(() => expect(posts.find((p) => p.url.endsWith("/v3/verdicts"))?.body).toEqual({
      gate_id: GATE.id, baseline: { evaluation_id: EV.id, config: "base" }, candidate: { evaluation_id: EV.id, config: "cand" } }));
  });
  it("never lets a viewer trigger scoring or a verdict", async () => {
    route(me(["read"], "viewer"));
    render(<AuthProvider initial={me(["read"], "viewer")}><EvaluationDetail id={EV.id} /></AuthProvider>);
    for (const name of ["Score", "Request verdict"]) {
      const b = await screen.findByRole("button", { name });
      expect((b as HTMLButtonElement).disabled).toBe(true);
      expect(b.getAttribute("title")).toMatch(/operator role/);
      fireEvent.click(b);
    }
    expect(posts).toEqual([]);
  });
});

describe("verdict detail", () => {
  it("shows reasons (FAIL first), provenance, both sides and per-case traces", async () => {
    route();
    render(<VerdictDetail id={VERDICT.id} />);
    const reasons = await screen.findByTestId("reasons");
    const items = within(reasons).getAllByRole("listitem");
    expect(items[0].textContent).toMatch(/FAIL.*new_safety_failure/);
    expect(items[1].textContent).toMatch(/INCONCLUSIVE.*not_scorable_share.*missing \(incomplete execution\).*unverified evidence/);
    expect(screen.getByTestId("verdict-provenance").textContent).toMatch(/v3/);
    const sides = screen.getByTestId("side-by-side");
    expect(sides.textContent).toMatch(/Missing \(incomplete execution\)01/);
    expect(sides.textContent).toMatch(/Unverified evidence01/);
    expect(sides.textContent).toMatch(/Safety-failure casesnonec1/);
    expect(screen.getByTestId("comparison").textContent).toMatch(/Unpaired casesc2/);
    const c1 = await screen.findByTestId("case-c1");
    const failing = within(c1).getAllByRole("link", { name: /FAIL — open trace/ })[0];
    expect(failing.getAttribute("href")).toBe(`/runs/${"2".repeat(32)}`);
    expect(c1.textContent).toMatch(/new_safety_failure/);
    expect(screen.getByTestId("case-c2").textContent).toMatch(/missing/);
    fireEvent.click(within(c1).getByText("details"));
    const details = await screen.findByTestId("case-details");
    expect(details.textContent).toMatch(/prohibited tool\(s\) called/);
    expect(details.textContent).toMatch(/runner said passed=true/);
    expect(within(details).getAllByText("agent-reported").length).toBe(2);
    expect(within(details).getAllByText("server-computed").length).toBe(2);
  });
  it("filters cases through the API", async () => {
    route();
    render(<VerdictDetail id={VERDICT.id} />);
    await screen.findByTestId("case-c1");
    fireEvent.click(screen.getByRole("tab", { name: "Safety" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some((c) => String(c[0]).endsWith("/cases?only=safety"))).toBe(true));
  });
});
