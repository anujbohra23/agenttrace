import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Onboarding } from "@/components/onboarding/Onboarding";
import { AuthProvider, type Me } from "@/lib/auth";
import { commands, ID_RE } from "@/lib/onboarding";

const replace = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({ usePathname: () => "/onboarding", useRouter: () => ({ push: vi.fn(), replace }),
  useSearchParams: () => new URLSearchParams(search) }));

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}
const oidc = (admin: boolean): Me => ({ mode: "oidc", authenticated: true, role: admin ? "admin" : "operator", workspace_id: "w",
  user: { id: "u1", email: "u@example.com", name: "U" }, scopes: ["read", "operate"], can_admin: admin, session: null });
const token: Me = { mode: "token", authenticated: true, role: null, workspace_id: null, user: null, scopes: ["read"],
  principal: "key:ui", can_admin: false, session: null };

const step = (key: string, done: boolean, extra: Record<string, unknown> = {}) => ({ key, done, title: key, detail: `${key} detail`,
  next: done ? null : `do ${key}`, link: null, ...extra });
const STATUS = {
  agent_id: "support-triage", source: "support-prod", next_step: "dataset",
  steps: [step("register", true, { detail: "registered by the SDK as 'Triage'" }), step("trace", true, { detail: "2 trace(s) from this source" }),
    step("dataset", false), step("evaluation", false), step("score", false), step("diagnose", false), step("improve", false)],
  registration: { display_name: "Triage", integration: "sdk", framework: "python", owner_source: "support-prod", sdk_version: "0.4", effective_level: "OBSERVE" },
  traces: { count: 2, by_environment: { live: 2 }, last: { id: "t".repeat(32), status: "COMPLETED", started_at: "", environment: "live", telemetry_status: "complete" } },
  datasets: [{ id: "d".repeat(32), name: "held", role: "holdout", latest_version: 1, cases: 12 }],
  evaluations: [], labels: { secrets: "no key material is ever shown here" },
};

function type(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

afterEach(() => { vi.restoreAllMocks(); search = ""; replace.mockReset(); });

describe("onboarding", () => {
  it("validates names before showing any command", () => {
    render(<Onboarding />);
    type("Agent id", "Bad Name");
    type("Source", "support-prod");
    expect(screen.getByTestId("name-error")).toBeTruthy();
    expect(screen.queryByLabelText("key commands")).toBeNull();
    expect((screen.getByRole("button", { name: "Check" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("gives CLI key commands outside oidc and copy-paste commands for each integration", () => {
    render(<AuthProvider initial={token}><Onboarding /></AuthProvider>);
    type("Agent id", "support-triage");
    type("Source", "support-prod");
    const keys = screen.getByLabelText("key commands").textContent ?? "";
    expect(keys).toContain("--type sdk --name support-triage-sdk --sources support-prod --agents support-triage");
    expect(keys).toContain("--type runner");
    expect(screen.getByLabelText("store keys").textContent).toContain("chmod 600");
    expect(screen.getByLabelText("test trace").textContent).toContain("python -m onboarding.custom_python --send-test-trace");
    fireEvent.click(screen.getByRole("tab", { name: "LangGraph" }));
    expect(screen.getByLabelText("test trace").textContent).toContain("langgraph langchain-core");
    fireEvent.click(screen.getByRole("tab", { name: "Existing HTTP service" }));
    expect(screen.getByLabelText("test trace").textContent).toContain("onboarding.http_agent serve");
    expect(screen.getByLabelText("evaluation command").textContent).toContain("--pass-env ONBOARDING_HTTP_AGENT_URL");
    expect(screen.getByLabelText("evaluation command").textContent).toContain('AGENT_ID = "support-triage"');
  });

  it("sends administrators to the admin UI in oidc mode, and tells others to ask one", () => {
    const { unmount } = render(<AuthProvider initial={oidc(true)}><Onboarding /></AuthProvider>);
    type("Agent id", "a1");
    type("Source", "s1");
    expect(within(screen.getByTestId("keys-admin")).getByText("Administration → API keys").getAttribute("href")).toBe("/admin");
    expect(screen.queryByTestId("keys-cli")).toBeNull();
    unmount();
    render(<AuthProvider initial={oidc(false)}><Onboarding /></AuthProvider>);
    type("Agent id", "a1");
    type("Source", "s1");
    expect(screen.getByTestId("keys-admin").textContent).toContain("ask one to create them");
  });

  it("checks what the server received and flags held-out datasets", async () => {
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (u) => { calls.push(String(u)); return json(STATUS); });
    search = "agent=support-triage&source=support-prod";
    render(<Onboarding />);
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    const ing = await screen.findByTestId("ingestion");
    expect(ing.textContent).toContain("registered by the SDK");
    expect(within(ing).getByText("open the last trace").getAttribute("href")).toBe(`/runs/${"t".repeat(32)}`);
    expect(within(screen.getByTestId("datasets")).getByText(/held-out: never for a first evaluation/)).toBeTruthy();
    expect(screen.getByTestId("next-step").textContent).toContain("Next: do dataset");
    expect(calls.some((c) => c.includes("/v3/onboarding/status?agent_id=support-triage&source=support-prod"))).toBe(true);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/onboarding?agent=support-triage&source=support-prod"));
    expect(document.body.textContent).not.toMatch(/atk_/);
  });

  it("only pastes validated names into commands", () => {
    expect(ID_RE.test("ok-name_1.x:y")).toBe(true);
    for (const bad of ["Bad", "a b", "a;rm -rf /", "$(x)", "", "-x"]) expect(ID_RE.test(bad)).toBe(false);
    const c = commands("a1", "s1", "http://127.0.0.1:8000", "python");
    expect(c.evaluate).toContain("configs/baseline.json");
  });
});
