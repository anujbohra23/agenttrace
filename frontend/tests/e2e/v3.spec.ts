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

test("optimize page shows a job with paired holdout and gates", async ({ page, request }) => {
  const jobs = (await (await request.get("http://127.0.0.1:8000/api/v3/optimizations")).json()).items as { job_id: string }[];
  test.skip(!jobs.length, "run scripts/v3_seed_demo.py first");
  await page.goto("/optimize");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Reliability optimization");
  await page.getByText(jobs[0].job_id.slice(0, 8)).click();
  await expect(page.getByText("Decision gates")).toBeVisible();
  await expect(page.getByText(/Holdout, paired by case/)).toBeVisible();
  await expect(page.getByText("holdout_non_inferiority", { exact: true }).first()).toBeVisible();
});
