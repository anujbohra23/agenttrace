import { expect, test, type Browser, type Page } from "@playwright/test";

// E2 datasets in a real browser against the oidc-mode stack (scripts/e2e_oidc.sh). Opt-in: E2E_OIDC=1.
// alice@example.com is an operator, viewer@example.com a viewer.
test.skip(process.env.E2E_OIDC !== "1", "set E2E_OIDC=1 against an oidc-mode stack");

const IDP = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8091";
const SUBJECTS: Record<string, string> = { "alice@example.com": "user-1" };
const run = Date.now().toString(36);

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

test("an operator creates a dataset and uploads versions; identical content changes nothing; a viewer only reads", async ({ browser }) => {
  const name = `support-${run}`;
  const op = await signIn(browser, "alice@example.com", "/datasets");
  await op.getByLabel("Dataset name").fill(name);
  await op.getByLabel("Dataset agent").fill("support_agent");
  await op.getByLabel("Dataset source").fill("src-e2e");
  await op.getByRole("button", { name: "Create" }).click();
  await expect(op.getByTestId(`dataset-${name}`)).toContainText("no versions");

  const v1 = '{"id": "c1", "input": {"q": "refund?"}}\n{"id": "c2", "input": {"q": "where?"}}\n';
  await op.getByLabel("Cases JSONL").fill(v1);
  await op.getByRole("button", { name: "Upload" }).click();
  await expect(op.getByTestId("upload-result")).toContainText("Created version v1 (2 cases");
  // the same cases, keys reordered: identical content, no new version
  await op.getByLabel("Cases JSONL").fill('{"input": {"q": "refund?"}, "id": "c1"}\n{"input": {"q": "where?"}, "id": "c2"}\n');
  await op.getByRole("button", { name: "Upload" }).click();
  await expect(op.getByTestId("upload-result")).toContainText("Identical to existing version v1; nothing changed");
  // invalid: a live tool mode is refused, by line, and nothing is stored
  await op.getByLabel("Cases JSONL").fill('{"id": "c1", "input": {}}\n{"id": "c2", "input": {}, "tool_modes": {"email": "live"}}\n');
  await op.getByRole("button", { name: "Upload" }).click();
  await expect(op.getByText("line 2: tool mode 'live' is never allowed in an evaluation dataset")).toBeVisible();
  await op.getByLabel("Cases JSONL").fill('{"id": "c1", "input": {"q": "refund?"}}\n');
  await op.getByRole("button", { name: "Upload" }).click();
  await expect(op.getByTestId("upload-result")).toContainText("Created version v2 (1 cases");
  await expect(op.getByTestId("versions-table").locator("tbody tr")).toHaveCount(2);

  const viewer = await signIn(browser, "viewer@example.com", "/datasets");
  await viewer.getByTestId(`dataset-${name}`).click();
  await expect(viewer.getByTestId("versions-table").locator("tbody tr")).toHaveCount(2);
  await viewer.getByTestId("versions-table").locator("tbody tr").last().getByRole("button", { name: "View cases" }).click();
  await expect(viewer.getByTestId("cases-view")).toContainText('"id":"c2"');
  await expect(viewer.getByRole("button", { name: "Create" })).toBeDisabled();
  await expect(viewer.getByRole("button", { name: "Upload" })).toBeDisabled();
  // the API refuses the viewer too (the disabled buttons are only a convenience)
  const refused = await viewer.request.post("/api/v3/datasets", { data: { name: `x-${run}`, agent_id: "a", source: "s" } });
  expect(refused.status()).toBe(403);
});
