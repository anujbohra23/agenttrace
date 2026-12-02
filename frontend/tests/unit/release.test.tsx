// W4: release readiness and configuration history. Eligibility is not release, release is not deployment, diffs are
// only computed from recorded settings, and self-review is a development exception.
import { act, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { configApi, diffSettings, originHref, releaseState, type ConfigVersion } from "@/lib/releaseWorkspace";
import { releasesApi, type ReleaseProposal } from "@/lib/releases";
import { ConfigHistory } from "@/components/release/ConfigHistory";
import { ReleaseWorkspace } from "@/components/release/ReleaseWorkspace";

let search = "";
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/release",
  useSearchParams: () => new URLSearchParams(search) }));
afterEach(() => { vi.restoreAllMocks(); search = ""; });

const H = (c: string) => c.repeat(64);
function version(o: Partial<ConfigVersion> = {}): ConfigVersion {
  return { config_hash: H("a"), names: ["rag-baseline"], sources: ["src"], entrypoint: "rag", settings: { top_k: 3, labels: { on: false } },
    settings_from: "evaluation:e", parents: [], first_seen: "2026-11-30T10:00:00Z", last_seen: "2026-12-01T10:00:00Z", released: false,
    origins: [{ kind: "evaluation", id: "e".repeat(32), at: null, status: "completed", by: null }], ...o };
}

function proposal(o: Partial<ReleaseProposal> = {}): ReleaseProposal {
  return { id: "r".repeat(32), status: "APPROVED", validation_id: "v".repeat(32), agent_id: "agent-x", source: "src", baseline_config: {} as never,
    baseline_hash: H("a"), candidate_config: {} as never, candidate_hash: H("b"), ops: [], patch: [],
    provenance: { diagnosis_id: "d", generation_id: "g", proposal_id: "p", proposal_author: "model:x", loop_id: null,
      improvement_experiment: { id: "x".repeat(32), verdict_id: "vv", gate_verdict: "PASS", measured_outcome: "IMPROVED" },
      validation: { id: "v".repeat(32), decision: "PASS", rule: "i5", experiment_id: "y", verdict_id: "z", holdout_dataset_hash: "h" } },
    bundle_hash: H("c"), created_by: "key:ops", created_at: "2026-12-01T10:00:00Z", reviewed_by: "key:ops", review_note: null, reviewed_at: null,
    closed_by: null, close_note: null, closed_at: null, released_configuration_id: null, labels: {}, ...o } as unknown as ReleaseProposal;
}

describe("helpers", () => {
  it("compares recorded settings structurally and refuses to guess without them", () => {
    const d = diffSettings(version(), version({ config_hash: H("b"), settings: { top_k: 5, labels: { on: true }, policy: "sources_only" } }));
    expect(d).toEqual({ available: true, changes: [
      { path: "labels.on", kind: "changed", before: false, after: true },
      { path: "policy", kind: "added", after: "sources_only" },
      { path: "top_k", kind: "changed", before: 3, after: 5 }] });
    expect(diffSettings(version({ settings: null }), version())).toMatchObject({ available: false, reason: expect.stringMatching(/no readable record/) });
    expect(diffSettings(undefined, version())).toMatchObject({ available: false });
  });

  it("links each origin to its own record page", () => {
    expect(originHref({ kind: "proposal_candidate", id: "p", at: null, status: null, by: null, ref: "gen" })).toBe("/agent-evaluations/proposals/gen");
    expect(originHref({ kind: "proposal_candidate", id: "p", at: null, status: null, by: null })).toBeNull();
    expect(originHref({ kind: "released", id: "rc", at: null, status: null, by: null })).toBe("/agent-evaluations/released/rc");
  });

  it("keeps approval and recorded release apart", () => {
    expect(releaseState(proposal())).toMatchObject({ decision: "APPROVED", released: false, releaseLabel: "approved, not recorded as released" });
    expect(releaseState(proposal({ status: "RELEASED", released_configuration_id: "rc" })).releaseLabel).toMatch(/AgentTrace never deploys/);
  });
});

describe("configuration history", () => {
  it("shows recorded lineage, released marks and unavailable diffs", async () => {
    search = `agent=agent-x&hash=${H("b")}`;
    vi.spyOn(configApi, "history").mockResolvedValue({ agent_id: "agent-x", source: null, truncated: [], labels: {}, items: [
      version(), version({ config_hash: H("b"), names: ['<img src=x onerror=alert(1)>'], parents: [H("a")], settings: { top_k: 5, labels: { on: false } }, released: true,
        origins: [{ kind: "released", id: "rc".padEnd(32, "0"), at: null, status: "release", by: "key:ops" }] }),
      version({ config_hash: H("d"), parents: [H("a")], settings: null })] });
    const { container } = render(<ConfigHistory />);
    await act(async () => {});
    const b = screen.getByTestId(`config-${H("b").slice(0, 12)}`);
    expect(within(b).getByText("recorded as released")).toBeTruthy();
    expect(within(b).getByTestId("diff").textContent).toMatch(/top_k.*changed.*3.*5/);
    expect(screen.getByTestId(`config-${H("d").slice(0, 12)}`).querySelector('[data-testid="diff-unavailable"]')).not.toBeNull();
    expect(container.querySelector("img")).toBeNull(); // names are text
    expect(container.querySelector(`a[href="/agent-evaluations/released/${"rc".padEnd(32, "0")}"]`)).not.toBeNull();
  });

  it("asks for an agent first and shows refusals as authorization states", async () => {
    const { unmount } = render(<ConfigHistory />);
    expect(screen.getByText("Its configurations are listed by content hash.")).toBeTruthy();
    unmount();
    search = "agent=agent-x";
    vi.spyOn(configApi, "history").mockRejectedValue(new ApiError(403, "API key lacks the 'read' scope", "forbidden"));
    render(<ConfigHistory />);
    await act(async () => {});
    expect(screen.getByText("You can't view configuration history")).toBeTruthy();
  });
});

describe("release workspace", () => {
  it("never shows an approved proposal as released and labels self-review", async () => {
    vi.spyOn(configApi, "releaseProposals").mockResolvedValue({ items: [
      { ...proposal(), review_authorization: { status: "self_review", requested_by: "key:ops", reviewed_by: "key:ops", basis: "dev" } }] });
    vi.spyOn(releasesApi, "recentValidations").mockResolvedValue({ items: [] });
    render(<ReleaseWorkspace />);
    await act(async () => {});
    const row = screen.getByTestId(`release-${"r".repeat(32)}`);
    expect(within(row).getByTestId("release-status").textContent).toMatch(/not released.*nobody has recorded applying it/);
    expect(row.querySelector('[data-review="self"]')?.textContent).toMatch(/development exception/);
    expect(screen.getByText("No held-out validations")).toBeTruthy();
  });

  it("shows refusals as authorization states", async () => {
    vi.spyOn(configApi, "releaseProposals").mockRejectedValue(new ApiError(403, "runner keys cannot use this endpoint", "forbidden"));
    vi.spyOn(releasesApi, "recentValidations").mockResolvedValue({ items: [] });
    render(<ReleaseWorkspace />);
    await act(async () => {});
    expect(screen.getByText("You can't view release proposals")).toBeTruthy();
  });
});
