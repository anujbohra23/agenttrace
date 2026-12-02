// W4: release readiness and configuration history against a running production UI and API. Read-only. Without I5
// records, readiness must show nothing eligible or released (plan acceptance check); configuration history must show
// recorded lineage and diffs only where settings are recorded.

import { expect, test, type APIRequestContext } from "@playwright/test";

interface Cfg { config_hash: string; parents: string[]; settings: Record<string, unknown> | null; released: boolean; origins: { kind: string }[] }

async function agentWithConfigs(request: APIRequestContext): Promise<{ agent: string; items: Cfg[] } | null> {
  const agents = await (await request.get("/api/v3/agents")).json() as { items: { agent_id: string }[] };
  for (const a of agents.items) {
    const h = await (await request.get(`/api/v3/agents/${encodeURIComponent(a.agent_id)}/configurations`)).json() as { items: Cfg[] };
    if (h.items?.some((c) => c.parents.length)) return { agent: a.agent_id, items: h.items };
  }
  return null;
}

for (const theme of ["dark", "light"] as const) {
  test(`readiness never shows eligible or released without an I5 record (${theme})`, async ({ page, request, context, baseURL }) => {
    await context.addCookies([{ name: "agenttrace-theme", value: theme, url: baseURL! }]);
    const rp = await (await request.get("/api/v3/release-proposals")).json() as { items: { released_configuration_id: string | null; status: string }[] };
    const vs = await (await request.get("/api/v3/heldout-validations")).json() as { items: { release_eligible: boolean }[] };
    await page.goto("/release");
    await expect(page.getByRole("heading", { name: "Release readiness", level: 1 })).toBeVisible();
    const proposals = page.getByTestId("release-proposals");
    await expect(proposals).toBeVisible();
    if (!rp.items.length) await expect(proposals).toContainText("No release proposals");
    const released = rp.items.filter((p) => p.released_configuration_id).length;
    await expect(page.getByText("recorded as released", { exact: true })).toHaveCount(released);
    const eligible = vs.items.filter((v) => v.release_eligible).length;
    await expect(page.getByTestId("validations").getByText("eligible", { exact: true })).toHaveCount(eligible);
  });
}

test("configuration history: recorded lineage, diffs and origins link to their records", async ({ page, request }) => {
  const found = await agentWithConfigs(request);
  test.skip(!found, "no agent with recorded configuration lineage");
  const child = found!.items.find((c) => c.parents.length && c.settings && found!.items.find((p) => p.config_hash === c.parents[0])?.settings)
    ?? found!.items.find((c) => c.parents.length)!;
  await page.goto(`/configurations/history?agent=${encodeURIComponent(found!.agent)}&hash=${child.config_hash}`);
  await expect(page.getByTestId("config-history")).toContainText(`${found!.items.length} configuration`);
  const row = page.getByTestId(`config-${child.config_hash.slice(0, 12)}`);
  await expect(row).toContainText("Derived from");
  const parent = found!.items.find((p) => p.config_hash === child.parents[0]);
  if (child.settings && parent?.settings) await expect(row.getByTestId("diff")).toBeVisible();
  else await expect(row.getByTestId("diff-unavailable")).toBeVisible();
  await expect(page.getByText("recorded as released", { exact: true })).toHaveCount(found!.items.filter((c) => c.released).length);
  const link = row.getByRole("link").filter({ hasText: /experiment|evaluated|proposed/ }).first();
  const href = await link.getAttribute("href");
  await link.click();
  await expect(page).toHaveURL(new RegExp(href!.replace(/[?]/g, "\\?")));
});

test("agent page links to configuration history and release readiness; keyboard", async ({ page, request }) => {
  const found = await agentWithConfigs(request);
  test.skip(!found, "no agent with recorded configuration lineage");
  await page.goto(`/agents/${encodeURIComponent(found!.agent)}`);
  const link = page.locator("main").getByRole("link", { name: "Configuration history" }); // not the sidebar entry
  await link.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/configurations/history\\?agent=${found!.agent}`));
  await expect(page.getByTestId("config-history")).toBeVisible();
});

test("mobile layout and refusals", async ({ page, request }) => {
  const found = await agentWithConfigs(request);
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ["/release", ...(found ? [`/configurations/history?agent=${encodeURIComponent(found.agent)}`] : [])]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), path).toBeLessThanOrEqual(1);
  }
  await page.route(/\/api\/v3\/release-proposals/, (r) => r.fulfill({ status: 403, contentType: "application/json",
    body: JSON.stringify({ error: { code: "forbidden", message: "runner keys cannot use this endpoint", details: null } }) }));
  await page.goto("/release");
  await expect(page.getByText("You can't view release proposals")).toBeVisible();
});
