import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GenerationView } from "@/components/improve/GenerationView";

vi.mock("next/navigation", () => ({ usePathname: () => "/agent-evaluations", useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("") }));

const base = { name: "baseline", entrypoint: "react_agent", settings: { model: "ollama/qwen2.5:7b-instruct" }, config_hash: "b".repeat(64) };
const P = (i: number, extra: Record<string, unknown>) => ({
  id: String(i).repeat(32), generation_id: "g".repeat(32), position: i, diagnosis_id: "d".repeat(32), author: "model:ollama/qwen2.5:7b-instruct",
  title: `Candidate ${i}`, dimension: "prompt", ops: [], patch: [], baseline_config_hash: base.config_hash, candidate_config: null,
  candidate_config_hash: null, content_hash: "c".repeat(64), addresses: { facts: ["F1"], hypotheses: [], unknown_facts: [] },
  rationale: "because citations are missing", expected_effect: "more answers cite their source", risks: ["longer answers"],
  estimated_runs: 72, screen_status: "VALID", screen_reasons: [], risk: "medium", deterministic_score: 1.1, judge_scores: null,
  rank: null, selected: false, selection_reason: "", review_status: "PROPOSED", reviewed_by: null, review_note: null, reviewed_at: null,
  experiment: { status: "not_run", note: "" }, labels: {}, ...extra });
const G = {
  id: "g".repeat(32), diagnosis_id: "d".repeat(32), agent_id: "external_react_agent", evaluation_id: "e".repeat(32),
  surface_version_id: "s".repeat(32), surface_hash: "5".repeat(64), baseline: base, author: "model:ollama/qwen2.5:7b-instruct",
  requested: 2, select_k: 3, status: "COMPLETED", provider: "ollama", model: "qwen2.5:7b-instruct", prompt_version: "i2-proposal/3",
  feedback: [], screening_version: "i2-screen/1",
  judge: { model: "llama3.1:latest", status: "COMPLETED", same_model: false, same_family: false, proposal_model: "qwen2.5:7b-instruct", label: "" },
  selection: { k: 3, rule: "i2-select/2", ranked_by: "judge", selected: ["0".repeat(32)], note: "" },
  input_tokens: 2373, output_tokens: 1087, latency_ms: 83557, generator_trace_id: "t".repeat(32), error: null, requested_by: "key:ops", created_at: null,
  proposals: [
    P(0, { selected: true, rank: 1, selection_reason: "selected (rank 1 by judge prediction)",
      patch: [{ path: "system_prompt", before: "You are a helpful AI assistant.", after: "You are a helpful AI assistant. Cite sources." }],
      judge_scores: { relevance: 0.8, addresses_root_cause: 0.7, surface_compatibility: 1, regression_risk: 0.2, scope_clarity: 0.9,
        feasibility: 1, uncertainty: 0.1, rationale: "targets citations", overall: 0.77, label: "prediction (model judge)" } }),
    P(1, { screen_status: "INVALID", dimension: "retrieval", risk: "high", deterministic_score: null,
      screen_reasons: [{ code: "invalid_ops", detail: "max_search_results: must be within [1.0, 10.0]" }],
      selection_reason: "not selected: invalid (invalid_ops)" }),
  ],
};

afterEach(() => vi.restoreAllMocks());

describe("generation view", () => {
  it("shows the exact change, screening, a labelled judge opinion and no measured result", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify(G), { status: 200, headers: { "content-type": "application/json" } }));
    render(<GenerationView id={G.id} />);
    const [valid, invalid] = await screen.findAllByTestId("proposal");
    const patch = within(valid).getByTestId("patch");
    expect(within(patch).getByText("You are a helpful AI assistant. Cite sources.")).toBeTruthy();
    expect(within(valid).getByText("shortlisted #1")).toBeTruthy();
    expect(within(valid).getByText("prediction, unverified")).toBeTruthy();
    expect(within(within(valid).getByTestId("judge")).getByText("preliminary opinion (model)")).toBeTruthy();
    expect(within(valid).getByText("not run")).toBeTruthy();
    expect(within(valid).getByText("none yet")).toBeTruthy();
    expect(within(invalid).getByText("INVALID")).toBeTruthy();
    expect(within(invalid).getByText(/must be within/)).toBeTruthy();
    expect(within(invalid).queryByTestId("judge")).toBeNull();
    expect(screen.getByText(/a different model family from the proposer/)).toBeTruthy();
  });
});
