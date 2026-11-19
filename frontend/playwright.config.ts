import { defineConfig } from "@playwright/test";

// Browser tests run against the real stack (API + worker + PostgreSQL + Ollama).
// Start it with scripts/run_backend.sh. Use the production UI build (npm run build && npm run start):
// the Turbopack dev server compiles pages on demand and is far heavier on memory.
export default defineConfig({
  testDir: "tests/e2e",
  timeout: 180_000,
  expect: { timeout: 15_000 },
  workers: 1,
  reporter: [["list"]],
  // PLAYWRIGHT_BASE_URL targets an already-running UI (e.g. the Docker Compose stack); no local server is started.
  use: { baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000", trace: "retain-on-failure",
    viewport: { width: 1440, height: 950 } },
  ...(process.env.PLAYWRIGHT_BASE_URL ? {} : {
    webServer: { command: "npm run start", url: "http://localhost:3000", reuseExistingServer: true, timeout: 120_000 },
  }),
});
