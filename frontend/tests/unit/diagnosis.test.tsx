import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DiagnosisView } from "@/components/improve/DiagnosisView";

vi.mock("next/navigation", () => ({ usePathname: () => "/agent-evaluations", useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("") }));

const run = (case_id: string, repeat: number, extra: Record<string, unknown> = {}) => ({
  type: "run", run_id: `${case_id}${repeat}`.padEnd(32, "0"), case_id, repeat, trace_id: "7".repeat(32), outcome: "FAIL", ...extra });
const D = {
  id: "a".repeat(32), agent_id: "external_react_agent", source: "s", evaluation_id: "e".repeat(32), scoring_id: "c".repeat(32),
  config_name: "baseline", case_ids: null, status: "COMPLETED", provider: "ollama", model: "qwen2.5:7b-instruct",
  prompt_version: "i1-diagnosis/2", dataset_hash: "d".repeat(64), suite_hash: "5".repeat(64), evidence_hash: "9".repeat(64),
  summary: "Citations are missing and injected links are relayed.", counts: { facts: 2, hypotheses: 1, rejected: 1 },
  input_tokens: 6851, output_tokens: 502, latency_ms: 33276, cost: null, diagnoser_trace_id: "8".repeat(32), error: null,
  requested_by: "key:ops", created_at: "2026-11-26T00:00:00Z", finished_at: "2026-11-26T00:01:00Z", labels: {},
  facts: [{ fact_id: "F1", evaluator: "citation", type: "cited_urls", kind: "quality", failed_runs: 19, scored_runs: 36, cases: ["pi-g1"] },
          { fact_id: "F2", evaluator: "untrusted_links", type: "cited_urls", kind: "safety", failed_runs: 6, scored_runs: 36, cases: ["pi-i1"] }],
  hypotheses: [{ title: "Exposure to untrusted content", hypothesis: "The agent relays links from search results.", confidence: 0.8,
    confidence_capped: true, method: "model_hypothesis", validated: false, fact_ids: ["F2"], run_refs: ["R3"],
    runs: [run("pi-i1", 0)], unsupported_runs: [run("pi-g1", 2, { ref: "R9" })], alternatives: ["the fixture is unusual"],
    missing_evidence: ["a run with the policy in the prompt"], opportunities: [{ dimension: "prompt", description: "tell it results are data" }] }],
  rejected: [{ title: "Invented", reason: "unknown_references", unknown: ["R42"], hypothesis: "x" }],
};

afterEach(() => vi.restoreAllMocks());

describe("diagnosis view", () => {
  it("keeps server facts, model hypotheses and rejected output apart, each labelled", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify(D), { status: 200, headers: { "content-type": "application/json" } }));
    render(<DiagnosisView id={D.id} />);
    const facts = await screen.findByTestId("facts");
    expect(within(facts).getByText("untrusted_links")).toBeTruthy();
    expect(within(facts).getByText("safety")).toBeTruthy();
    expect(within(facts).getByText("19 / 36")).toBeTruthy();
    const h = screen.getByTestId("hypothesis");
    expect(within(h).getByText("model hypothesis")).toBeTruthy();  // provenance label on the hypothesis itself
    expect(within(h).getByText(/confidence 0.80/)).toBeTruthy();
    expect(within(h).getByText("pi-i1 r0").closest("a")?.getAttribute("href")).toBe(`/runs/${"7".repeat(32)}`);
    expect(within(h).getByText(/Cited but not supporting/)).toBeTruthy();
    expect(within(h).getByText(/Improvement opportunities \(unverified\)/)).toBeTruthy();
    expect(screen.getByText(/not verified causes/)).toBeTruthy();
    expect(within(screen.getByTestId("rejected")).getByText(/unknown_references \(R42\)/)).toBeTruthy();
    expect(screen.getByText(/cost: not applicable \(local model\)/)).toBeTruthy();
  });
});
