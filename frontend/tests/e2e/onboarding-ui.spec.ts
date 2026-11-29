import { expect, test, type Browser, type Page } from "@playwright/test";

// P1 onboarding in a real browser against the oidc-mode stack (scripts/e2e_oidc.sh): real sign-in and the real
// GET /api/v3/onboarding/status (nothing is mocked). Opt-in: E2E_OIDC=1.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 (oidc stack)");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };

async function signIn(browser: Browser, email: string): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await page.request.post(`${IDP}/_test/identity`, { data: { email, sub: SUBJECTS[email] ?? `sub-${email}` } });
  await page.goto(`/signin?next=${encodeURIComponent("/onboarding")}`);
  await page.getByTestId("signin-button").click();
  await expect(page.getByTestId("user-menu")).toContainText(email);
  return page;
}

test.afterEach(async ({ request }) => {
  await request.post(`${IDP}/_test/identity`, { data: { email: "alice@example.com", sub: "user-1" } });
});

test("an operator follows the guide: names, key guidance, commands and a real status check", async ({ browser }) => {
  const page = await signIn(browser, "alice@example.com");
  await expect(page.getByTestId("onboarding")).toBeVisible();
  await page.getByLabel("Agent id").fill("e2e-onboarding-agent");
  await page.getByLabel("Source").fill("e2e-onboarding-src");
  await expect(page.getByTestId("keys-admin")).toContainText("ask one to create them");  // not an administrator
  await expect(page.getByLabel("test trace")).toContainText("--agent-id e2e-onboarding-agent --source e2e-onboarding-src");
  await page.getByRole("button", { name: "Check" }).click();
  await expect(page.getByTestId("ingestion")).toContainText("no SDK registration yet");
  await expect(page.getByTestId("ingestion")).toContainText("Nothing yet");
  await expect(page).toHaveURL(/agent=e2e-onboarding-agent&source=e2e-onboarding-src/);
  await expect(page.getByTestId("next-step")).toContainText("Next:");
  await expect(page.locator("body")).not.toContainText(/atk_[A-Za-z0-9_-]{10,}/);
  await page.context().close();
});

test("an administrator is sent to the admin UI for keys; invalid names show no commands", async ({ browser }) => {
  const page = await signIn(browser, "root@example.com");
  await page.getByLabel("Agent id").fill("Not Valid");
  await page.getByLabel("Source").fill("src");
  await expect(page.getByTestId("name-error")).toBeVisible();
  await expect(page.getByRole("button", { name: "Check" })).toBeDisabled();
  await page.getByLabel("Agent id").fill("e2e-agent");
  await expect(page.getByTestId("keys-admin").getByRole("link", { name: "Administration → API keys" })).toHaveAttribute("href", "/admin");
  await page.context().close();
});
