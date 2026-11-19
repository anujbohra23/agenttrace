import { expect, test } from "@playwright/test";

// M1 PR 3: the browser reaches the API only through the same-origin server-side proxy and never holds or sends a
// credential. Holds in source mode (no key at all) and in Docker Compose (the web container adds its key server-side).

test("pages load API data while the browser sends and receives no credentials", async ({ page }) => {
  const apiRequests: { url: string; auth: string | undefined }[] = [];
  const leaks: string[] = [];
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.startsWith("/api/")) apiRequests.push({ url: r.url(), auth: r.headers()["authorization"] });
  });
  page.on("response", async (r) => {
    if (!new URL(r.url()).pathname.startsWith("/api/")) return;
    const h = await r.allHeaders();
    if (h["authorization"] || h["set-cookie"]) leaks.push(r.url());
  });
  for (const path of ["/", "/policies", "/agents"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
  }
  await expect(page.getByText("Background worker")).toBeVisible();
  expect(apiRequests.length).toBeGreaterThan(0);
  expect(apiRequests.filter((r) => r.auth !== undefined)).toEqual([]);
  expect(leaks).toEqual([]);
  expect(await page.context().cookies()).toEqual([]);
  const html = await page.content();
  expect(html).not.toMatch(/atk_[A-Za-z0-9_-]{20,}/); // no API-key-shaped string in the rendered page
});
