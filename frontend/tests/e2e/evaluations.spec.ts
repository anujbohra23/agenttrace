// W2: evaluations, comparisons and failure analysis against a running production UI and API.
//
// Read-only: it uses existing evaluation, scoring, verdict and experiment records (for example the A/B/C/D ablation)
// and never creates, scores, approves or runs anything. Each test skips when the records it needs are absent.

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

interface Xp { id: string; status: string; evaluation: { id: string } | null; dataset: { version_id: string }; gate: { id: string };
  baseline_config: { name: string }; candidate_config: { name: string };
  results: { gate_verdict: { verdict: string | null; verdict_id: string | null } } | null }

const signed = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(3)}`;

async function experiments(request: APIRequestContext): Promise<Xp[]> {
  const r = await request.get("/api/v3/improvement-experiments?limit=50&status=COMPLETED");
  return r.ok() ? ((await r.json()) as { items: Xp[] }).items.filter((x) => x.evaluation) : [];
}

function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  return errors;
}

test("list to detail: role, server metrics and evaluator rows", async ({ page, request }) => {
  const errors = watchErrors(page);
  const list = await (await request.get("/api/v3/evaluations?limit=1")).json() as { items: { id: string }[]; total: number };
  test.skip(!list.items.length, "no evaluation recorded");
  await page.goto("/agent-evaluations");
  await expect(page.getByRole("navigation", { name: "Evaluation pages" })).toContainText(`of ${list.total}`);
  await page.getByTestId(`evaluation-${list.items[0].id}`).getByRole("link").first().click();
  await expect(page).toHaveURL(new RegExp(`/agent-evaluations/${list.items[0].id}$`));
  await expect(page.getByText(/(development|held-out) dataset · v\d+/)).toBeVisible();
  await expect(page.getByTestId("quality-panel")).toBeVisible();
  expect(errors).toEqual([]);
});

test("failure drill-down: interventions and failing evaluators lead to the W1 trace", async ({ page, request }) => {
  let target: string | null = null;
  for (const x of await experiments(request)) {
    const i = await (await request.get(`/api/v3/evaluations/${x.evaluation!.id}/interventions`)).json() as { items?: unknown[] };
    if (i.items?.length) { target = x.evaluation!.id; break; }
  }
  test.skip(!target, "no evaluation with recorded guardrail decisions");
  await page.goto(`/agent-evaluations/${target}`);
  const items = page.getByTestId("interventions-items");
  await expect(items).toBeVisible();
  await expect(page.getByTestId("interventions-summary")).toBeVisible();
  await expect(items).not.toContainText(/legitimate/);
  const explorer = page.getByTestId("failure-explorer");
  await explorer.getByRole("button").filter({ hasText: /failing run/ }).first().click();
  await explorer.getByRole("link", { name: "open trace" }).first().click();
  await expect(page).toHaveURL(/\/runs\/[0-9a-f]{32}$/);
  await expect(page.getByRole("heading", { name: "Execution timeline" })).toBeVisible();
});

for (const theme of ["dark", "light"] as const) {
  test(`a recorded verdict opens in the workspace with the same decision and interval (${theme})`, async ({ page, request, context, baseURL }) => {
    await context.addCookies([{ name: "agenttrace-theme", value: theme, url: baseURL! }]);
    const x = (await experiments(request)).find((i) => i.results?.gate_verdict.verdict_id);
    test.skip(!x, "no experiment with a recorded verdict");
    const vid = x!.results!.gate_verdict.verdict_id!;
    const v = await (await request.get(`/api/v3/verdicts/${vid}`)).json() as { verdict: string; gate: { version: number };
      metrics: { comparison: { ci: [number, number] | null; mean_delta: number | null } } };
    await page.goto(`/agent-evaluations/verdicts/${vid}`);
    await page.getByRole("link", { name: "Open in comparison workspace" }).click();
    const banner = page.getByTestId("gate-banner");
    await expect(banner).toHaveAttribute("data-verdict", v.verdict);
    await expect(page.getByTestId("pinned-gate-version")).toContainText(`gate version ${v.gate.version}`);
    await expect(banner.getByRole("link", { name: "recorded verdict" })).toHaveAttribute("href", `/agent-evaluations/verdicts/${vid}`);
    const ci = v.metrics.comparison.ci;
    if (ci) await expect(page.getByTestId("effect")).toContainText(`[${signed(ci[0])}, ${signed(ci[1])}]`);
    const mean = v.metrics.comparison.mean_delta;
    if (v.verdict !== "PASS" && mean !== null && mean > 0) await expect(banner.getByTestId("no-override")).toBeVisible();
    await expect(page.getByTestId("release-eligibility")).toContainText("not eligible from a comparison");
    const bannerBox = (await banner.boundingBox())!;
    const effectBox = (await page.getByTestId("effect").boundingBox())!;
    expect(bannerBox.y).toBeLessThan(effectBox.y); // the gate decision comes before the effect estimate
  });
}

test("comparing candidates from two separate experiments shows the server's preview", async ({ page, request }) => {
  const xs = await experiments(request);
  const pair = xs.flatMap((a, i) => xs.slice(i + 1).map((b) => [b, a] as const))
    .find(([a, b]) => a.dataset.version_id === b.dataset.version_id && a.gate.id === b.gate.id);
  test.skip(!pair, "no two completed experiments on the same dataset and gate");
  const [a, b] = pair!;
  const base = `${a.evaluation!.id}:${a.candidate_config.name}`, cand = `${b.evaluation!.id}:${b.candidate_config.name}`;
  const api = await request.get(`/api/v3/comparisons/preview?gate_id=${a.gate.id}&baseline=${base}&candidate=${cand}`);
  test.skip(api.status() !== 200, `the preview is refused here (${api.status()})`);
  const p = await api.json() as { verdict: string; metrics: { comparison: { ci: [number, number] | null } } };
  await page.goto(`/agent-evaluations/compare?baseline=${base}&candidate=${cand}&gate=${a.gate.id}`);
  await expect(page.getByTestId("compatibility")).toContainText("separate executions");
  await expect(page.getByTestId("gate-banner")).toHaveAttribute("data-verdict", p.verdict);
  if (p.metrics.comparison.ci) {
    const [lo, hi] = p.metrics.comparison.ci;
    await expect(page.getByTestId("effect")).toContainText(`[${signed(lo)}, ${signed(hi)}]`);
  }
  await expect(page.getByTestId("pairs")).toBeVisible();
  await expect(page.getByText("preview · not recorded")).toBeVisible();
});

test("incompatible sides are not compared", async ({ page, request }) => {
  const xs = await experiments(request);
  const pair = xs.flatMap((a, i) => xs.slice(i + 1).map((b) => [a, b] as const)).find(([a, b]) => a.dataset.version_id !== b.dataset.version_id);
  test.skip(!pair, "no two experiments on different dataset versions");
  const [a, b] = pair!;
  let previews = 0;
  page.on("request", (r) => { if (r.url().includes("/api/v3/comparisons/preview")) previews += 1; });
  await page.goto(`/agent-evaluations/compare?baseline=${a.evaluation!.id}:${a.baseline_config.name}&candidate=${b.evaluation!.id}:${b.candidate_config.name}&gate=${a.gate.id}`);
  await expect(page.getByTestId("compatibility")).toContainText("Not comparable: different dataset versions");
  await expect(page.getByText("These sides are not compared")).toBeVisible();
  expect(previews).toBe(0);
});

test("keyboard: from an evaluation to its comparison", async ({ page, request }) => {
  const xs = await experiments(request);
  test.skip(!xs.length, "no experiment evaluation");
  await page.goto(`/agent-evaluations/${xs[0].evaluation!.id}`);
  const link = page.getByTestId("compare-link");
  await link.focus();
  await expect(link).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/agent-evaluations\/compare\?baseline=/);
  await expect(page.getByRole("heading", { name: "Compare configurations", level: 1 })).toBeVisible();
});

test("mobile: list, detail and comparison fit without horizontal scrolling", async ({ page, request }) => {
  const xs = await experiments(request);
  test.skip(!xs.length, "no experiment evaluation");
  await page.setViewportSize({ width: 390, height: 844 });
  const x = xs.find((i) => i.results?.gate_verdict.verdict_id) ?? xs[0];
  for (const path of ["/agent-evaluations", `/agent-evaluations/${x.evaluation!.id}`,
    `/agent-evaluations/compare?baseline=${x.evaluation!.id}:${x.baseline_config.name}&candidate=${x.evaluation!.id}:${x.candidate_config.name}&gate=${x.gate.id}`]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), path).toBeLessThanOrEqual(1);
  }
});

test("refusals are shown as authorization errors, not as empty results", async ({ page, request }) => {
  const xs = await experiments(request);
  test.skip(!xs.length, "no experiment evaluation");
  const x = xs[0];
  await page.route(/\/api\/v3\/comparisons\/preview/, (r) => r.fulfill({ status: 403, contentType: "application/json",
    body: JSON.stringify({ error: { code: "forbidden", message: "API key lacks the 'read' scope", details: null } }) }));
  await page.goto(`/agent-evaluations/compare?baseline=${x.evaluation!.id}:${x.baseline_config.name}&candidate=${x.evaluation!.id}:${x.candidate_config.name}&gate=${x.gate.id}`);
  await expect(page.getByTestId("comparison-error")).toContainText("Comparison not available");
  await expect(page.getByTestId("comparison-error")).toContainText("lacks the 'read' scope");
  await page.route(/\/api\/v3\/evaluations\?/, (r) => r.fulfill({ status: 403, contentType: "application/json",
    body: JSON.stringify({ error: { code: "forbidden", message: "API key lacks the 'read' scope", details: null } }) }));
  await page.goto("/agent-evaluations");
  await expect(page.getByRole("alert").first()).toContainText("lacks the 'read' scope");
});
