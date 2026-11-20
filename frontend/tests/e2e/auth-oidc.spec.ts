import { expect, test } from "@playwright/test";

// S1.1 sign-in through the real UI proxy, in a real browser. Opt-in: needs the backend in oidc mode, a provider and an
// invitation for alice@example.com (see docs/architecture/s1-1-identity-sessions.md, "Live browser check").
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 against an oidc-mode stack");

test("sign-in, HttpOnly session cookie, same-origin protections and logout", async ({ page, context }) => {
  const me = async () => (await page.request.get("/api/auth/me")).json();
  expect((await me()).authenticated).toBe(false);
  expect((await page.request.get("/api/traces")).status()).toBe(401);

  await page.goto("/api/auth/login?next=/runs"); // provider auto-approves, callback sets the session, back to /runs
  await expect(page).toHaveURL(/\/runs$/);

  const session = (await context.cookies()).find((c) => c.name === "__Host-agenttrace_session");
  expect(session).toBeTruthy();
  expect(session!.httpOnly && session!.secure).toBe(true);
  expect(session!.sameSite).toBe("Lax");
  expect(session!.path).toBe("/");
  expect(await page.evaluate(() => document.cookie)).not.toContain("agenttrace_session"); // not readable by scripts
  expect((await context.cookies()).some((c) => c.name === "__Host-agenttrace_login")).toBe(false); // consumed

  const who = await me();
  expect(who.authenticated).toBe(true);
  expect(who.user.email).toBe("alice@example.com");
  expect((await page.request.get("/api/traces")).status()).toBe(200);

  // a write from another site is refused before it reaches the backend
  const cross = await page.request.post("/api/v3/optimizations/" + "0".repeat(32) + "/cancel",
    { headers: { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" }, data: {} });
  expect(cross.status()).toBe(403);

  // logout from the page itself (the browser sends the same-origin Origin header)
  const out = await page.evaluate(async () => (await fetch("/api/auth/logout", { method: "POST" })).json());
  expect(out.session_revoked).toBe(true);
  expect((await me()).authenticated).toBe(false);
  expect((await page.request.get("/api/traces")).status()).toBe(401);
});
