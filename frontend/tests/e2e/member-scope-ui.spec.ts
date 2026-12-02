import { mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Browser, type Page } from "@playwright/test";

// P4-C in a real browser against the disposable oidc-mode stack (scripts/e2e_oidc.sh): a pilot tester limited to the
// seeded evaluation's source ("e2e-src") and a second tester limited to a source with no records ("other-src").
// The API enforces the isolation; this spec checks what each tester is offered and sees. Opt-in: E2E_OIDC=1.
//
// P5 landing-page screenshots: with E2E_SCREENSHOTS_DIR set, the scoped tester's pages are saved there as PNGs
// (copy them to site/landing/screenshots/). The stack holds synthetic data only (scripts/e2e_seed_evaluation.py) in
// its own disposable database.
test.skip(process.env.E2E_OIDC !== "1" || !process.env.E2E_SEED_FILE, "set E2E_OIDC=1 and E2E_SEED_FILE (oidc stack)");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SHOTS = process.env.E2E_SCREENSHOTS_DIR;
const seed = () => JSON.parse(readFileSync(process.env.E2E_SEED_FILE!, "utf8")) as {
  dataset: string; evaluation: string; verdict: string; traces: Record<string, string> };

async function signIn(browser: Browser, email: string, next: string): Promise<Page> {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: `sub-${email}` } });
  await page.goto(`/signin?next=${encodeURIComponent(next)}`);
  await page.getByTestId("signin-button").click();
  await expect(page.getByTestId("user-menu")).toContainText(email);
  return page;
}

async function shot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.waitForLoadState("networkidle");
  await page.screenshot({ path: join(SHOTS, `${name}.png`), fullPage: false });
}

test.afterEach(async ({ request }) => {
  await request.post(`${IDP}/_test/identity`, { data: { email: "alice@example.com", sub: "user-1" } });
});

test("a scoped tester is offered only their own sources' pages and records", async ({ browser }) => {
  const s = seed();
  const page = await signIn(browser, "tester@example.com", "/");
  await expect(page.getByTestId("my-sources")).toContainText("e2e-src");
  const nav = page.getByRole("navigation").first();
  await expect(nav.getByRole("link", { name: "Your API keys" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Administration" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "Incidents" })).toHaveCount(0);

  await page.goto("/runs");
  const anyTrace = Object.values(s.traces)[0];
  await expect(page.getByText(anyTrace.slice(0, 8)).first()).toBeVisible();
  await shot(page, "01-traces");
  await page.goto(`/runs/${anyTrace}`);
  await expect(page.getByText(anyTrace.slice(0, 8)).first()).toBeVisible();
  await shot(page, "02-trace");
  await page.goto(`/agent-evaluations/${s.evaluation}`);
  await expect(page.getByTestId("evidence-bar")).toBeVisible();
  await shot(page, "03-evaluation");
  await page.goto("/settings/keys");
  await expect(page.getByTestId("member-key-create")).toBeVisible();
});

test("another tester sees none of those records, and the API refuses what the UI hides", async ({ browser }) => {
  const s = seed();
  const page = await signIn(browser, "other@example.com", "/runs");
  const anyTrace = Object.values(s.traces)[0];
  await expect(page.getByText(anyTrace.slice(0, 8))).toHaveCount(0);
  expect((await page.request.get(`/api/traces/${anyTrace}`)).status()).toBe(404);
  expect((await page.request.get(`/api/v3/evaluations/${s.evaluation}`)).status()).toBe(404);
  const admin = await page.request.get("/api/admin/members");
  expect(admin.status()).toBe(403);
  const policies = await page.request.get("/api/v3/policies");
  expect(policies.status()).toBe(403);
  expect((await policies.json()).error.code).toBe("outside_member_scope");
});
