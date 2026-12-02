// W5: end-to-end user journeys across W0–W4, read-only on recorded data (no agent runs, no reviews, no approvals).
// Each journey discovers its records through the API and skips when they are absent.

import { expect, test, type APIRequestContext } from "@playwright/test";

interface Xp { id: string; evaluation: { id: string } | null; results: { gate_verdict: { verdict_id: string | null } } | null;
  baseline_config: { name: string }; candidate_config: { name: string } }

async function experiment(request: APIRequestContext): Promise<Xp | null> {
  const r = await (await request.get("/api/v3/improvement-experiments?limit=20&status=COMPLETED")).json() as { items: Xp[] };
  return r.items.find((x) => x.evaluation && x.results?.gate_verdict.verdict_id) ?? null;
}

test("onboarding → agent and source check → the trace explorer", async ({ page, request }) => {
  const a = await (await request.get("/api/traces?limit=1")).json() as { items: { agent_id: string; source: string | null }[] };
  const t = a.items.find((x) => x.source);
  test.skip(!t, "no trace with a source");
  const st = await (await request.get(`/api/v3/onboarding/status?agent_id=${t!.agent_id}&source=${t!.source}`)).json() as { traces: { count: number } };
  test.skip(!/^[a-z0-9][a-z0-9_.:-]{0,63}$/.test(t!.agent_id) || !/^[a-z0-9][a-z0-9_.:-]{0,63}$/.test(t!.source!), "names outside the onboarding pattern");
  await page.goto("/onboarding");
  await page.getByLabel("Agent id").fill(t!.agent_id);
  await page.getByLabel("Source").fill(t!.source!);
  await page.getByRole("button", { name: "Check" }).click();
  const ingestion = page.getByTestId("ingestion");
  await expect(ingestion).toBeVisible();
  if (st.traces.count > 0) {
    await ingestion.getByRole("link", { name: "open the last trace" }).click();
    await expect(page).toHaveURL(/\/runs\/[0-9a-f]{32}$/);
    await expect(page.getByRole("heading", { name: "Execution timeline" })).toBeVisible();
  }
});

test("trace explorer → evaluation → comparison", async ({ page, request }) => {
  const x = await experiment(request);
  test.skip(!x, "no completed experiment with a verdict");
  const runs = await (await request.get(`/api/v3/evaluations/${x!.evaluation!.id}/runs`)).json() as { items: { trace_id: string | null }[] };
  const tid = runs.items.find((r) => r.trace_id)?.trace_id;
  test.skip(!tid, "the evaluation recorded no traces");
  await page.goto(`/runs/${tid}`);
  await page.getByTestId("evidence-panel").getByRole("link", { name: /^Evaluation / }).first().click();
  await expect(page).toHaveURL(new RegExp(`/agent-evaluations/${x!.evaluation!.id}$`));
  await page.getByTestId("compare-link").click();
  await expect(page).toHaveURL(/\/agent-evaluations\/compare\?/);
  await expect(page.getByRole("heading", { name: "Compare configurations", level: 1 })).toBeVisible();
});

test("evaluation → diagnosis → proposal → experiment → gate verdict → release readiness", async ({ page, request }) => {
  const q = await (await request.get("/api/v3/proposals?limit=100")).json() as { items: { experiment_count: number; generation: { id: string } }[] };
  const p = q.items.find((i) => i.experiment_count > 0);
  test.skip(!p, "no proposal with an experiment");
  await page.goto(`/improve`);
  await page.goto(`/agent-evaluations/proposals/${p!.generation.id}`);
  const chain = page.getByTestId("provenance-chain").filter({ has: page.locator('[data-stage="experiment"][data-state="recorded"]') }).first();
  await chain.locator('[data-stage="diagnosis"]').click();
  await expect(page).toHaveURL(/\/agent-evaluations\/diagnoses\/[0-9a-f]{32}$/);
  await page.goBack();
  const chain2 = page.getByTestId("provenance-chain").filter({ has: page.locator('[data-stage="experiment"][data-state="recorded"]') }).first();
  await chain2.locator('[data-stage="verdict"]').click();
  await expect(page).toHaveURL(/\/agent-evaluations\/verdicts\/[0-9a-f]{32}$/);
  await page.goBack();
  const chain3 = page.getByTestId("provenance-chain").filter({ has: page.locator('[data-stage="experiment"][data-state="recorded"]') }).first();
  await chain3.locator('[data-stage="experiment"]').click();
  await expect(page).toHaveURL(/\/agent-evaluations\/experiments\/[0-9a-f]{32}$/);
  await page.goto("/release");
  await expect(page.getByTestId("release-proposals")).toBeVisible();
});

test("configuration history → evaluation and release evidence", async ({ page, request }) => {
  const agents = await (await request.get("/api/v3/agents")).json() as { items: { agent_id: string }[] };
  let agent: string | null = null;
  for (const a of agents.items) {
    const h = await (await request.get(`/api/v3/agents/${encodeURIComponent(a.agent_id)}/configurations`)).json() as { items: { origins: { kind: string }[] }[] };
    if (h.items?.some((c) => c.origins.some((o) => o.kind === "evaluation"))) { agent = a.agent_id; break; }
  }
  test.skip(!agent, "no agent with evaluated configurations");
  await page.goto(`/configurations/history?agent=${encodeURIComponent(agent!)}`);
  await page.getByTestId("config-history").getByRole("link").filter({ hasText: /^evaluated / }).first().click();
  await expect(page).toHaveURL(/\/agent-evaluations\/[0-9a-f]{32}$/);
  await expect(page.getByTestId("quality-panel")).toBeVisible();
});

test("integrations: the connection state is exactly what the server reports", async ({ page, request }) => {
  const a = await (await request.get("/api/traces?limit=1")).json() as { items: { agent_id: string; source: string | null }[] };
  const t = a.items.find((x) => x.source && /^[a-z0-9][a-z0-9_.:-]{0,63}$/.test(x.source) && /^[a-z0-9][a-z0-9_.:-]{0,63}$/.test(x.agent_id));
  test.skip(!t, "no trace with onboarding-compatible names");
  const st = await (await request.get(`/api/v3/onboarding/status?agent_id=${t!.agent_id}&source=${t!.source}`)).json() as {
    registration: { integration: string } | null; traces: { count: number } };
  const want = st.registration?.integration === "sdk" ? (st.traces.count > 0 ? "confirmed" : "registered_no_traces") : "not_seen";
  await page.goto("/settings/integrations");
  await page.getByLabel("Agent id").fill(t!.agent_id);
  await page.getByLabel("Source").fill(t!.source!);
  await page.getByRole("button", { name: "Check" }).click();
  await expect(page.getByTestId("connection-state")).toHaveAttribute("data-state", want);
  await expect(page.getByTestId("troubleshooting")).toBeVisible();
});
