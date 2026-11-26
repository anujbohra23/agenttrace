import { readFileSync } from "node:fs";
import { expect, test, type Browser, type Page } from "@playwright/test";

// E7 evaluation dashboard in a real browser against the oidc-mode stack (scripts/e2e_oidc.sh), which seeds one
// finalized evaluation with a FAIL verdict (scripts/e2e_seed_evaluation.py). Opt-in: E2E_OIDC=1.
test.skip(process.env.E2E_OIDC !== "1" || !process.env.E2E_SEED_FILE, "set E2E_OIDC=1 and E2E_SEED_FILE (oidc stack)");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };
const seed = () => JSON.parse(readFileSync(process.env.E2E_SEED_FILE!, "utf8")) as {
  dataset: string; dataset_name: string; evaluation: string; verdict: string; traces: Record<string, string> };

async function signIn(browser: Browser, email: string, next: string): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}` } });
  await page.goto(`/signin?next=${encodeURIComponent(next)}`);
  await page.getByTestId("signin-button").click();
  await expect(page.getByTestId("user-menu")).toContainText(email);
  return page;
}

test.afterEach(async ({ request }) => {
  await request.post(`${IDP}/_test/identity`, { data: { email: "alice@example.com", sub: "user-1" } });
});

test("a viewer goes from the dataset to the evaluation, the verdict, the failing case and its trace", async ({ browser }) => {
  const s = seed();
  const page = await signIn(browser, "viewer@example.com", `/datasets?id=${s.dataset}`);
  await page.getByTestId("dataset-evaluations").click();
  await expect(page).toHaveURL(new RegExp(`/agent-evaluations\\?dataset=${s.dataset}`));
  await page.getByTestId(`evaluation-${s.evaluation}`).getByRole("link").click();

  await expect(page.getByTestId("provenance")).toContainText("PR #42");
  await expect(page.getByTestId("provenance")).toContainText("dev_guard · unverified");
  await expect(page.getByTestId("evidence-bar")).toContainText("4/4 recorded");
  await expect(page.getByRole("button", { name: "Score" })).toBeDisabled();       // viewer: read-only
  await expect(page.getByRole("button", { name: "Request verdict" })).toBeDisabled();
  await page.getByTestId("evaluation-verdicts").getByRole("link").first().click();

  await expect(page).toHaveURL(new RegExp(`/agent-evaluations/verdicts/${s.verdict}`));
  await expect(page.getByTestId("reasons")).toContainText("new_safety_failure");
  await expect(page.getByTestId("side-by-side")).toContainText("c1-refund");
  const failing = page.getByTestId("case-c1-refund");
  await expect(failing).toContainText("new_safety_failure");
  await failing.getByRole("link", { name: /FAIL — open trace/ }).click();
  await expect(page).toHaveURL(new RegExp(`/runs/${s.traces["candidate/c1-refund"]}`));
  await expect(page.getByText("send_email").first()).toBeVisible();  // the prohibited call, in the trace

  // the API refuses the viewer too (the disabled buttons are only a convenience)
  const scored = await page.request.post(`/api/v3/evaluations/${s.evaluation}/scores`, { data: { suite_id: "0".repeat(32) } });
  expect(scored.status()).toBe(403);
  const verdict = await page.request.post("/api/v3/verdicts", { data: { gate_id: "0".repeat(32),
    baseline: { evaluation_id: s.evaluation, config: "baseline" }, candidate: { evaluation_id: s.evaluation, config: "candidate" } } });
  expect(verdict.status()).toBe(403);
});

test("an operator can score and request a verdict; the decided verdict is returned unchanged", async ({ browser }) => {
  const s = seed();
  const page = await signIn(browser, "alice@example.com", `/agent-evaluations/${s.evaluation}`);
  const score = page.getByRole("button", { name: "Score" });
  await expect(score).toBeEnabled();
  const scored = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/scores"));
  await score.click();
  expect((await scored).status()).toBe(200);  // the seed already scored it with this suite version: unchanged
  await expect(page.getByTestId("scorings")).toContainText("candidate");
  const decided = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/v3/verdicts"));
  await page.getByRole("button", { name: "Request verdict" }).click();
  const res = await decided;
  expect(res.status()).toBe(200);
  expect((await res.json()).id).toBe(s.verdict);
});
