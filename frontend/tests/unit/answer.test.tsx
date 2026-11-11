import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import AnswerPanel from "@/components/AnswerPanel";
import type { ResearchOutput } from "@/lib/api";

const base: ResearchOutput = {
  answer: "24 MWh.", abstained: false, uncertainty: "low", uncertainty_reason: "", conflicting_evidence: null,
  grounding: "invalid_citations", queries: ["battery capacity"], retrieved_passage_ids: [], passages_used: ["bess-spec#1"],
  followups_used: 0, budget: {}, fault_activations: [],
  citations: [
    { passage_id: "bess-spec#1", exists: true, retrieved_in_run: true, support_score: 0.8, supported: true, claim: "24 MWh", matched_terms: [], missing_numbers: [] },
    { passage_id: "bess-spec#7", exists: false, retrieved_in_run: false, support_score: 0, supported: false, claim: "24 MWh", matched_terms: [], missing_numbers: [] },
  ],
};

describe("AnswerPanel", () => {
  it("never presents an answer with invalid citations as verified", () => {
    render(<AnswerPanel output={base} />);
    expect(screen.getByText("Invalid citations")).toBeTruthy();
    expect(screen.getByText("passage does not exist")).toBeTruthy();
    expect(screen.getByText("supported")).toBeTruthy();
    expect(screen.queryByText("Citations verified")).toBeNull();
  });
});
