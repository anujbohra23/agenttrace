import { expect, test, type Browser, type Page } from "@playwright/test";

// I3 controls follow the signed-in identity, in a real browser against the oidc-mode stack (scripts/e2e_oidc.sh):
// real sign-in, session and GET /api/auth/me. Only the I3 records (an experiment, a proposal generation, the gate list)
// are served by the test, because creating them needs a model-backed diagnosis. The API's own refusal is checked with
// a real request. Opt-in: E2E_OIDC=1.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 (oidc stack)");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };
const X = "a".repeat(32);
const G = "b".repeat(32);

const experiment = {
  id: X, status: "CREATED", status_reason: null,
  proposal: { id: "c".repeat(32), content_hash: "d".repeat(64), author: "model:ollama/qwen2.5:7b-instruct", origin: "ai_generated",
              approved_by: "user:approver", generation_id: G },
  diagnosis_id: "e".repeat(32), agent_id: "e2e_support_agent", source: "e2e-src",
  surface: { version_id: "f".repeat(32), content_hash: "1".repeat(64) }, ops: [],
  baseline_config: { name: "baseline", entrypoint: "e2e", settings: {}, config_hash: "2".repeat(64) },
  candidate_config: { name: "candidate", entrypoint: "e2e", settings: { notify: false }, config_hash: "3".repeat(64) },
  dataset: { id: "4".repeat(32), version_id: "5".repeat(32), version: 1, content_hash: "6".repeat(64) },
  gate: { id: "7".repeat(32), version_id: "8".repeat(32), content_hash: "9".repeat(64) },
  suite: { version_id: "0".repeat(32), content_hash: "0".repeat(64) },
  repeats: 3, max_runs: 12, deadline_s: 120, pinned_runner_key_id: null, authorization: null,
  created_by: "user:operator", created_at: null, approved_by: null, approved_at: null,
  runner: { key_id: null, key_name: null, claimed_at: null, lease_expires_at: null, reported: null }, evaluation: null,
  results: { gate_verdict: { verdict: null, verdict_id: null, label: "" }, measured_outcome: null, measured_change: null,
             regressions: null, release_eligibility: null, held_out_validated: false },
  measure_rule: "i3-measure/1", concluded_by: null, finished_at: null, isolation_note: "",
};
const proposal = (review: string) => ({
  id: "c".repeat(32), generation_id: G, position: 0, diagnosis_id: "e".repeat(32), author: "model:ollama/qwen2.5:7b-instruct",
  title: "Ensure Citations", dimension: "prompt", ops: [], patch: [], baseline_config_hash: "2".repeat(64), candidate_config: null,
  candidate_config_hash: "3".repeat(64), content_hash: "d".repeat(64), addresses: { facts: ["F1"], hypotheses: [], unknown_facts: [] },
  rationale: "r", expected_effect: "e", risks: [], estimated_runs: 12, screen_status: "VALID", screen_reasons: [], risk: "medium",
  deterministic_score: 1, judge_scores: null, rank: 1, selected: true, selection_reason: "selected", review_status: review,
  reviewed_by: null, review_note: null, reviewed_at: null, experiments: [], labels: {} });
const generation = (review: string) => ({
  id: G, diagnosis_id: "e".repeat(32), agent_id: "e2e_support_agent", evaluation_id: "4".repeat(32),
  surface_version_id: "f".repeat(32), surface_hash: "1".repeat(64),
  baseline: { name: "baseline", entrypoint: "e2e", settings: {}, config_hash: "2".repeat(64) }, author: "model:x", requested: 1,
  select_k: 1, status: "COMPLETED", provider: null, model: null, prompt_version: null, feedback: [], screening_version: "i2-screen/1",
  judge: null, selection: null, input_tokens: null, output_tokens: null, latency_ms: null, generator_trace_id: null, error: null,
  requested_by: "user:operator", created_at: null, proposals: [proposal(review)] });

async function signIn(browser: Browser, email: string, review = "PROPOSED"): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  const body = (b: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(b) });
  // GET only: a click that reached the API would go to the real server (and be refused or 404)
  await page.route(`**/api/v3/improvement-experiments/${X}`, (r) => r.request().method() === "GET" ? r.fulfill(body(experiment)) : r.continue());
  await page.route(`**/api/v3/proposal-generations/${G}`, (r) => r.request().method() === "GET" ? r.fulfill(body(generation(review))) : r.continue());
  await page.route("**/api/v3/gates?*", (r) => r.fulfill(body({ items: [{ id: "7".repeat(32), name: "e2e-gate", latest_version: { version: 1 } }] })));
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}` } });
  await page.goto(`/signin?next=${encodeURIComponent(`/agent-evaluations/experiments/${X}`)}`);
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
  test(`I3 controls for ${email}`, async ({ browser }) => {
    const page = await signIn(browser, email);
    const approve = page.getByRole("button", { name: "Approve experiment" });
    await expect(approve).toBeVisible();
    await (may.approve ? expect(approve).toBeEnabled() : expect(approve).toBeDisabled());
    if (!may.approve) await expect(approve).toHaveAttribute("title", /Requires the approver role/);
    const cancel = page.getByRole("button", { name: "Cancel" });
    await (may.operate ? expect(cancel).toBeEnabled() : expect(cancel).toBeDisabled());

    await page.goto(`/agent-evaluations/proposals/${G}`);
    const review = page.getByRole("button", { name: "Approve for experiment" });
    await expect(review).toBeVisible();
    await (may.approve ? expect(review).toBeEnabled() : expect(review).toBeDisabled());
    await (may.approve ? expect(page.getByRole("button", { name: "Reject" })).toBeEnabled()
      : expect(page.getByRole("button", { name: "Reject" })).toBeDisabled());
    await page.context().close();

    const page2 = await signIn(browser, email, "APPROVED_FOR_EXPERIMENT");
    await page2.goto(`/agent-evaluations/proposals/${G}`);
    await expect(page2.getByRole("option", { name: "e2e-gate v1" })).toBeAttached();
    const create = page2.getByRole("button", { name: "Create experiment" });
    await (may.operate ? expect(create).toBeEnabled() : expect(create).toBeDisabled());

    // the API still decides: a viewer's approval is refused by the server itself (same-origin request, real session)
    const status = await page2.evaluate(async (id) => (await fetch(`/api/v3/improvement-experiments/${id}/approve`, {
      method: "POST", headers: { "content-type": "application/json" }, body: "{}" })).status, X);
    expect(status).toBe(may.approve ? 404 : 403); // approver: allowed past authorization, then no such experiment
    await page2.context().close();
  });
}
