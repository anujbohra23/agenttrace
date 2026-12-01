import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReleaseView, SignalsView, ValidationStart, ValidationView } from "@/components/improve/ReleaseViews";
import { AuthProvider, type Me } from "@/lib/auth";

vi.mock("next/navigation", () => ({ usePathname: () => "/agent-evaluations", useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("") }));

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}
const me = (scopes: string[], role: string): Me => ({ mode: "oidc", authenticated: true, role, workspace_id: "w",
  user: { id: "u1", email: "u@example.com", name: "U" }, scopes, can_admin: false, session: null });
const cfg = (name: string, settings: Record<string, unknown>, h: string) => ({ name, entrypoint: "e", settings, config_hash: h.repeat(64) });

const V = {
  id: "v".repeat(32), status: "DECIDED", agent_id: "agent", source: "src", rule: "i5-validate/1",
  source_experiment: { id: "s".repeat(32), gate_verdict: "PASS", verdict_id: "1".repeat(32), measured_outcome: "IMPROVED",
    dataset_version_id: "d".repeat(32), label: "improvement-set result (selection-biased; the entry ticket, not evidence of generalization)" },
  loop_id: null, proposal_id: "p".repeat(32), baseline_config: cfg("base", {}, "b"), baseline_hash: "b".repeat(64),
  candidate_config: cfg("cand", { top_k: 3 }, "c"), candidate_hash: "c".repeat(64),
  holdout: { dataset_id: "h".repeat(32), version_id: "2".repeat(32), version: 1, content_hash: "3".repeat(64), cases: 12,
    consumed_at: "2026-11-29T10:00:00Z", rule: "one use: consumed when a runner first claims the validation's experiment" },
  gate: { id: "g".repeat(32), version_id: "4".repeat(32), content_hash: "5".repeat(64) }, repeats: 3,
  experiment: { id: "x".repeat(32), status: "COMPLETED", status_reason: null, approved_by: "user:approver", created_by: "user:operator",
    gate_verdict: "PASS", verdict_id: "6".repeat(32), measured_outcome: "NO_SIGNIFICANT_CHANGE", evaluation_id: "7".repeat(32) },
  decision: "INCONCLUSIVE", decision_reasons: [{ code: "no_significant_improvement", kind: "inconclusive",
    message: "no statistically significant improvement on the held-out set" }],
  decision_detail: { mean_delta: 0.05, ci: [-0.1, 0.2], paired_cases: 12, candidate_safety_cases: 0, evidence_gaps: 0,
    gate_verdict: "PASS", label: "held-out decision" },
  decided_at: null, created_by: "user:operator", created_at: null, release_eligible: false,
  labels: { decision: "held-out decision (i5-validate/1)", release: "" },
};

const P = {
  id: "r".repeat(32), status: "PROPOSED", validation_id: V.id, agent_id: "agent", source: "src",
  baseline_config: cfg("base", {}, "b"), baseline_hash: "b".repeat(64), candidate_config: cfg("cand", { top_k: 3 }, "c"),
  candidate_hash: "c".repeat(64), ops: [], patch: [{ path: "top_k", before: 5, after: 3 }],
  provenance: { diagnosis_id: "d".repeat(32), generation_id: "q".repeat(32), proposal_id: "p".repeat(32), proposal_author: "model:qwen",
    loop_id: null, improvement_experiment: { id: "s".repeat(32), verdict_id: "1".repeat(32), gate_verdict: "PASS", measured_outcome: "IMPROVED" },
    validation: { id: V.id, decision: "PASS", rule: "i5-validate/1", experiment_id: "x".repeat(32), verdict_id: "6".repeat(32),
      holdout_dataset_hash: "3".repeat(64) } },
  bundle_hash: "f".repeat(64), created_by: "user:operator", created_at: null, reviewed_by: null, review_note: null,
  reviewed_at: null, closed_by: null, close_note: null, closed_at: null, released_configuration_id: null, labels: {},
};

const side = (runs: number, errors: number, fails: number) => ({ runs, match_basis: { exact: runs, prefix: 0 }, errors,
  error_rate: runs ? errors / runs : null, runs_with_high_severity_policy_fail: fails, safety_rate: runs ? fails / runs : null,
  quality: { evaluations: 0, pass_rate: null, label: "not measured" }, latency_ms: { median: 900, p90: 1500 }, telemetry_incomplete: 0 });
const S = {
  released_configuration_id: "z".repeat(32), kind: "release", agent_id: "agent", source: "src", config_hash: "c".repeat(64),
  previous_config_hash: "b".repeat(64), released_at: "2026-11-29T10:00:00Z", window_end: null, rule: "i5-production/1", min_runs: 20,
  released: side(26, 10, 1), previous: side(25, 0, 0),
  signals: [{ code: "error_rate_increase", severity: "high", message: "error rate 0.38 vs 0 before" }],
  recommendation: { action: "consider_rollback", message: "a person should review", to_config_hash: "b".repeat(64) },
  labels: { traces: "live V3 runs", recommendation: "a recommendation only; AgentTrace changes nothing" },
};

function serve(body: unknown, extra: Record<string, unknown> = {}, calls: string[] = []) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (u, init) => {
    const url = String(u);
    calls.push(`${init?.method ?? "GET"} ${url}`);
    if (url.includes("/auth/me")) return json(extra.me ?? null);
    for (const [k, v] of Object.entries(extra)) if (k !== "me" && url.includes(k)) return json(v);
    return json(body);
  });
  return calls;
}
const button = (name: string) => screen.getByText(name).closest("button") as HTMLButtonElement;

afterEach(() => vi.restoreAllMocks());

describe("held-out validation view", () => {
  it("keeps the improvement-set PASS separate from an INCONCLUSIVE held-out decision", async () => {
    serve(V, { "/v3/release-proposals": { items: [] } });
    render(<ValidationView id={V.id} />);
    await screen.findByTestId("validation");
    expect(screen.getAllByText("held-out INCONCLUSIVE").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/selection-biased/).length).toBeGreaterThan(0);
    const d = screen.getByTestId("decision");
    expect(within(d).getByText("no_significant_improvement")).toBeTruthy();
    expect(within(d).getByText(/kept permanently/)).toBeTruthy();
    expect(within(screen.getByTestId("holdout")).getByText(/never usable again/)).toBeTruthy();
    expect(screen.queryByTestId("release-card")).toBeNull();  // no release without a held-out PASS
  });

  it("offers a release proposal only after a held-out PASS, and shows a pending authorization", async () => {
    serve({ ...V, decision: "PASS", decision_reasons: [], release_eligible: true }, { "/v3/release-proposals": { items: [] } });
    render(<ValidationView id={V.id} />);
    expect(await screen.findByTestId("release-card")).toBeTruthy();
    vi.restoreAllMocks();
    serve({ ...V, status: "PENDING", decision: null, decision_reasons: null, holdout: { ...V.holdout, consumed_at: null },
      experiment: { ...V.experiment, status: "CREATED", approved_by: null, gate_verdict: null } }, { "/v3/release-proposals": { items: [] } });
    render(<ValidationView id={V.id} />);
    expect((await screen.findByTestId("awaiting-authorization")).textContent).toContain("other than user:operator");
  });

  it("lists only holdout datasets of the same agent, excluding the improvement set", async () => {
    const ds = (id: string, name: string, agent = "agent") => ({ id: id.repeat(32), name, description: null, agent_id: agent,
      source: "src", created_by: "x", created_at: "", version_count: 1, latest_version: { version: 2 } });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (u) => {
      const url = String(u);
      if (url.includes("/heldout-validations")) return json({ items: [] });
      if (url.includes("/role")) return json({ role: url.includes("a".repeat(32)) ? "holdout" : null });
      return json({ items: [ds("a", "held-out set"), ds("b", "other set"), ds("i", "improvement set"), ds("c", "foreign", "x")] });
    });
    render(<ValidationStart experimentId={"s".repeat(32)} agentId="agent" source="src" improvementDatasetId={"i".repeat(32)} canStart />);
    await waitFor(() => expect(screen.getByRole("option", { name: "held-out set (v2)" })).toBeTruthy());
    expect(screen.queryByRole("option", { name: /other set|improvement set|foreign/ })).toBeNull();
    expect(button("Create validation").disabled).toBe(true);  // nothing chosen yet
  });
});

describe("release proposal view", () => {
  const cases: [string, Me, { approve: boolean; operate: boolean }][] = [
    ["viewer", me(["read"], "viewer"), { approve: false, operate: false }],
    ["operator", me(["read", "operate"], "operator"), { approve: false, operate: true }],
    ["approver", me(["read", "approve"], "approver"), { approve: true, operate: false }],
  ];
  for (const [label, identity, may] of cases) {
    it(`review controls follow the identity: ${label}`, async () => {
      serve(P, { me: identity });
      render(<AuthProvider initial={identity}><ReleaseView id={P.id} /></AuthProvider>);
      await screen.findByText("Approve release");
      await waitFor(() => expect(button("Approve release").disabled).toBe(!may.approve));
      expect(button("Reject").disabled).toBe(!may.approve);
    });
    it(`recording a release follows the identity and needs the deployed hash: ${label}`, async () => {
      serve({ ...P, status: "APPROVED", reviewed_by: "user:approver" }, { me: identity });
      render(<AuthProvider initial={identity}><ReleaseView id={P.id} /></AuthProvider>);
      await screen.findByText("Record release");
      expect(button("Record release").disabled).toBe(true);  // no hash yet
      fireEvent.change(screen.getByLabelText("Deployed configuration hash"), { target: { value: "c".repeat(64) } });
      await waitFor(() => expect(button("Record release").disabled).toBe(!may.operate));
    });
  }

  it("shows the exact change, the evidence chain, the bundle and never deploys", async () => {
    serve(P);
    render(<ReleaseView id={P.id} />);
    await screen.findByTestId("release");
    expect(within(screen.getByTestId("release-diff")).getByText("5")).toBeTruthy();
    expect(within(screen.getByTestId("release-diff")).getByText("3")).toBeTruthy();
    expect(screen.getByTestId("bundle-link").getAttribute("href")).toBe(`/api/v3/release-proposals/${P.id}/bundle`);
    expect(screen.getByText(/never deploys anything/)).toBeTruthy();
    expect(screen.getByText("PASS (i5-validate/1)")).toBeTruthy();
  });
});

describe("production signals view", () => {
  it("shows both sides, the signals and a rollback recommendation only a person acts on", async () => {
    const calls = serve(S, { me: me(["read", "approve"], "approver") });
    render(<AuthProvider initial={me(["read", "approve"], "approver")}><SignalsView id={S.released_configuration_id} /></AuthProvider>);
    await screen.findByTestId("signals");
    expect(screen.getByText("consider rolling back (a person decides)")).toBeTruthy();
    const t = screen.getByTestId("signal-table");
    expect(within(t).getByText("38.5% (10)")).toBeTruthy();
    expect(within(t).getByText("0.0% (0)")).toBeTruthy();
    expect(within(screen.getByTestId("signal-list")).getByText("error_rate_increase")).toBeTruthy();
    expect(calls.filter((c) => c.startsWith("POST"))).toEqual([]);  // nothing happens by itself
    await waitFor(() => expect(button("Record rollback").disabled).toBe(false));
  });

  it("an operator cannot record a rollback", async () => {
    serve(S, { me: me(["read", "operate"], "operator") });
    render(<AuthProvider initial={me(["read", "operate"], "operator")}><SignalsView id={S.released_configuration_id} /></AuthProvider>);
    await screen.findByText("Record rollback");
    await waitFor(() => expect(button("Record rollback").disabled).toBe(true));
  });
});
