import { expect, test, type Browser, type Page } from "@playwright/test";

// I5 release controls follow the signed-in identity, in a real browser against the oidc-mode stack
// (scripts/e2e_oidc.sh): real sign-in, session and GET /api/auth/me. Only the release proposal and signals records are
// served by the test (creating them needs a held-out PASS); every POST goes to the real API, whose own refusal is
// checked. Opt-in: E2E_OIDC=1.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 (oidc stack)");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };
const R = "a".repeat(32);
const Z = "b".repeat(32);
const cfg = (name: string, settings: Record<string, unknown>, h: string) => ({ name, entrypoint: "e", settings, config_hash: h.repeat(64) });
const proposal = (status: string) => ({
  id: R, status, validation_id: "v".repeat(32), agent_id: "e2e_support_agent", source: "e2e-src",
  baseline_config: cfg("base", {}, "1"), baseline_hash: "1".repeat(64), candidate_config: cfg("cand", { top_k: 3 }, "2"),
  candidate_hash: "2".repeat(64), ops: [], patch: [{ path: "top_k", before: 5, after: 3 }],
  provenance: { diagnosis_id: "d".repeat(32), generation_id: "g".repeat(32), proposal_id: "p".repeat(32), proposal_author: "model:qwen",
    loop_id: null, improvement_experiment: { id: "c".repeat(32), verdict_id: "3".repeat(32), gate_verdict: "PASS", measured_outcome: "IMPROVED" },
    validation: { id: "v".repeat(32), decision: "PASS", rule: "i5-validate/1", experiment_id: "x".repeat(32), verdict_id: "4".repeat(32),
      holdout_dataset_hash: "5".repeat(64) } },
  bundle_hash: "6".repeat(64), created_by: "user:operator", created_at: null, reviewed_by: status === "PROPOSED" ? null : "user:approver",
  review_note: null, reviewed_at: null, closed_by: null, close_note: null, closed_at: null, released_configuration_id: null, labels: {} });
const side = { runs: 30, match_basis: { exact: 30, prefix: 0 }, errors: 0, error_rate: 0, runs_with_high_severity_policy_fail: 0,
  safety_rate: 0, quality: { evaluations: 0, pass_rate: null, label: "not measured" }, latency_ms: { median: 900, p90: 1200 }, telemetry_incomplete: 0 };
const signals = { released_configuration_id: Z, kind: "release", agent_id: "e2e_support_agent", source: "e2e-src",
  config_hash: "2".repeat(64), previous_config_hash: "1".repeat(64), released_at: "2026-11-29T10:00:00Z", window_end: null,
  rule: "i5-production/1", min_runs: 20, released: side, previous: side, signals: [],
  recommendation: { action: "no_action", message: "no regression signal" }, labels: { traces: "live runs", recommendation: "only a recommendation" } };

async function signIn(browser: Browser, email: string, status: string): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  const body = (b: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(b) });
  await page.route(`**/api/v3/release-proposals/${R}`, (r) => r.request().method() === "GET" ? r.fulfill(body(proposal(status))) : r.continue());
  await page.route(`**/api/v3/released-configurations/${Z}/signals`, (r) => r.fulfill(body(signals)));
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}` } });
  await page.goto(`/signin?next=${encodeURIComponent(`/agent-evaluations/releases/${R}`)}`);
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
  test(`I5 release controls for ${email}`, async ({ browser }) => {
    const page = await signIn(browser, email, "PROPOSED");
    await expect(page.getByTestId("release")).toBeVisible();
    await expect(page.getByText(/never deploys anything/)).toBeVisible();
    const approve = page.getByRole("button", { name: "Approve release" });
    await (may.approve ? expect(approve).toBeEnabled() : expect(approve).toBeDisabled());
    const post = (path: string, body = "{}") => page.evaluate(async ([p, b]) => (await fetch(p, {
      method: "POST", headers: { "content-type": "application/json" }, body: b })).status, [path, body] as const);
    expect(await post(`/api/v3/release-proposals/${R}/approve`)).toBe(may.approve ? 404 : 403);
    expect(await post(`/api/v3/release-proposals/${R}/released`, JSON.stringify({ config_hash: "2".repeat(64) })))
      .toBe(may.operate ? 404 : 403);
    expect(await post(`/api/v3/released-configurations/${Z}/rollback`)).toBe(may.approve ? 404 : 403);
    await page.goto(`/agent-evaluations/released/${Z}`);
    const rb = page.getByRole("button", { name: "Record rollback" });
    await expect(rb).toBeVisible();
    await (may.approve ? expect(rb).toBeEnabled() : expect(rb).toBeDisabled());
    await page.context().close();
  });
}
