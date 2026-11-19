import { expect, test } from "@playwright/test";

const API = "http://127.0.0.1:8000/api";

async function recommendedJob(request: import("@playwright/test").APIRequestContext) {
  const jobs = (await (await request.get(`${API}/autopilot/jobs`)).json()).items as { job_id: string; decision: string | null; target_case_key: string }[];
  return jobs.find((j) => j.decision === "RECOMMEND") ?? null;
}

test("Autopilot overview explains itself and lists persisted jobs", async ({ page }) => {
  await page.goto("/autopilot");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(/Observe → Diagnose → Improve → Verify → Approve/);
  await expect(page.getByText("Optimization jobs").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Investigate & improve/ })).toBeDisabled(); // nothing selected yet
});

test("job workspace shows stages, hypotheses, candidates and an evidence-gated recommendation", async ({ page, request }) => {
  const job = await recommendedJob(request);
  test.skip(!job, "needs a completed Autopilot job with a recommendation");
  await page.goto(`/autopilot/jobs/${job!.job_id}`);
  await expect(page.getByRole("list", { name: "Optimization stages" })).toBeVisible();
  await expect(page.getByText("Held-out validation").first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Hypotheses", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Candidates", exact: true })).toBeVisible();
  await expect(page.getByText(/^Policy gates \(/)).toBeVisible();
  await expect(page.getByText(/non-inferiority/).first()).toBeVisible(); // honest caveat derived from evidence
  await page.getByRole("link", { name: "compare" }).first().click();
  await expect(page).toHaveURL(/\/autopilot\/replays\//);
  await expect(page.getByText("Counterfactual", { exact: true })).toBeVisible();
  await expect(page.getByText(/not evidence that the change improves/)).toBeVisible();
});

test("failed trace offers Investigate & Improve and a counterfactual replay", async ({ page, request }) => {
  const job = await recommendedJob(request);
  test.skip(!job, "needs an Autopilot job");
  const detail = await (await request.get(`${API}/autopilot/jobs/${job!.job_id}`)).json();
  await page.goto(`/runs/${detail.source_trace_id}`);
  await expect(page.getByText("Replay & improve")).toBeVisible();
  await page.getByRole("link", { name: /Investigate & Improve/ }).click();
  await expect(page).toHaveURL(new RegExp(`/autopilot\\?trace=${detail.source_trace_id}`));
  await expect(page.getByLabel("Target failed execution")).toHaveValue(detail.source_trace_id);
});

test("configuration history shows the active version and audit log", async ({ page }) => {
  await page.goto("/configurations");
  await expect(page.getByText(/Active: v\d+/)).toBeVisible();
  await expect(page.getByText("Audit log")).toBeVisible();
});

// These mutate the active configuration; run deliberately: E2E_PROMOTION=approve, then E2E_PROMOTION=rollback.
test("human approval promotes the recommended configuration", async ({ page, request }) => {
  test.skip(process.env.E2E_PROMOTION !== "approve", "set E2E_PROMOTION=approve");
  const jobs = ((await (await request.get(`${API}/autopilot/jobs?status=AWAITING_REVIEW`)).json()).items as
    { job_id: string; promotability?: { promotable: boolean } | null }[]).filter((j) => j.promotability?.promotable === true);
  test.skip(jobs.length === 0, "needs a promotable job awaiting review");
  const before = await (await request.get(`${API}/agents/research_agent/active-configuration`)).json();
  page.on("dialog", (d) => d.accept());
  await page.goto(`/autopilot/jobs/${jobs[0].job_id}`);
  await page.getByPlaceholder(/Reason/).fill("Approve real Autopilot recommendation (multi-09, enumerate_specifics)");
  await page.getByRole("button", { name: /Approve and promote/ }).click();
  await expect(page.getByText(/Approved by local-user/)).toBeVisible({ timeout: 15_000 });
  const after = await (await request.get(`${API}/agents/research_agent/active-configuration`)).json();
  expect(after.version).toBeGreaterThan(before.version);
  expect(after.source).toBe("optimization");
  await page.goto("/playground");
  await expect(page.getByText(new RegExp(`active configuration v${after.version}`))).toBeVisible();
  await page.goto("/configurations");
  await expect(page.getByText(new RegExp(`Active: v${after.version}`))).toBeVisible();
});

test("rollback restores the previously approved configuration", async ({ page, request }) => {
  test.skip(process.env.E2E_PROMOTION !== "rollback", "set E2E_PROMOTION=rollback");
  const hist = await (await request.get(`${API}/agents/research_agent/configurations`)).json();
  const target = hist.versions.find((v: { is_active: boolean; was_approved: boolean; source: string }) => !v.is_active && v.was_approved && v.source === "baseline");
  test.skip(!target, "needs a previously approved baseline version");
  page.on("dialog", (d) => d.accept());
  await page.goto("/configurations");
  await page.getByRole("button", { name: new RegExp(`Roll back to v${target.version}`) }).click();
  await expect(page.getByText(new RegExp(`Active: v${target.version}`))).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(/rolled back/).first()).toBeVisible();
});
