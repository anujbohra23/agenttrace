import { expect, request as pwRequest, test, type Browser, type Page } from "@playwright/test";

// S1.3c administration in a real browser against an oidc-mode stack with the fake provider. Opt-in: E2E_OIDC=1.
// Setup as for auth-ui.spec.ts (invitations: root@example.com and root2@example.com admin, alice@example.com operator,
// viewer@example.com viewer). Each person signs in in their own browser context.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 against an oidc-mode stack");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
// SDK clients talk to the API itself, not the UI proxy (which never forwards a browser's Authorization header).
const API = process.env.E2E_API_URL ?? "http://127.0.0.1:8021";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };
const run = Date.now().toString(36); // unique names: the suite can be re-run against the same stack

async function signIn(browser: Browser, email: string, opts: { authAgeS?: number; next?: string } = {}): Promise<Page> {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}`, auth_time_offset_s: opts.authAgeS ?? 0 } });
  await page.goto(`/signin?next=${encodeURIComponent(opts.next ?? "/")}`);
  await page.getByTestId("signin-button").click();
  await expect(page.getByTestId("user-menu")).toContainText(email);
  return page;
}

async function identity(page: Page, email: string, authAgeS = 0) {
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}`, auth_time_offset_s: authAgeS } });
}

test.afterEach(async ({ request }) => {
  await request.post(`${IDP}/_test/identity`, { data: { email: "alice@example.com", sub: "user-1" } });
});

test("an admin invites someone, they sign in, and a role change applies on their next request", async ({ browser }) => {
  const admin = await signIn(browser, "root@example.com", { next: "/admin?tab=invitations" });
  await expect(admin.getByRole("link", { name: "Administration" })).toBeVisible();
  const email = `dev-${run}@example.com`;
  await admin.getByLabel("Invite email").fill(email);
  await admin.getByLabel("Invite role").selectOption("operator");
  await admin.getByRole("button", { name: "Invite" }).click();
  await expect(admin.getByTestId(`invitation-${email}`)).toContainText("pending");

  const dev = await signIn(browser, email, { next: "/policies" });
  await expect(dev.getByTestId("user-role")).toHaveText("operator");
  await expect(dev.getByRole("link", { name: "Administration" })).toHaveCount(0);

  await admin.goto("/admin?tab=members");
  admin.on("dialog", (d) => d.accept());
  await admin.getByLabel(`Role for ${email}`).selectOption("viewer");
  const saved = admin.waitForResponse((r) => r.request().method() === "PATCH" && r.url().includes("/api/admin/members/"));
  await admin.getByTestId(`member-${email}`).getByRole("button", { name: "Save" }).click();
  expect((await saved).status()).toBe(200); // committed before the invitee's next request
  await expect(admin.getByTestId(`member-${email}`).getByRole("button", { name: "Save" })).toHaveCount(0);
  await dev.reload();
  await expect(dev.getByTestId("user-role")).toHaveText("viewer");
  await expect(dev.getByRole("button", { name: "Run in sandbox" })).toBeDisabled();
});

test("API key lifecycle: the secret is shown once, works, rotates and stops at revocation", async ({ browser }) => {
  const admin = await signIn(browser, "root@example.com", { next: "/admin?tab=keys" });
  const name = `e2e-${run}`;
  await admin.getByLabel("Key name").fill(name);
  await admin.getByLabel("Key sources").fill(`src-${run}`);
  await admin.getByRole("button", { name: "Create key" }).click();
  const secret = (await admin.getByTestId("secret-value").textContent())!;
  expect(secret).toMatch(/^atk_/);
  await admin.getByLabel(/I have stored this secret/).check();
  await admin.getByRole("button", { name: "Done" }).click();
  await expect(admin.getByTestId("secret-once")).toHaveCount(0);
  await expect(admin.getByTestId(`key-${name}`)).toContainText(`src-${run}`);
  expect(await admin.content()).not.toContain(secret);
  const stored = await admin.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }));
  expect(stored).not.toContain(secret);
  await admin.reload();
  expect(await admin.content()).not.toContain(secret);
  const listing = await admin.evaluate(async () => (await fetch("/api/admin/keys")).text());
  expect(listing).not.toContain(secret);

  const sdk = await pwRequest.newContext({ baseURL: API }); // a machine client: no cookies, just the key
  const ingest = async (s: string) => (await sdk.post("/api/v3/ingest", {
    headers: { Authorization: `Bearer ${s}` },
    data: { schema_version: "3.0", source: `src-${run}`, agent_id: "e2e_agent", events: [] } })).status();
  expect(await ingest(secret)).toBe(202);

  admin.on("dialog", (d) => d.accept());
  await admin.getByTestId(`key-${name}`).getByRole("button", { name: "Rotate" }).click();
  const rotated = (await admin.getByTestId("secret-value").textContent())!;
  expect(rotated).not.toBe(secret);
  await admin.getByLabel(/I have stored this secret/).check();
  await admin.getByRole("button", { name: "Done" }).click();
  expect(await ingest(rotated)).toBe(202);
  expect(await ingest(secret)).toBe(202); // the old secret works during the grace period
  await admin.getByTestId(`key-${name}`).filter({ hasText: "active" }).first().getByRole("button", { name: "Revoke" }).click();
  await expect.poll(async () => [await ingest(rotated), await ingest(secret)].sort().join(",")).toContain("401");
});

test("a stale sign-in gets the re-authentication prompt, and the action works after it", async ({ browser }) => {
  const admin = await signIn(browser, "root2@example.com", { authAgeS: 20 * 60, next: "/admin?tab=keys" });
  await admin.getByLabel("Key name").fill(`reauth-${run}`);
  await admin.getByLabel("Key sources").fill("src-reauth");
  await admin.getByRole("button", { name: "Create key" }).click();
  await expect(admin.getByTestId("reauth-required")).toBeVisible();
  await expect(admin.getByText("Key not created")).toBeVisible();
  await identity(admin, "root2@example.com", 0); // the provider now authenticates the user afresh
  await admin.getByTestId("reauth-required").getByRole("link", { name: "Sign in again" }).click();
  await expect(admin).toHaveURL(/\/admin\?tab=keys$/);
  await admin.getByLabel("Key name").fill(`reauth-${run}`);
  await admin.getByLabel("Key sources").fill("src-reauth");
  await admin.getByRole("button", { name: "Create key" }).click();
  await expect(admin.getByTestId("secret-once")).toBeVisible();
});

test("non-admins see no administration, and the API refuses them; denials are counted", async ({ browser }) => {
  const viewer = await signIn(browser, "viewer@example.com");
  await expect(viewer.getByRole("link", { name: "Administration" })).toHaveCount(0);
  await viewer.goto("/admin?tab=keys");
  await expect(viewer.getByTestId("admin-denied")).toContainText("Administrators only");
  const status = await viewer.evaluate(async () => (await fetch("/api/admin/keys")).status);
  expect(status).toBe(403);
  const admin = await signIn(browser, "root@example.com", { next: "/admin?tab=denials" });
  await expect(admin.getByTestId("denials-table")).toContainText("forbidden");
  await admin.goto("/admin?tab=audit");
  await expect(admin.getByTestId("audit-table")).toContainText("admin.access_denied");
});

test("a disabled user's open tab ends its session", async ({ browser }) => {
  const alice = await signIn(browser, "alice@example.com", { next: "/agents" });
  const admin = await signIn(browser, "root@example.com", { next: "/admin?tab=members" });
  admin.on("dialog", (d) => d.accept());
  await admin.getByTestId("member-alice@example.com").getByRole("button", { name: "Disable" }).click();
  await expect(admin.getByTestId("member-alice@example.com")).toContainText("disabled");
  await alice.goto("/incidents");
  await expect(alice.getByTestId("signin-button").or(alice.getByTestId("session-expired"))).toBeVisible();
  // re-enable (needs a fresh sign-in, which this admin has) so the stack stays usable
  await admin.getByTestId("member-alice@example.com").getByRole("button", { name: "Enable" }).click();
  await expect(admin.getByTestId("member-alice@example.com")).toContainText("active");
});
