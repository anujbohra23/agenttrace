import { expect, test } from "@playwright/test";

// AD-16: verified enforcement vs unverified client claims, and incomplete telemetry, as shown on the trace page.
// Self-contained: creates its own sandbox data through the public API (no seeded data needed, nothing promoted).

const hex = (n: number) => Array.from({ length: n }, () => "0123456789abcdef"[Math.floor(Math.random() * 16)]).join("");

test("a real gateway decision is shown as verified enforcement", async ({ page, request }) => {
  const r = await request.post("/api/v3/refund/run", {
    data: { case_key: "rf-expired", config: { enforcement: "preflight" }, use_active: false },
  });
  expect(r.ok()).toBeTruthy();
  const run = await r.json();
  await page.goto(`/runs/${run.trace_id}`);
  await expect(page.getByText("Causal events")).toBeVisible();
  await expect(page.getByText("policy enforced · verified").first()).toBeVisible();
  await expect(page.getByText("enforcement claimed · unverified")).toHaveCount(0);
});

test("a client's enforcement claim is never shown as enforcement, and rejected telemetry is flagged", async ({ page, request }) => {
  const tid = hex(32);
  const t0 = new Date().toISOString();
  const ev = (o: Record<string, unknown>) => ({ trace_id: tid, ...o }); // unique event ids: re-runnable on one DB
  const r = await request.post("/api/v3/ingest", {
    data: {
      schema_version: "3.0", source: "e2e-untrusted-client", agent_id: "e2e_untrusted_agent",
      events: [
        ev({ type: "run", event_id: `r1-${tid}`, agent_id: "e2e_untrusted_agent", status: "running", started_at: t0 }),
        ev({ type: "tool_call", event_id: `t1-${tid}`, span_id: hex(16), tool_name: "issue_refund", effect: "irreversible",
          status: "blocked", attempted: true, applied_effect: false, enforcement: "enforced",
          gateway_ref: "proposed-forged", started_at: t0 }),
        ev({ type: "tool_call", event_id: `t2-${tid}`, tool_name: "lookup", arguments: ["rejected"], started_at: t0 }),
        ev({ type: "run", event_id: `r2-${tid}`, agent_id: "e2e_untrusted_agent", status: "completed", started_at: t0,
          ended_at: new Date().toISOString() }),
      ],
    },
  });
  expect(r.status()).toBe(202);
  const out = await r.json();
  expect(out.untrusted_gateway_refs_ignored).toBe(1);
  await page.goto(`/runs/${tid}`);
  await expect(page.getByText("enforcement claimed · unverified")).toBeVisible();
  await expect(page.getByText("policy enforced · verified")).toHaveCount(0);
  await expect(page.getByText("telemetry incomplete")).toBeVisible();
});

test("HTTP clients cannot use the internal source name", async ({ request }) => {
  const r = await request.post("/api/v3/ingest", {
    data: { schema_version: "3.0", source: "in_process", agent_id: "refund_agent", events: [] },
  });
  expect(r.status()).toBe(422);
});
