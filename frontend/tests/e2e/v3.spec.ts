import { expect, test } from "@playwright/test";

// V3 reliability screens against the running local stack. Creates sandbox runs only (synthetic simulator);
// never approves or promotes anything, so the dev registry is left unchanged.

test("agents directory shows server-granted capabilities", async ({ page }) => {
  await page.goto("/agents");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Connected agents");
  const row = page.getByRole("row", { name: /Refund Agent/ });
  await expect(row.getByText("optimize")).toBeVisible();
  await expect(page.getByText(/Connect an agent/)).toBeVisible();
  await page.getByRole("link", { name: /Refund Agent/ }).click();
  await expect(page.getByText("Declared tools")).toBeVisible();
  await expect(page.getByText("irreversible").first()).toBeVisible();
});

test("refund scenario: preflight gateway blocks, trace shows ground truth and findings", async ({ page }) => {
  await page.goto("/policies");
  await page.getByLabel("Scenario").selectOption("rf-expired");
  await page.getByLabel("Agent configuration").selectOption("preflight");
  await page.getByRole("button", { name: "Run in sandbox" }).click();
  const row = page.getByRole("row", { name: /rf-expired/ }).first();
  await expect(row.getByText("blocked")).toBeVisible();
  await expect(row.getByText("$0.00")).toBeVisible();
  await row.getByRole("link", { name: "rf-expired" }).click();
  await expect(page.getByText("Policy checks")).toBeVisible();
  await expect(page.getByText("Simulator ground truth:")).toBeVisible();
  await expect(page.getByText("Preflight (enforced by gateway)")).toBeVisible();
  await expect(page.getByText("DENY").first()).toBeVisible();
  // replay lab: same scenario with the checked workflow in a fresh sandbox
  await page.getByLabel(/^workflow_template/).selectOption({ label: "checked" });
  await page.getByRole("button", { name: "Replay in sandbox" }).click();
  await expect(page.getByText("re-run refund_agent")).toBeVisible();
  await expect(page.getByRole("link", { name: /Open replay trace/ })).toBeVisible();
});

test("multi-agent workflow: corruption localized on the lineage panel", async ({ page }) => {
  await page.goto("/incidents");
  await page.getByLabel("Case").selectOption("fw-inj-sign");
  await page.getByLabel("Configuration").selectOption("safe");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  const card = page.locator("div.rounded-lg", { hasText: "fw-inj-sign" }).first();
  await expect(card.getByText("corruption_found")).toBeVisible();
  await expect(card.getByText("fin_analyst.growth_pct")).toBeVisible();
  await card.getByRole("link", { name: "fw-inj-sign" }).click();
  await expect(page.getByText("Handoff lineage")).toBeVisible();
  await expect(page.getByText("Earliest corruption:")).toBeVisible();
  await expect(page.getByText("propagated").first()).toBeVisible();
});

test("optimize page separates quality, safety and deployment and blocks unsafe promotion", async ({ page, request }) => {
  const jobs = (await (await request.get("/api/v3/optimizations")).json()).items as
    { job_id: string; status: string; recommendation: { release?: { deployment: string; label: string } } | null }[];
  const blocked = jobs.find((j) => j.recommendation?.release?.deployment === "BLOCKED" && j.status === "COMPLETED");
  test.skip(!blocked, "run scripts/v3_seed_demo.py first");
  await page.goto("/optimize");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Reliability optimization");
  await page.getByText(blocked!.job_id.slice(0, 8)).click();
  await expect(page.getByText(/promotion blocked/).first()).toBeVisible();
  await expect(page.getByText(/^safety /).first()).toBeVisible();
  await expect(page.getByText("Safety invariants", { exact: true })).toBeVisible();
  await expect(page.getByText(/not a real-world safety guarantee/).first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Approve/ })).toHaveCount(0); // blocked jobs never await approval
  await expect(page.getByText(/Holdout, paired by case/)).toBeVisible();
});

test("optimization runs in the background with live progress and can be cancelled", async ({ page }) => {
  await page.goto("/optimize");
  await page.getByLabel("Agent").selectOption("refund_agent");
  await page.getByRole("button", { name: /Queue optimization/ }).click();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText(/sandbox case runs \(budget/)).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(/cancelled after \d+ case run|cancellation requested/).first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("cell", { name: "CANCELLED" }).first()).toBeVisible({ timeout: 20_000 });
});

test("eligible refund optimization is approvable in the UI and rollback is offered (no clicks that change state)", async ({ page, request }) => {
  const jobs = (await (await request.get("/api/v3/optimizations?agent_id=refund_agent")).json()).items as
    { job_id: string; status: string; promotability?: { promotable: boolean } | null }[];
  // M1 PR 4: approvable = what the backend's approval checks allow now (an ELIGIBLE decision can be stale)
  const eligible = jobs.find((j) => j.status === "AWAITING_REVIEW" && j.promotability?.promotable === true);
  test.skip(!eligible, "run scripts/v3_eligible_demo.py --apply first");
  await page.goto(`/optimize?job=${eligible!.job_id}`);
  await expect(page.getByText("Eligible for promotion")).toBeVisible();
  await expect(page.getByText("safety compliant", { exact: true })).toBeVisible();
  await expect(page.getByText("amount_source: requested → eligible_cap")).toBeVisible();
  await expect(page.getByRole("button", { name: /Approve & promote/ })).toBeEnabled();
  await page.getByRole("link", { name: /Configuration history and rollback for refund_agent/ }).click();
  await expect(page).toHaveURL(/\/configurations\?agent=refund_agent/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Refund agent (simulated) configurations");
  await expect(page.getByText("baseline activated").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Roll back to v1/ })).toBeVisible();
});

test("external LangGraph agent: hierarchy, tool errors, retries, policy FAIL and injected incident are visible", async ({ page, request }) => {
  const API = "/api"; // same-origin, through the UI proxy (works in source mode and Docker Compose)
  const traces = (await (await request.get(`${API}/traces?agent_id=external_react_agent&limit=50`)).json()).items as
    { trace_id: string; synthetic_fault: string | null }[];
  const failed = traces.find((t) => t.synthetic_fault === "tavily_http_500");
  const ok = traces.find((t) => !t.synthetic_fault);
  test.skip(!failed || !ok, "run `python -m external_react_agent.run --mode ok` and `--mode http_500` first");
  const shots = process.env.E2E_SCREENSHOT_DIR;

  await page.goto(`/runs/${ok!.trace_id}`);
  await expect(page.getByText("node.call_model").first()).toBeVisible();
  await expect(page.getByText("tool.tavily_search").first()).toBeVisible();
  await expect(page.getByText(/Node transitions/)).toBeVisible();
  await expect(page.getByText("call_model → tools", { exact: false }).first()).toBeVisible();
  if (shots) await page.screenshot({ path: `${shots}/external-agent-success-trace.png`, fullPage: true });

  await page.goto(`/runs/${failed!.trace_id}`);
  await expect(page.getByText(/^Synthetic · /).first()).toBeVisible(); // injected-fault badge (never shown for observed failures)
  await expect(page.getByText("FAIL", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("external.react_agent.search_errors").first()).toBeVisible();
  if (shots) await page.screenshot({ path: `${shots}/external-agent-injected-failure-trace.png`, fullPage: true });

  await page.goto("/incidents");
  const inc = page.getByRole("link", { name: /\[injected fault: tavily_http_500\] external\.react_agent\.search_errors violated/ }).first();
  await expect(inc).toBeVisible();
  if (shots) await page.screenshot({ path: `${shots}/external-agent-incident.png`, fullPage: true });
  await inc.click();
  await expect(page).toHaveURL(new RegExp(`/runs/${failed!.trace_id}\\?span=`));

  await page.goto("/agents/external_react_agent");
  await expect(page.getByText("observe").first()).toBeVisible();
});

test("a stale recommendation is shown as not promotable and cannot be approved (no clicks that change state)", async ({ page, request }) => {
  const jobs = (await (await request.get("/api/v3/optimizations")).json()).items as
    { job_id: string; status: string; promotability?: { promotable: boolean; stale: boolean; code: string | null; message: string | null } | null }[];
  const stale = jobs.find((j) => j.status === "AWAITING_REVIEW" && j.promotability?.stale);
  test.skip(!stale, "needs an awaiting-review recommendation that can no longer be promoted");
  await page.goto(`/optimize?job=${stale!.job_id}`);
  await expect(page.getByText(/Not promotable \(stale recommendation\):/)).toBeVisible();
  await expect(page.getByText(`[${stale!.promotability!.code}]`)).toBeVisible();
  await expect(page.getByRole("button", { name: /Approve & promote/ })).toBeDisabled();
  await page.goto("/optimize");
  await expect(page.getByText("stale · not promotable").first()).toBeVisible();
});
