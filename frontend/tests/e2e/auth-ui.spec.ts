import { expect, test, type Page } from "@playwright/test";

// S1.3b sign-in and session UI in a real browser, against an oidc-mode stack with the fake provider
// (backend/tests/oidc_fake_server.py). Opt-in: E2E_OIDC=1, E2E_IDP_URL=<fake provider>. The stack's workspace must
// have invitations for viewer@example.com (viewer) and alice@example.com (operator); see
// docs/architecture/s1-3b-auth-ui.md for the exact setup.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 against an oidc-mode stack");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8090";

// One stable provider subject per person: a different subject with the same email is a different account (no access).
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" }; // the fake provider's default user

async function as(page: Page, email: string) {
  const r = await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}` } });
  expect(r.status()).toBe(204);
}

// leave the fake provider as other specs expect it (the default user), whatever this test did
test.afterEach(async ({ request }) => {
  await request.post(`${IDP}/_test/identity`, { data: { email: "alice@example.com", sub: "user-1" } });
});

function cspWatch(page: Page): string[] {
  const violations: string[] = [];
  page.on("console", (m) => { if (/Content Security Policy|Refused to (execute|load|apply)/i.test(m.text())) violations.push(m.text()); });
  page.on("pageerror", (e) => violations.push(`pageerror: ${e.message}`));
  return violations;
}

test("sign-in returns to the requested page, with CSP and security headers and no violations", async ({ page }) => {
  const violations = cspWatch(page);
  await as(page, "alice@example.com");
  await page.context().clearCookies();
  const first = await page.goto("/runs?status=FAILED");
  const csp = first!.headers()["content-security-policy"];
  expect(csp).toMatch(/script-src 'self' 'nonce-[^']+' 'strict-dynamic'/);
  expect(csp).toContain("frame-ancestors 'none'");
  expect(first!.headers()["x-frame-options"]).toBe("DENY");
  expect(first!.headers()["x-content-type-options"]).toBe("nosniff");
  await expect(page).toHaveURL(/\/signin\?next=%2Fruns%3Fstatus%3DFAILED$/);
  await page.getByTestId("signin-button").click();
  await expect(page).toHaveURL(/\/runs\?status=FAILED$/);
  await expect(page.getByTestId("user-menu")).toContainText("alice@example.com");
  await expect(page.getByTestId("user-role")).toHaveText("operator");
  for (const p of ["/", "/agents", "/policies", "/incidents"]) {
    await page.goto(p);
    await expect(page.getByTestId("user-menu")).toBeVisible();
  }
  expect(violations).toEqual([]);
});

test("a viewer sees operator actions disabled with the reason, and the API refuses them anyway", async ({ page }) => {
  await as(page, "viewer@example.com");
  await page.context().clearCookies();
  await page.goto("/signin?next=/policies");
  await page.getByTestId("signin-button").click();
  await expect(page).toHaveURL(/\/policies$/);
  const run = page.getByRole("button", { name: "Run in sandbox" });
  await expect(run).toBeDisabled();
  await expect(run).toHaveAttribute("title", "Requires the operator role (you are viewer)");
  // the UI check is usability only: the same request from the page is refused by the API
  const status = await page.evaluate(async () =>
    (await fetch("/api/v3/refund/run", { method: "POST", headers: { "content-type": "application/json" }, body: "{}" })).status);
  expect(status).toBe(403);
});

test("an ended session shows a sign-in prompt that returns to the same page", async ({ page }) => {
  await as(page, "alice@example.com");
  await page.context().clearCookies();
  await page.goto("/signin?next=/incidents");
  await page.getByTestId("signin-button").click();
  await expect(page).toHaveURL(/\/incidents$/);
  // the session is revoked elsewhere (another tab signs out)
  const out = await page.request.post("/api/auth/logout", { headers: { Origin: new URL(page.url()).origin } });
  expect((await out.json()).session_revoked).toBe(true);
  await page.goto("/agents"); // the next API call answers 401
  await expect(page.getByTestId("session-expired").or(page.getByTestId("signin-button"))).toBeVisible();
  if (await page.getByTestId("session-expired").isVisible()) {
    await page.getByTestId("session-expired").getByRole("link", { name: "Sign in again" }).click();
  } else {
    await page.getByTestId("signin-button").click();
  }
  await expect(page).toHaveURL(/\/agents$/);
  await expect(page.getByTestId("user-menu")).toBeVisible();
});

test("sign-out and a refused sign-in land on the sign-in page with a clear message", async ({ page }) => {
  await as(page, "alice@example.com");
  await page.context().clearCookies();
  await page.goto("/signin");
  await page.getByTestId("signin-button").click();
  await expect(page.getByTestId("user-menu")).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/signin\?reason=signed_out$/);
  await expect(page.getByTestId("signin-notice")).toHaveText("You signed out.");
  expect((await (await page.request.get("/api/auth/me")).json()).authenticated).toBe(false);

  await as(page, "stranger@example.com"); // no invitation
  await page.getByTestId("signin-button").click();
  await expect(page).toHaveURL(/\/signin\?error=no_access$/);
  await expect(page.getByTestId("signin-notice")).toContainText("no access to this workspace");
});
