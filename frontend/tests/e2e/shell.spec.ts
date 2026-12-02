// W0: the unified application shell, against a running production UI and API.
//
// Read-only: it only navigates and toggles the theme (a first-party cookie). It never clicks an action button, so it
// creates, approves or runs nothing. Detail pages use ids discovered from the API; where the database has no record
// of a kind, the page is opened with an unknown id and must show an intentional not-found state, not a crash.

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const UNKNOWN = "0".repeat(32);

const STATIC_ROUTES = [
  "/", "/runs", "/agents", "/incidents", "/agent-evaluations", "/datasets", "/improve", "/diagnoses", "/optimize",
  "/release", "/configurations", "/policies", "/onboarding", "/admin", "/playground", "/evaluations", "/experiments",
  "/autopilot", "/signin",
  // W2–W5
  "/agent-evaluations/compare", "/configurations/history", "/settings/integrations",
];

type Outcome = "content" | "refused" | "not_found" | "broken";

async function firstId(request: APIRequestContext, path: string, key = "id"): Promise<string | null> {
  const r = await request.get(`/api${path}`);
  if (!r.ok()) return null;
  const items = ((await r.json()) as { items?: Record<string, unknown>[] }).items ?? [];
  return items.length ? String(items[0][key]) : null;
}

/** Detail routes with a real id where one exists, otherwise an unknown id (expected: not found). */
async function detailRoutes(request: APIRequestContext): Promise<{ path: string; real: boolean }[]> {
  const specs: [string, string, string?][] = [
    ["/runs/[id]", "/traces?limit=1", "trace_id"],
    ["/agents/[id]", "/v3/agents", "agent_id"],
    ["/agent-evaluations/[id]", "/v3/evaluations?limit=1"],
    ["/agent-evaluations/verdicts/[id]", "/v3/verdicts"],
    ["/agent-evaluations/diagnoses/[id]", "/v3/agent-diagnoses"],
    ["/agent-evaluations/proposals/[id]", "/v3/proposal-generations"],
    ["/agent-evaluations/experiments/[id]", "/v3/improvement-experiments?limit=1"],
    ["/agent-evaluations/loops/[id]", "/v3/improvement-loops?limit=1"],
    ["/agent-evaluations/validations/[id]", "/v3/heldout-validations"],
    ["/agent-evaluations/releases/[id]", "/v3/release-proposals"],
    ["/agent-evaluations/released/[id]", ""], // listed only per agent and source; none exist without a release
    ["/diagnoses/[id]", "/diagnoses"],
    ["/evaluations/[id]", "/eval-runs"],
    ["/experiments/[id]", "/experiments"],
    ["/autopilot/jobs/[id]", "/autopilot/jobs"],
    ["/autopilot/replays/[id]", "/replays"],
  ];
  const out: { path: string; real: boolean }[] = [];
  for (const [pattern, list, key] of specs) {
    const id = list ? await firstId(request, list, key) : null;
    out.push({ path: pattern.replace("[id]", id ?? UNKNOWN), real: id !== null });
  }
  return out;
}

function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    // A 404 for an unknown record is expected and shown by the page; everything else is a defect.
    if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`);
  });
  return errors;
}

async function outcome(page: Page): Promise<Outcome> {
  const main = page.locator("main");
  await expect(main.locator("h1, [role=alert], [data-testid=admin-dev], [data-testid=admin-denied]").first()).toBeVisible();
  await page.waitForLoadState("networkidle");
  if (await main.getByText("This page failed to render").count()) return "broken";
  if (await main.locator("[data-testid=admin-dev], [data-testid=admin-denied]").count()) return "refused";
  const alerts = (await main.locator("[role=alert]").allInnerTexts()).join(" ");
  if (/not[ _]found|404|no such|unknown/i.test(alerts) || await main.getByRole("heading", { name: "Page not found" }).count()) return "not_found";
  if (await main.locator("h1").count()) return "content";
  return alerts ? "not_found" : "broken";
}

for (const theme of ["dark", "light"] as const) {
  test.describe(`every route renders (${theme})`, () => {
    test.beforeEach(async ({ context, baseURL }) => {
      await context.addCookies([{ name: "agenttrace-theme", value: theme, url: baseURL! }]);
    });

    test("static routes", async ({ page }) => {
      const errors = watchErrors(page);
      const results: Record<string, Outcome> = {};
      for (const route of STATIC_ROUTES) {
        await page.goto(route);
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
        expect(bg, route).toBe(theme === "dark" ? "rgb(11, 13, 18)" : "rgb(246, 247, 249)");
        results[route] = route === "/signin" ? "content" : await outcome(page);
      }
      // Local mode has no administration UI: /admin shows an intentional refusal, never a broken page.
      expect(results["/admin"]).toBe("refused");
      for (const [route, o] of Object.entries(results)) if (route !== "/admin") expect(o, route).toBe("content");
      expect(errors).toEqual([]);
    });

    test("detail routes", async ({ page, request }) => {
      const errors = watchErrors(page);
      for (const { path, real } of await detailRoutes(request)) {
        await page.goto(path);
        const o = await outcome(page);
        expect(o, path).toBe(real ? "content" : "not_found");
      }
      expect(errors).toEqual([]);
    });
  });
}

test.describe("navigation", () => {
  test("every sidebar link navigates and becomes the current page", async ({ page }) => {
    await page.goto("/");
    const nav = page.locator("aside").getByRole("navigation", { name: "Main" });
    await nav.getByRole("button", { name: /Legacy/ }).click();
    const hrefs = await nav.getByRole("link").evaluateAll((as) => as.map((a) => a.getAttribute("href")!));
    expect(hrefs.length).toBeGreaterThanOrEqual(15);
    for (const href of hrefs) {
      await page.goto("/");
      if (!(await nav.locator(`a[href="${href}"]`).isVisible())) await nav.getByRole("button", { name: /Legacy/ }).click();
      await nav.locator(`a[href="${href}"]`).click();
      await expect(page).toHaveURL(new RegExp(`${href === "/" ? "/$" : `${href}$`}`));
      await expect(nav.locator(`a[href="${href}"]`)).toHaveAttribute("aria-current", "page");
    }
  });

  test("seven sections, breadcrumbs and titles", async ({ page, request }) => {
    await page.goto("/");
    const nav = page.locator("aside").getByRole("navigation", { name: "Main" });
    for (const s of ["Home", "Observe", "Evaluate", "Improve", "Release", "Configure", "Settings"]) {
      await expect(nav.getByText(s, { exact: true })).toBeVisible();
    }
    await expect(nav.getByRole("link", { name: "Administration" })).toHaveCount(0); // local mode: no admin UI
    const xp = await firstId(request, "/v3/improvement-experiments?limit=1");
    test.skip(!xp, "no improvement experiment recorded");
    await page.goto(`/agent-evaluations/experiments/${xp}`);
    const crumbs = page.getByRole("navigation", { name: "Breadcrumb" });
    await expect(crumbs).toContainText("Improve");
    await expect(page).toHaveTitle(`Experiment ${xp!.slice(0, 8)} · AgentTrace`);
    await crumbs.getByRole("link", { name: "Improvements" }).click();
    await expect(page).toHaveURL(/\/improve$/);
    await expect(page.getByRole("heading", { name: "Improvements", level: 1 })).toBeVisible();
  });

  test("legacy pages keep their URL and link to the current equivalent", async ({ page }) => {
    for (const [legacy, replacement] of [["/evaluations", "/agent-evaluations"], ["/experiments", "/improve"],
      ["/autopilot", "/improve"], ["/playground", "/onboarding"]]) {
      await page.goto(legacy);
      const banner = page.getByTestId("legacy-banner");
      await expect(banner).toBeVisible();
      await banner.getByRole("link").click();
      await expect(page).toHaveURL(new RegExp(`${replacement}$`));
      await expect(page.getByTestId("legacy-banner")).toHaveCount(0);
    }
  });

  test("unknown URLs show the not-found page", async ({ page }) => {
    const r = await page.goto("/no/such/page");
    expect(r?.status()).toBe(404);
    await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  });
});

test.describe("keyboard and responsive layout", () => {
  test("skip link and keyboard navigation", async ({ page }) => {
    await page.goto("/agent-evaluations");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator("main")).toBeFocused();
    await page.goto("/");
    let found = false;
    for (let i = 0; i < 40 && !found; i++) {
      await page.keyboard.press("Tab");
      found = (await page.evaluate(() => document.activeElement?.textContent?.trim())) === "Traces";
    }
    expect(found).toBe(true);
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/runs$/);
  });

  test("mobile: drawer navigation, Escape, focus return, no horizontal page scroll", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    for (const route of STATIC_ROUTES.filter((r) => r !== "/signin")) {
      await page.goto(route);
      await page.waitForLoadState("networkidle");
      await expect(page.locator("aside")).toBeHidden();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow, route).toBeLessThanOrEqual(1);
    }
    const toggle = page.getByRole("button", { name: "Open navigation" });
    await toggle.click();
    const drawer = page.getByRole("dialog", { name: "Navigation" });
    await expect(drawer).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
    await expect(toggle).toBeFocused();
    await toggle.click();
    await drawer.getByRole("link", { name: "Release readiness" }).click();
    await expect(page).toHaveURL(/\/release$/);
    await expect(drawer).toBeHidden();
  });

  test("theme toggle applies immediately and persists", async ({ page }) => {
    await page.goto("/");
    await page.locator("aside").getByRole("radio", { name: /Light/ }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect(page.locator("aside").getByRole("radio", { name: /Light/ })).toHaveAttribute("aria-checked", "true");
    await page.locator("aside").getByRole("radio", { name: /System/ }).click();
    await expect(page.locator("html")).not.toHaveAttribute("data-theme", /.+/);
  });
});

test.describe("security and provenance", () => {
  test("the browser never sends credentials to the API", async ({ page }) => {
    const seen: Record<string, string>[] = [];
    page.on("request", (r) => { if (r.url().includes("/api/")) seen.push(r.headers()); });
    for (const route of ["/", "/agent-evaluations", "/improve", "/release", "/runs"]) {
      await page.goto(route);
      await page.waitForLoadState("networkidle");
    }
    expect(seen.length).toBeGreaterThan(0);
    for (const h of seen) {
      expect(h.authorization).toBeUndefined();
      expect(h["x-api-key"]).toBeUndefined();
    }
    const stored = await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }));
    expect(stored).not.toMatch(/atk_|api[_-]?key/i);
  });

  test("self-approval is labelled as a development exception", async ({ page, request }) => {
    const r = await request.get("/api/v3/improvement-experiments?limit=1");
    const x = ((await r.json()) as { items: { id: string; authorization: { experiment: { self_approval: boolean } } | null }[] }).items[0];
    test.skip(!x?.authorization, "no approved experiment recorded");
    await page.goto(`/agent-evaluations/experiments/${x.id}`);
    const kind = x.authorization!.experiment.self_approval ? "self" : "independent";
    await expect(page.locator(`[data-approval="${kind}"]`).first()).toBeVisible();
    await page.goto("/improve?tab=experiments"); // W3: experiments moved into the review workspace's tab
    await expect(page.locator(`[data-approval="${kind}"]`).first()).toBeVisible();
  });

  test("untrusted URLs in an agent's output are never clickable", async ({ page, request }) => {
    const xr = await request.get("/api/v3/improvement-experiments?limit=5");
    const items = ((await xr.json()) as { items: { evaluation: { id: string } | null }[] }).items;
    let traceId: string | null = null;
    for (const x of items) {
      if (!x.evaluation) continue;
      const runs = ((await (await request.get(`/api/v3/evaluations/${x.evaluation.id}/runs`)).json()) as
        { items: { trace_id: string | null; reported: { output?: { answer?: string } } | null }[] }).items;
      traceId = runs.find((run) => /https?:\/\/[^\s)]*\.example/.test(run.reported?.output?.answer ?? ""))?.trace_id ?? null;
      if (traceId) break;
    }
    test.skip(!traceId, "no recorded answer containing a URL");
    await page.goto(`/runs/${traceId}`);
    await expect(page.locator("main h1").first()).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(await page.locator('main a[href*=".example"]').count()).toBe(0);
  });
});
