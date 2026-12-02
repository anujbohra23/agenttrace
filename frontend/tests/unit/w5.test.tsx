// W5: onboarding, integrations and the workspace summary. Connection is only ever what the server confirms; numbers
// are server totals; no secret value appears anywhere.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { onboardingApi, type OnboardingStatus } from "@/lib/onboarding";
import { connectionState, GUIDES } from "@/lib/integrations";
import { Integrations } from "@/components/settings/Integrations";
import { Onboarding } from "@/components/onboarding/Onboarding";
import { WorkspaceSummary } from "@/components/home/WorkspaceSummary";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/settings/integrations",
  useSearchParams: () => new URLSearchParams("") }));
afterEach(() => vi.restoreAllMocks());

function status(o: Partial<OnboardingStatus> = {}): OnboardingStatus {
  return { agent_id: "support-triage", source: "support-prod", next_step: "dataset", labels: { secrets: "no key is ever shown" },
    steps: [{ key: "register", done: true, title: "r", detail: "registered", next: null, link: null },
      { key: "trace", done: true, title: "t", detail: "1 trace", next: null, link: null },
      { key: "score", done: false, title: "s", detail: "", next: "score it", link: null },
      { key: "improve", done: false, title: "i", detail: "", next: "improve", link: null }],
    registration: { display_name: "Support", integration: "sdk", framework: null, owner_source: "support-prod", sdk_version: "0.1", effective_level: "OBSERVE" },
    traces: { count: 3, by_environment: {}, last: { id: "a".repeat(32), status: "COMPLETED", started_at: "", environment: "live", telemetry_status: "complete" } },
    datasets: [], evaluations: [], ...o };
}

describe("connection state", () => {
  it("is confirmed only with an SDK registration and a trace from the source", () => {
    expect(connectionState(status())?.state).toBe("confirmed");
    expect(connectionState(status({ traces: { count: 0, by_environment: {}, last: null } }))?.state).toBe("registered_no_traces");
    expect(connectionState(status({ registration: null }))).toMatchObject({ state: "not_seen", label: expect.stringMatching(/not registered/) });
    expect(connectionState(status({ registration: null, traces: { count: 0, by_environment: {}, last: null } }))?.label).toMatch(/nothing received/);
    expect(connectionState(null)).toBeNull();
  });

  it("guides use the real SDK API and never contain a secret value", () => {
    expect(GUIDES.map((g) => g.key)).toEqual(["python", "langgraph", "http", "runner"]);
    expect(GUIDES.find((g) => g.key === "python")!.snippet).toMatch(/V3Client\([\s\S]*trace_tool\("lookup_order", effect="read"\)/);
    expect(GUIDES.find((g) => g.key === "langgraph")!.snippet).toMatch(/LangGraphV3Handler/);
    expect(JSON.stringify(GUIDES)).not.toMatch(/atk_|Bearer /);
  });
});

describe("integrations page", () => {
  it("claims nothing until the server confirms it", async () => {
    const st = vi.spyOn(onboardingApi, "status").mockResolvedValue(status());
    render(<Integrations />);
    expect(screen.queryByTestId("connection-state")).toBeNull();
    fireEvent.change(screen.getByLabelText("Agent id"), { target: { value: "support-triage" } });
    fireEvent.change(screen.getByLabelText("Source"), { target: { value: "support-prod" } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Check" })); });
    expect(st).toHaveBeenCalledWith("support-triage", "support-prod");
    expect(screen.getByTestId("connection-state").getAttribute("data-state")).toBe("confirmed");
    expect(screen.getByTestId("key-binding").textContent).toMatch(/runner[\s\S]*approve anything/);
    fireEvent.click(screen.getByRole("tab", { name: "LangGraph agent" }));
    expect(screen.getByTestId("guide-langgraph")).toBeTruthy();
  });

  it("shows a refusal instead of a status", async () => {
    vi.spyOn(onboardingApi, "status").mockRejectedValue(new ApiError(403, "onboarding status needs the read scope", "forbidden"));
    render(<Integrations />);
    fireEvent.change(screen.getByLabelText("Agent id"), { target: { value: "a" } });
    fireEvent.change(screen.getByLabelText("Source"), { target: { value: "b" } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Check" })); });
    expect(screen.getByText("You can't check this source")).toBeTruthy();
    expect(screen.queryByTestId("connection-state")).toBeNull();
  });
});

describe("onboarding", () => {
  it("separates server-confirmed steps from guidance and links the later workflows", () => {
    render(<Onboarding />);
    expect(screen.getByTestId("legend").textContent).toMatch(/confirmed by the server/);
    expect(screen.getByTestId("step-8").textContent).toMatch(/positive average never overrides a failing gate/);
    expect(screen.getByTestId("step-9").querySelector('a[href="/improve"]')).not.toBeNull();
    expect(screen.getByTestId("step-8").textContent).not.toMatch(/done/); // no status checked: no done badge
  });
});

describe("workspace summary", () => {
  it("shows server totals, capped counts and '—' on failure", async () => {
    vi.spyOn(api, "get").mockImplementation(async (path: string) => {
      if (path.startsWith("/traces")) return { total: 12 } as never;
      if (path.startsWith("/v3/evaluations")) throw new ApiError(403, "no", "forbidden");
      if (path.startsWith("/v3/proposals")) return { total: 4 } as never;
      if (path.startsWith("/v3/improvement-experiments")) return { items: Array.from({ length: 200 }, () => ({ status: "CREATED" })) } as never;
      return { items: [{ status: "PROPOSED" }, { status: "APPROVED" }] } as never;
    });
    render(<WorkspaceSummary />);
    await act(async () => {});
    expect(screen.getByTestId("tile-Traces with problems").textContent).toMatch(/12/);
    expect(screen.getByTestId("tile-Evaluations").textContent).toMatch(/—/);
    expect(screen.getByTestId("tile-Proposals awaiting review").getAttribute("href")).toBe("/improve?review=PROPOSED&screen=VALID");
    expect(screen.getByTestId("tile-Experiments awaiting approval").textContent).toMatch(/200\+/);
    expect(screen.getByTestId("tile-Releases awaiting review").textContent).toMatch(/^Releases awaiting review1/);
  });
});
