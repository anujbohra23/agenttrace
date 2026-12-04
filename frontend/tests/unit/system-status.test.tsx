// P5: model-provider connectivity is not AgentTrace feature availability, and /api/ready may be reduced per caller.
import { act, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Ready } from "@/lib/api";
import { AuthProvider, type Me } from "@/lib/auth";
import { modelsEnabled, modelStatus, retrievalLabel } from "@/lib/systemStatus";

vi.mock("next/navigation", () => ({
  usePathname: () => "/runs", useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(""),
}));

const checks = (llm: Record<string, unknown>) => ({ database: { ok: true }, migrations: { ok: true },
  llm_provider: llm as unknown as NonNullable<Ready["checks"]>["llm_provider"],
  retrieval_models: { ok: true, state: "ready" }, worker: { ok: true } });
// what an administrator sees with a reachable local Ollama
const FULL_ON: Ready = { ready: true, model_features: true, can_run_agents: true,
  checks: checks({ ok: true, models: ["qwen2.5:7b-instruct"], default_model: "qwen2.5:7b-instruct", default_model_available: true }) };
const FULL_OFF: Ready = { ...FULL_ON, model_features: false, can_run_agents: false };
// what a signed-in member sees (booleans only), and an anonymous caller
const MEMBER_OFF: Ready = { ready: true, model_features: false, can_run_agents: false, can_process_jobs: true,
  checks: { database: { ok: true }, llm_provider: { ok: true }, retrieval_models: { ok: true }, worker: { ok: true } } };
const PUBLIC: Ready = { ready: true };

describe("model status", () => {
  it("is never shown as available when model features are off, even if the provider is reachable", () => {
    for (const r of [FULL_OFF, MEMBER_OFF]) {
      const s = modelStatus(r, true); // the readiness report wins over a stale identity
      expect(s.ok).toBeUndefined(); // grey, not green
      expect(s.label).toBe("Model features · off");
      expect(s.label).not.toMatch(/ollama|qwen/i);
      expect(s.title).toMatch(/disabled in this deployment; nothing calls a model/);
      expect(s.title).toMatch(/reachable but unused/); // connectivity stays visible, labelled as unused
    }
  });

  it("falls back to the signed-in identity when the report doesn't say (anonymous view, older API)", () => {
    expect(modelsEnabled(PUBLIC, false)).toBe(false);
    expect(modelStatus(PUBLIC, false).label).toBe("Model features · off");
    expect(modelsEnabled(undefined, true)).toBe(true);
  });

  it("shows the provider and model only when model features are on and the model is installed", () => {
    expect(modelStatus(FULL_ON, true)).toEqual({ ok: true, label: "Ollama · qwen2.5:7b-instruct" });
    const missing = { ...FULL_ON, checks: checks({ ok: true, models: [], default_model: "qwen2.5:7b-instruct", default_model_available: false }) };
    expect(modelStatus(missing, true)).toEqual({ ok: false, label: "Ollama · qwen2.5:7b-instruct not installed" });
    const down = { ...FULL_ON, checks: checks({ ok: false, error: "connection refused" }) };
    expect(modelStatus(down, true)).toEqual({ ok: false, label: "Model provider offline" });
    // a member with models on sees availability without the provider or model name
    expect(modelStatus({ ...MEMBER_OFF, model_features: true }, true)).toEqual({ ok: true, label: "Model provider" });
  });

  it("labels retrieval readiness from the boolean when the state is withheld", () => {
    expect(retrievalLabel(FULL_ON)).toBe("Retrieval models · ready");
    expect(retrievalLabel(MEMBER_OFF)).toBe("Retrieval models · ready");
    expect(retrievalLabel(PUBLIC)).toBe("Retrieval models · …");
  });
});

describe("sidebar system status", () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  function me(model_features: boolean): Me {
    return { mode: "oidc", authenticated: true, role: "operator", workspace_id: "pilot", user: null,
      scopes: ["read", "operate"], can_admin: false, session: null, features: { demo_agents: false, model_features } };
  }

  async function renderWith(body: Ready, identity: Me) {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status: 200 })));
    const { default: Sidebar } = await import("@/components/Sidebar");
    render(<AuthProvider initial={identity}><Sidebar /></AuthProvider>);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    return within(screen.getAllByLabelText("System status")[0]);
  }

  it("says model features are off instead of a green Ollama line (the pilot)", async () => {
    const status = await renderWith(MEMBER_OFF, me(false));
    expect(status.getByText("Model features · off")).toBeTruthy();
    expect(status.queryByText(/Ollama/)).toBeNull();
    const dot = status.getByText("Model features · off").querySelector("span")!;
    expect(dot.className).toContain("bg-faint");
    expect(dot.className).not.toContain("bg-ok");
  });

  it("still shows the provider when model features are on", async () => {
    const status = await renderWith(FULL_ON, me(true));
    expect(status.getByText("Ollama · qwen2.5:7b-instruct")).toBeTruthy();
  });
});
