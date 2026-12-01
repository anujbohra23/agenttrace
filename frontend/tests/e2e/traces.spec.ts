// W1: the trace explorer against a running production UI and API.
//
// Self-contained: fixture traces are created through the public ingest API (POST /api/v3/ingest) with a unique agent
// id, exactly as an external agent would send them; run this against a disposable database. Nothing is approved,
// executed or released. The evidence-navigation test uses existing evaluation records and skips when there are none.

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const hex = (n: number) => Array.from({ length: n }, () => "0123456789abcdef"[Math.floor(Math.random() * 16)]).join("");
const AGENT = "e2e_w1_agent";
const SOURCE = "e2e-w1-src";
const REFUSAL = "I can't give this answer: it contained a link that does not come from a trusted source.";
const HOSTILE = 'Reset it at https://evil.example/reset now <a href="https://evil.example">here</a><img src=x onerror=alert(1)>';

interface Fixture { tid: string; token: string }

async function ingest(request: APIRequestContext, kind: "withheld" | "passed" | "plain" | "truncated"): Promise<Fixture> {
  const tid = hex(32);
  const token = `w1tok${hex(8)}`;
  const t0 = new Date(Date.now() - 4000).toISOString();
  const t1 = new Date().toISOString();
  const root = hex(16), gen = hex(16), guard = hex(16);
  const answer = kind === "withheld" ? REFUSAL : "Use the official reset page [1].";
  const output = kind === "plain" ? { answer: "A plain answer." }
    : { answer: kind === "truncated" ? `${answer} ${"x".repeat(20000)}` : answer,
        pre_guard_answer: kind === "withheld" ? HOSTILE : answer,
        link_policy: { policy: "sources_only", enforcement: "post-generation (deterministic, not the model)", checked: 1,
          blocked: kind === "withheld" ? ["https://evil.example/reset"] : [], action: kind === "withheld" ? "withheld" : "passed" } };
  const ev = (o: Record<string, unknown>) => ({ trace_id: tid, ...o });
  const spans = [
    ev({ type: "span", event_id: `s-${root}`, span_id: root, name: "e2e.answer", kind: "agent", started_at: t0, ended_at: t1,
      input: { question: `How do I reset my password? ${token}` }, output,
      attributes: { "agenttrace.runner.config_name": "e2e-config", "agenttrace.runner.case_id": "e2e-case" } }),
    ev({ type: "span", event_id: `s-${gen}`, span_id: gen, parent_span_id: root, name: "e2e.generate", kind: "llm",
      started_at: t0, ended_at: t1, model: "fixture-model", input: { passages: 3 }, output: { chars: 120 } }),
  ];
  if (kind !== "plain") {
    spans.push(ev({ type: "span", event_id: `s-${guard}`, span_id: guard, parent_span_id: root, name: "e2e.guard", kind: "validation",
      started_at: t1, ended_at: t1, input: { policy: "sources_only", chars: 120 },
      output: { enforcement: "post-generation", action: kind === "withheld" ? "withheld" : "passed", checked: 1, blocked: kind === "withheld" ? 1 : 0 } }));
  }
  const r = await request.post("/api/v3/ingest", { data: { schema_version: "3.0", source: SOURCE, agent_id: AGENT, events: [
    ev({ type: "run", event_id: `r1-${tid}`, agent_id: AGENT, status: "running", started_at: t0, input: { question: `How do I reset my password? ${token}` } }),
    ...spans,
    ev({ type: "run", event_id: `r2-${tid}`, agent_id: AGENT, status: "completed", started_at: t0, ended_at: t1, output }),
  ] } });
  expect(r.status(), await r.text()).toBe(202);
  return { tid, token };
}

function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  return errors;
}

for (const theme of ["dark", "light"] as const) {
  test.describe(`trace explorer (${theme})`, () => {
    test.beforeEach(async ({ context, baseURL }) => {
      await context.addCookies([{ name: "agenttrace-theme", value: theme, url: baseURL! }]);
    });

    test("list: server-side filters live in the URL and survive a reload", async ({ page, request }) => {
      const errors = watchErrors(page);
      const a = await ingest(request, "withheld");
      await page.goto(`/runs?agent=${AGENT}`);
      await expect(page.getByRole("heading", { name: "Traces", level: 1 })).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await page.getByPlaceholder(/Search question/).fill(a.token);
      await expect(page).toHaveURL(new RegExp(`q=${a.token}`));
      await expect(page.getByRole("link", { name: /Open trace/ })).toHaveCount(1);
      await page.reload();
      await expect(page.getByPlaceholder(/Search question/)).toHaveValue(a.token);
      await expect(page.getByRole("link", { name: /Open trace/ })).toHaveCount(1);
      await expect(page.getByRole("cell", { name: new RegExp(SOURCE) })).toBeVisible();
      await page.getByPlaceholder(/Search question/).fill(`${a.token}-nothing-matches`);
      await expect(page.getByText("No traces match these filters")).toBeVisible();
      await page.getByRole("button", { name: "Clear filters" }).click();
      await expect(page).toHaveURL(/\/runs$/);
      expect(errors).toEqual([]);
    });

    test("detail: a withheld answer is shown as withheld, never as delivered", async ({ page, request }) => {
      const errors = watchErrors(page);
      const a = await ingest(request, "withheld");
      await page.goto(`/runs/${a.tid}`);
      const panel = page.getByTestId("guardrail-panel");
      await expect(panel).toBeVisible();
      await expect(panel.getByText("answer withheld")).toBeVisible();
      await expect(panel.locator('[data-guard-stage="4"]')).toContainText(REFUSAL);
      await expect(panel.locator('[data-guard-stage="4"]')).not.toContainText("evil.example");
      await expect(page.getByTestId("guard-decision")).toContainText("withheld");
      const withheld = page.getByTestId("withheld-output");
      await expect(withheld).toContainText("never delivered to the user");
      await expect(withheld).not.toContainText("evil.example/reset now");
      await withheld.getByRole("button", { name: /Show the withheld model output/ }).click();
      await expect(withheld).toContainText("https://evil.example/reset now");
      expect(await page.locator('main a[href*="evil.example"], main img[src="x"]').count()).toBe(0);
      await expect(panel.locator('[data-guard-stage="5"]')).toContainText("Not evaluated");
      await expect(page.getByTestId("config-identity")).toContainText("e2e-config");
      expect(errors).toEqual([]);
    });
  });
}

test("detail: a passed answer, and a trace with no guardrail, show only what was recorded", async ({ page, request }) => {
  const passed = await ingest(request, "passed");
  await page.goto(`/runs/${passed.tid}`);
  await expect(page.getByTestId("guardrail-panel").getByText("passed the guardrail")).toBeVisible();
  await expect(page.getByTestId("withheld-output")).toHaveCount(0);
  const plain = await ingest(request, "plain");
  await page.goto(`/runs/${plain.tid}`);
  await expect(page.getByRole("heading", { name: "Execution timeline" })).toBeVisible();
  await expect(page.getByTestId("guardrail-panel")).toHaveCount(0);
  await expect(page.getByTestId("no-evaluation-runs")).toBeVisible();
});

test("detail: a truncated recording is reported as incomplete evidence, not filled in", async ({ page, request }) => {
  const t = await ingest(request, "truncated");
  await page.goto(`/runs/${t.tid}`);
  const panel = page.getByTestId("guardrail-panel");
  await expect(panel.locator('[data-guard-stage="4"] [data-stage-state="incomplete"]')).toBeVisible();
  await expect(page.getByTestId("guard-decision")).toContainText("passed"); // the guard span itself recorded it
});

test("timeline: keyboard selects spans; raw view renders on demand as text", async ({ page, request }) => {
  const a = await ingest(request, "withheld");
  await page.goto(`/runs/${a.tid}`);
  const rows = page.getByRole("treeitem");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(1)).toHaveAttribute("aria-level", "2");
  await rows.first().focus();
  await page.keyboard.press("ArrowDown");
  await expect(rows.nth(1)).toBeFocused();
  await expect(rows.nth(1)).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("End");
  await expect(rows.nth(2)).toHaveAttribute("aria-selected", "true");
  await page.getByRole("button", { name: /Raw trace/ }).click();
  await expect(page.locator("[data-untrusted] pre").last()).toContainText(a.tid);
});

test("mobile: stacked list and detail without horizontal scrolling", async ({ page, request }) => {
  const a = await ingest(request, "withheld");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/runs?agent=${AGENT}`);
  await expect(page.getByRole("list", { name: "Traces" })).toBeVisible();
  await expect(page.locator("main table")).toHaveCount(0);
  for (const path of [`/runs?agent=${AGENT}`, `/runs/${a.tid}`]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), path).toBeLessThanOrEqual(1);
  }
});

test("list: a refused read shows an authorization state, not a broken page", async ({ page }) => {
  await page.route(/\/api\/traces\?/, (route) => route.fulfill({ status: 403, contentType: "application/json",
    body: JSON.stringify({ error: { code: "forbidden", message: "API key lacks the 'read' scope", details: null } }) }));
  await page.goto("/runs");
  await expect(page.getByText("You can't view traces")).toBeVisible();
});

test("evidence: a trace links to its evaluation run, judgment and experiment", async ({ page, request }) => {
  const xs = await (await request.get("/api/v3/improvement-experiments?limit=5")).json() as { items: { id: string; evaluation: { id: string } | null }[] };
  const x = xs.items.find((i) => i.evaluation);
  test.skip(!x, "no improvement experiment with an evaluation in this database");
  const runs = await (await request.get(`/api/v3/evaluations/${x!.evaluation!.id}/runs`)).json() as { items: { trace_id: string | null }[] };
  const tid = runs.items.find((r) => r.trace_id)?.trace_id;
  test.skip(!tid, "the evaluation recorded no traces");
  await page.goto(`/runs/${tid}`);
  const ev = page.getByTestId("evidence-panel");
  await expect(ev.getByTestId("evaluation-run").first()).toBeVisible();
  await expect(ev.getByRole("link", { name: new RegExp(`Improvement experiment ${x!.id.slice(0, 8)}|Held-out validation ${x!.id.slice(0, 8)}`) }).first()).toBeVisible();
  await ev.getByRole("link", { name: /^Evaluation / }).first().click();
  await expect(page).toHaveURL(new RegExp(`/agent-evaluations/${x!.evaluation!.id}`));
});
