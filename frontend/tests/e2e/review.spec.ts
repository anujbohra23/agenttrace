// W3: the improvement review workspace against a running production UI and API. Read-only: it uses existing
// proposals, diagnoses, experiments and loops and never reviews, approves or runs anything. Skips when records are absent.

import { expect, test, type APIRequestContext } from "@playwright/test";

interface Item { id: string; title: string; screen_status: string; experiment_count: number; generation: { id: string } }
interface Xp { id: string; status: string; results: { measured_outcome: string | null; gate_verdict: { verdict: string | null } } | null }

async function queue(request: APIRequestContext, q = ""): Promise<{ items: Item[]; total: number }> {
  const r = await request.get(`/api/v3/proposals?limit=100${q}`);
  return r.ok() ? r.json() : { items: [], total: 0 };
}

for (const theme of ["dark", "light"] as const) {
  test(`review queue: server totals, URL filters and proposal provenance (${theme})`, async ({ page, request, context, baseURL }) => {
    await context.addCookies([{ name: "agenttrace-theme", value: theme, url: baseURL! }]);
    const all = await queue(request);
    test.skip(!all.total, "no proposals recorded");
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto("/improve");
    await expect(page.getByRole("tab", { name: "Review queue" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("review-queue")).toContainText(`of ${all.total}`);
    await page.getByLabel("Screening").selectOption("VALID");
    await expect(page).toHaveURL(/screen=VALID/);
    const valid = await queue(request, "&screen_status=VALID");
    if (valid.total) await expect(page.getByTestId("review-queue")).toContainText(`of ${valid.total}`);
    else await expect(page.getByText("No proposals match")).toBeVisible();
    const withX = all.items.find((p) => p.experiment_count > 0) ?? all.items[0];
    await page.goto(`/agent-evaluations/proposals/${withX.generation.id}`);
    const chain = page.getByTestId("provenance-chain").first();
    await expect(chain).toBeVisible();
    for (const stage of ["evaluation", "diagnosis", "generation", "proposal"]) {
      await expect(chain.locator(`[data-stage="${stage}"]`)).toHaveAttribute("data-state", "recorded");
    }
    if (withX.experiment_count === 0) await expect(chain.locator('[data-stage="experiment"]')).toContainText("None yet");
    expect(errors).toEqual([]);
  });
}

test("review authorization labels match the API and are never upgraded", async ({ page, request }) => {
  const reviewed = (await queue(request)).items.find((p) => p.screen_status === "VALID");
  test.skip(!reviewed, "no valid proposal recorded");
  const g = await (await request.get(`/api/v3/proposal-generations/${reviewed!.generation.id}`)).json() as {
    proposals: { id: string; review_authorization: { status: string } }[] };
  await page.goto(`/agent-evaluations/proposals/${reviewed!.generation.id}`);
  for (const p of g.proposals) {
    const kind = { self_review: "self", independent: "independent", unverified: "unverified", unknown: "unknown" }[p.review_authorization.status];
    if (kind) await expect(page.locator(`[data-review="${kind}"]`).first()).toBeVisible();
  }
  if (!g.proposals.some((p) => p.review_authorization.status === "independent")) {
    await expect(page.locator('[data-review="independent"]')).toHaveCount(0);
  }
});

test("an IMPROVED experiment under a failing gate is shown as a failed gate", async ({ page, request }) => {
  const xs = await (await request.get("/api/v3/improvement-experiments?limit=50")).json() as { items: Xp[] };
  const x = xs.items.find((i) => i.results?.measured_outcome === "IMPROVED" && i.results.gate_verdict.verdict && i.results.gate_verdict.verdict !== "PASS");
  test.skip(!x, "no IMPROVED experiment with a non-passing gate");
  await page.goto("/improve?tab=experiments");
  await expect(page.getByTestId(`experiment-${x!.id}`).getByTestId("improvement-blocked")).toContainText("not a release candidate");
  await page.goto(`/agent-evaluations/experiments/${x!.id}`);
  await expect(page.getByTestId("improvement-blocked")).toBeVisible();
});

test("diagnoses and loops tabs, keyboard tab switching", async ({ page, request }) => {
  const d = await (await request.get("/api/v3/agent-diagnoses?limit=1")).json() as { total: number };
  await page.goto("/improve");
  const tab = page.getByRole("tab", { name: "Diagnoses" });
  await tab.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/tab=diagnoses/);
  const panel = page.getByTestId("diagnoses-tab");
  await expect(panel).toBeVisible();
  if (d.total) await expect(panel).toContainText(`of ${d.total}`);
  await expect(panel).toContainText("advisory");
  await page.getByRole("tab", { name: "Loops" }).click();
  await expect(page.getByTestId("loops-tab")).toBeVisible();
});

test("approval actions are disabled without the approve scope", async ({ page, request }) => {
  const p = (await queue(request, "&review_status=PROPOSED&screen_status=VALID")).items[0];
  test.skip(!p, "no proposal awaiting review");
  await page.route(/\/api\/auth\/me/, (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
    mode: "token", authenticated: true, role: null, workspace_id: "default", user: null, scopes: ["read"], can_admin: false, session: null,
    principal: "key:viewer", features: { demo_agents: true } }) }));
  await page.goto(`/agent-evaluations/proposals/${p.generation.id}`);
  const approve = page.getByRole("button", { name: "Approve for experiment" }).first();
  await expect(approve).toBeDisabled();
  await expect(approve).toHaveAttribute("data-denied", "true");
});

test("mobile layout and refusals", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ["/improve", "/improve?tab=diagnoses", "/improve?tab=experiments", "/improve?tab=loops"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), path).toBeLessThanOrEqual(1);
  }
  await page.route(/\/api\/v3\/proposals\?/, (r) => r.fulfill({ status: 403, contentType: "application/json",
    body: JSON.stringify({ error: { code: "forbidden", message: "API key lacks the 'read' scope", details: null } }) }));
  await page.goto("/improve");
  await expect(page.getByText("You can't view proposals")).toBeVisible();
});
