import { expect, test } from "@playwright/test";

const API = "http://127.0.0.1:8000/api";

test("navigation: every screen explains itself", async ({ page }) => {
  const screens: [string, RegExp][] = [
    ["/", /Agent health at a glance/], ["/playground", /Run the research agent/], ["/runs", /Every recorded execution/],
    ["/evaluations", /Score the agent on a frozen dataset/], ["/experiments", /Did the change actually help/],
    ["/diagnoses", /Why did a run fail/],
  ];
  for (const [path, heading] of screens) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(heading);
  }
  await page.goto("/");
  // W0: the V1 experiments page is in the (collapsed) legacy group; its URL is unchanged.
  const nav = page.getByRole("navigation", { name: "Main" }).first();
  await nav.getByRole("button", { name: /Legacy/ }).click();
  await nav.getByRole("link", { name: "Experiments (V1)" }).click();
  await expect(page).toHaveURL(/\/experiments$/);
  await expect(page.getByTestId("legacy-banner")).toBeVisible();
});

test("run explorer -> trace detail -> span inspector", async ({ page, request }) => {
  const traces = await (await request.get(`${API}/traces?agent_id=research_agent&status=COMPLETED&limit=1`)).json();
  test.skip(traces.items.length === 0, "needs at least one completed research-agent trace");
  const t = traces.items[0];
  await page.goto("/runs");
  await page.getByPlaceholder(/Search question/).fill(t.trace_id.slice(0, 12));
  // wait for the debounced search to narrow the list to this one trace before clicking
  await expect(page.getByRole("link", { name: /Open trace/ })).toHaveCount(1);
  await page.getByRole("link", { name: /Open trace/ }).click();
  await expect(page).toHaveURL(new RegExp(`/runs/${t.trace_id}`));
  await expect(page.getByText("Execution timeline")).toBeVisible();
  const tree = page.getByRole("tree", { name: /Span hierarchy/ });
  await tree.getByText("llm.synthesize_answer").click();
  // summary strip + span inspector both show token counts once an LLM span is selected
  await expect(page.getByText("Tokens in / out")).toHaveCount(2);
  await expect(page.getByText(/Citation verification/)).toBeVisible();
});

test("primary workflow: synthetic failure in playground -> diagnosis with trace evidence", async ({ page }) => {
  await page.goto("/playground");
  await page.getByLabel("Question").fill("What is the rated power of the Gullhaven battery?");
  await page.getByLabel(/Failure injection/).selectOption("tool_timeout");
  await page.getByRole("button", { name: "Run agent" }).click();
  await expect(page.getByText("Execution progress")).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: "Tool timeout" })).toBeVisible({ timeout: 150_000 });
  await page.getByRole("button", { name: "Diagnose failure" }).click();
  await expect(page).toHaveURL(/\/diagnoses\//);
  await expect(page.getByText("Primary finding")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/Deterministic rule R05_tool_timeout/)).toBeVisible();
  await expect(page.getByText("Observed in the trace")).toBeVisible();
  await expect(page.getByText("earliest error")).toBeVisible();
  await page.getByRole("link", { name: "tool.search_documents" }).first().click();
  await expect(page).toHaveURL(/\/runs\/.+\?span=/);
  await expect(page.getByRole("alert").filter({ hasText: "Execution failed" })).toBeVisible();
});

test("experiment comparison shows paired results with uncertainty", async ({ page, request }) => {
  const exps = await (await request.get(`${API}/experiments`)).json();
  const done = exps.items.find((e: { status: string; mode: string }) => e.status === "COMPLETED" && e.mode === "retrieval");
  test.skip(!done, "needs a completed retrieval experiment");
  await page.goto(`/experiments/${done.experiment_id}`);
  await expect(page.getByText("95% bootstrap CI")).toBeVisible();
  await expect(page.getByText("Side-by-side metrics")).toBeVisible();
  await page.getByRole("tab", { name: "All" }).click();
  await expect(page.getByRole("link", { name: "trace" }).first()).toBeVisible();
});

test("evaluation screen lists frozen datasets", async ({ page }) => {
  await page.goto("/evaluations");
  await expect(page.getByText("kestrel-qa-paraphrase", { exact: true })).toBeVisible();
  await expect(page.getByText(/sha256/).first()).toBeVisible();
});
