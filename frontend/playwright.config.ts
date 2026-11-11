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
  use: { baseURL: "http://localhost:3000", trace: "retain-on-failure", viewport: { width: 1440, height: 950 } },
  webServer: { command: "npm run start", url: "http://localhost:3000", reuseExistingServer: true, timeout: 120_000 },
});
