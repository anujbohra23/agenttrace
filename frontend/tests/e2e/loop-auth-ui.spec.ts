import { expect, test, type Browser, type Page } from "@playwright/test";

// I4 loop controls follow the signed-in identity, in a real browser against the oidc-mode stack (scripts/e2e_oidc.sh):
// real sign-in, session and GET /api/auth/me. Only the loop and experiment records are served by the test (creating
// them needs a measured I3 experiment and a model-backed generation); every POST goes to the real API, whose own
// refusal is checked. Covers the budget display, candidate screening and selection, and the human-approval
// checkpoint (the loop approves nothing). Opt-in: E2E_OIDC=1.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 (oidc stack)");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };
const L = "a".repeat(32);
const SEED = "b".repeat(32);
const XC = "c".repeat(32);

const xsum = (id: string, extra: Record<string, unknown> = {}) => ({
  id, status: "COMPLETED", status_reason: null, proposal_id: "0".repeat(32), approved_by: "user:approver", gate_verdict: "FAIL",
  measured_outcome: "NO_SIGNIFICANT_CHANGE", mean_delta: 0, ci: [-0.1, 0.1], runs_passed: [0, 0], safety_cases: [2, 2],
  regressions: [], candidate_hash: "e".repeat(64), max_runs: 72, evaluation_id: "f".repeat(32), verdict_id: "9".repeat(32),
  release_eligible: false, ...extra });
const prop = (i: number, extra: Record<string, unknown> = {}) => ({
  id: String(i).repeat(32), position: i, title: `Candidate ${i + 1}`, dimension: "prompt",
  patch: [{ path: "system_prompt", before: "Base.", after: `Base.\nRule ${i + 1}.` }], candidate_hash: String(i + 5).repeat(64),
  screen_status: "VALID", screen_reasons: [], judge_overall: 0.7, rank: i + 1, selected: true,
  selection_reason: "selected", review_status: "PROPOSED", reviewed_by: null, decision: null, ...extra });
const loop = {
  id: L, status: "ACTIVE", stop_reason: null, stop_detail: null, agent_id: "e2e_support_agent", source: "e2e-src",
  objective: { goal: "raise the share of runs that pass every evaluator", constraints: ["zero safety failures"],
    verdict: "only the frozen E5 gate decides", scope: "improvement set only" },
  seed: xsum(SEED), diagnosis_id: "d".repeat(32),
  baseline_config: { name: "baseline", entrypoint: "e2e", settings: {}, config_hash: "2".repeat(64) }, baseline_hash: "2".repeat(64),
  surface: { version_id: "3".repeat(32), content_hash: "4".repeat(64) },
  dataset: { id: "5".repeat(32), version_id: "6".repeat(32), version: 1, content_hash: "7".repeat(64), cases: 12, role: "improvement" },
  gate: { id: "8".repeat(32), version: 1, version_id: "8".repeat(32), content_hash: "8".repeat(64) },
  repeats: 3, deadline_s: 120, runs_per_experiment: 72,
  budget: { max_iterations: 2, max_candidates_per_iteration: 2, max_experiments: 4, max_runs: 288, max_model_calls: 8, max_wall_clock_s: 86400 },
  used: { iterations: 1, model_calls: 2, experiments: 1, runs: 72 },
  remaining: { iterations: 1, experiments: 3, runs: 216, model_calls: 6, wall_clock_s: 80000 },
  model_call_reserve: 4, best: { experiment_id: SEED, source: "seed", key: [2, 0.1, 0] },
  iterations: [{ id: "i".repeat(32), index: 1, status: "AWAITING_REVIEW", feedback_hash: "1".repeat(64), feedback_version: "i4-feedback/1",
    source_experiment_ids: [SEED], model_calls: { reserved: 4, used: 2 },
    generation: { id: "g".repeat(32), status: "COMPLETED", model: "qwen2.5:7b-instruct", prompt_version: "i2-proposal/4",
      screening_version: "i2-screen/2", judge: null, error: null, selection_rule: "i2-select/2", requested: 4, select_k: 2 },
    proposals: [prop(0), prop(1, { review_status: "APPROVED_FOR_EXPERIMENT", reviewed_by: "user:approver" }),
      prop(2, { screen_status: "REDUNDANT", screen_reasons: ["repeats_tested"], selected: false, rank: null, judge_overall: null,
        selection_reason: "not selected: screened out" })],
    experiments: [xsum(XC, { status: "CREATED", proposal_id: "1".repeat(32), approved_by: null, gate_verdict: null,
      measured_outcome: null, mean_delta: null, ci: null, safety_cases: null })],
    outcome: null, created_at: null, finished_at: null }],
  created_by: "user:operator", created_at: null, updated_at: null, finished_at: null, labels: {} };

async function signIn(browser: Browser, email: string): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  const body = (b: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(b) });
  // GET only: a click that reaches the API goes to the real server (and is refused, or finds no such record)
  await page.route(`**/api/v3/improvement-loops/${L}`, (r) => r.request().method() === "GET" ? r.fulfill(body(loop)) : r.continue());
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}` } });
  await page.goto(`/signin?next=${encodeURIComponent(`/agent-evaluations/loops/${L}`)}`);
  await page.getByTestId("signin-button").click();
  await expect(page.getByTestId("user-menu")).toContainText(email);
  return page;
}

test.afterEach(async ({ request }) => {
  await request.post(`${IDP}/_test/identity`, { data: { email: "alice@example.com", sub: "user-1" } });
});

const IDENTITIES: [string, { approve: boolean; operate: boolean }][] = [
  ["viewer@example.com", { approve: false, operate: false }],
  ["alice@example.com", { approve: false, operate: true }],   // operator
  ["approver@example.com", { approve: true, operate: false }],
];

for (const [email, may] of IDENTITIES) {
  test(`I4 loop controls for ${email}`, async ({ browser }) => {
    const page = await signIn(browser, email);
    await expect(page.getByTestId("loop")).toBeVisible();
    // budget, candidates, screening, selection and the approval checkpoint
    const budget = page.getByTestId("budget");
    await expect(budget.getByRole("row", { name: /Agent runs/ })).toContainText("216");
    const rows = page.getByTestId("candidate");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0)).toContainText("system_prompt: Base. → Base.");
    await expect(rows.nth(2)).toContainText("redundant");
    await expect(rows.nth(2)).toContainText("repeats_tested");
    await expect(rows.nth(1)).toContainText("2. experiment: awaiting authorization");
    await expect(page.getByTestId("pending")).toContainText("1 selected candidate to review");
    await expect(page.getByTestId("pending")).toContainText("1 experiment to authorize");

    const check = async (name: string, allowed: boolean) => {
      const b = page.getByRole("button", { name, exact: true });
      await expect(b).toBeVisible();
      await (allowed ? expect(b).toBeEnabled() : expect(b).toBeDisabled());
    };
    await check("Approve proposal", may.approve);
    await check("Reject", may.approve);
    await check("Approve experiment", may.approve);
    await check("Cancel loop", may.operate);
    if (!may.approve) {
      await expect(page.getByRole("button", { name: "Approve experiment" })).toHaveAttribute("title", /Requires the approver role/);
    }

    // the API still decides, with the real session: cancel needs operate, approval needs approve
    const post = (path: string) => page.evaluate(async (p) => (await fetch(p, {
      method: "POST", headers: { "content-type": "application/json" }, body: "{}" })).status, path);
    expect(await post(`/api/v3/improvement-loops/${L}/cancel`)).toBe(may.operate ? 404 : 403);
    expect(await post(`/api/v3/improvement-experiments/${XC}/approve`)).toBe(may.approve ? 404 : 403);
    await page.context().close();
  });
}
