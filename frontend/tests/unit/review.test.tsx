// W3: the improvement review workspace. Labels and order come from recorded fields; missing stages say so; a measured
// improvement never reads as a passed gate; self-review is always a development exception.
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { experimentsApi, type Experiment, type Proposal } from "@/lib/improve";
import { outcomesOf, provenanceChain, queueFilters, reviewApi, reviewLabel, tabOf } from "@/lib/review";
import { OutcomeNotice, Outcomes, ProvenanceChain, ReviewBadge, ReviewWorkspace } from "@/components/improve/Review";

let search = "";
const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace }), usePathname: () => "/improve",
  useSearchParams: () => new URLSearchParams(search) }));
afterEach(() => { vi.restoreAllMocks(); search = ""; replace.mockReset(); });

const HOSTILE = '<img src=x onerror=alert(1)><a href="https://evil.example">x</a>';

function experiment(results: Partial<NonNullable<Experiment["results"]>> | null, o: Partial<Experiment> = {}): Experiment {
  return { id: "x".repeat(32), status: "COMPLETED", purpose: "improvement", agent_id: "halcyon-rag", measure_rule: "i3-measure/1",
    approved_at: "2026-12-01T05:00:00Z", baseline_config: { name: "rag-baseline" }, candidate_config: { name: "candidate" },
    gate: { id: "g".repeat(32) }, evaluation: { id: "e".repeat(32) }, proposal: { id: "p".repeat(32), generation_id: "n".repeat(32) },
    authorization: { proposal: { approved_by: "key:a", reviewed_at: null }, experiment: { approved_by: "key:p2-owner-dev", approved_at: "", created_by: "key:p2-owner-dev",
      self_approval: true, basis: "development exception", auth_mode: "token", note: null } },
    results: results === null ? null : { gate_verdict: { verdict: "FAIL", verdict_id: "v".repeat(32), label: "" }, measured_outcome: "IMPROVED",
      measured_change: null, regressions: null,
      release_eligibility: { eligible: false, gate_verdict: "FAIL", gate_verdict_id: "v", blocking: [{ code: "gate_failed", outcome: "FAIL", message: "the gate failed" }], requires: [], label: "" },
      ...results },
    ...o } as unknown as Experiment;
}

function proposal(o: Partial<Proposal> = {}): Proposal {
  return { id: "p".repeat(32), generation_id: "n".repeat(32), position: 0, diagnosis_id: "d".repeat(32), author: "model:ollama/x", title: "t",
    dimension: null, ops: [], patch: [], baseline_config_hash: "1".repeat(64), candidate_config: null, candidate_config_hash: null,
    content_hash: "c".repeat(64), addresses: { facts: [], hypotheses: [], unknown_facts: [] }, rationale: "", expected_effect: "", risks: [],
    estimated_runs: 1, screen_status: "VALID", screen_reasons: [], risk: "low", deterministic_score: null, judge_scores: null, rank: 1,
    selected: true, selection_reason: "", review_status: "APPROVED_FOR_EXPERIMENT", reviewed_by: "key:p2-owner-dev", review_note: null,
    reviewed_at: "2026-12-01T04:00:00Z", labels: {}, experiments: [], ...o };
}

const GEN = { id: "n".repeat(32), diagnosis_id: "d".repeat(32), evaluation_id: "e".repeat(32), status: "COMPLETED", created_at: "2026-12-01T03:00:00Z",
  requested_by: "key:p2-owner-dev", feedback_hash: "f".repeat(64) };

describe("helpers", () => {
  it("keeps the tab and filters in the URL, ignoring unsupported values", () => {
    expect(tabOf("loops")).toBe("loops");
    expect(tabOf("nope")).toBe("queue");
    expect(queueFilters(new URLSearchParams("review=REJECTED&screen=BOGUS&author=human&page=2&agent=halcyon-rag")))
      .toEqual({ agent_id: "halcyon-rag", source: "", review_status: "REJECTED", screen_status: "", author_kind: "human", page: 2 });
  });

  it("labels self-review as a development exception and never treats unverified as independent", () => {
    expect(reviewLabel({ status: "self_review", requested_by: "a", reviewed_by: "a", basis: "x" })).toMatchObject({ kind: "self", text: expect.stringMatching(/development exception/) });
    expect(reviewLabel({ status: "unverified", requested_by: "a", reviewed_by: "b", basis: "x" })).toMatchObject({ kind: "unverified", tone: "neutral" });
    expect(reviewLabel({ status: "independent", requested_by: "a", reviewed_by: "b", basis: "x" })?.tone).toBe("ok");
    expect(reviewLabel({ status: "not_reviewed", requested_by: "a", reviewed_by: null, basis: null })).toBeNull();
  });

  it("keeps measured change, gate verdict and release eligibility apart", () => {
    const o = outcomesOf(experiment({}));
    expect(o).toMatchObject({ measured: "IMPROVED", gate: "FAIL", eligible: false, improvementBlocked: true });
    expect(outcomesOf(experiment({ gate_verdict: { verdict: "PASS", verdict_id: "v", label: "" } })).improvementBlocked).toBe(false);
    expect(outcomesOf(experiment(null))).toMatchObject({ measured: null, gate: null, eligible: null, improvementBlocked: false });
  });

  it("builds the provenance chain without inventing missing stages", () => {
    const stages = provenanceChain({ evaluationId: "e".repeat(32), diagnosis: { id: "d".repeat(32) }, generation: { id: "n".repeat(32) },
      proposal: { id: "p".repeat(32), review_status: "PROPOSED", content_hash: "c", reviewed_by: null, reviewed_at: null },
      experiment: null, validation: null, release: null });
    expect(stages.map((s) => [s.key, s.state])).toEqual([["evaluation", "recorded"], ["diagnosis", "recorded"], ["generation", "recorded"],
      ["proposal", "recorded"], ["experiment", "none_yet"], ["verdict", "none_yet"], ["measured", "none_yet"], ["validation", "none_yet"], ["release", "none_yet"]]);
    const withX = provenanceChain({ evaluationId: null, diagnosis: null, generation: null, proposal: null, experiment: experiment({}), validation: null, release: null });
    expect(withX[0].state).toBe("not_recorded");
    expect(withX.find((s) => s.key === "verdict")).toMatchObject({ state: "recorded", status: "FAIL", href: `/agent-evaluations/verdicts/${"v".repeat(32)}` });
  });
});

describe("components", () => {
  it("shows an IMPROVED result under a failed gate as a failed gate", () => {
    render(<><Outcomes x={experiment({})} /><OutcomeNotice x={experiment({})} /></>);
    expect(screen.getByTestId("improvement-blocked").textContent).toMatch(/The gate fails\..*not a release candidate/);
    expect(screen.getByTestId("outcomes").textContent).toMatch(/Measured.*Gate.*FAIL.*Release.*not eligible/);
  });

  it("badges a self-review", () => {
    const { container } = render(<ReviewBadge a={{ status: "self_review", requested_by: "k", reviewed_by: "k", basis: "b" }} />);
    expect(container.querySelector('[data-review="self"]')?.textContent).toMatch(/development exception/);
  });

  it("renders the provenance chain with 'None yet' for stages that do not exist", async () => {
    const { container } = render(<ProvenanceChain generation={GEN} proposal={proposal()} />);
    await act(async () => {});
    expect(container.querySelector('[data-stage="experiment"]')?.getAttribute("data-state")).toBe("none_yet");
    expect(container.querySelector('[data-stage="release"]')?.textContent).toMatch(/None yet/);
    expect(container.querySelector('[data-stage="generation"]')?.textContent).toMatch(/#ffffffffff/); // feedback hash
  });

  it("follows the newest experiment to its verdict and stops where validation has not happened", async () => {
    vi.spyOn(experimentsApi, "get").mockResolvedValue(experiment({}));
    vi.spyOn(reviewApi, "validations").mockResolvedValue({ items: [] });
    const p = proposal({ experiments: [{ id: "x".repeat(32), status: "COMPLETED", gate_verdict: "FAIL", measured_outcome: "IMPROVED", created_at: "" }] as never });
    const { container } = render(<ProvenanceChain generation={GEN} proposal={p} />);
    await act(async () => {});
    expect(container.querySelector('[data-stage="verdict"]')?.getAttribute("data-state")).toBe("recorded");
    expect(container.querySelector('[data-stage="validation"]')?.getAttribute("data-state")).toBe("none_yet");
  });

  it("lists the queue with titles as text and refusals as authorization states", async () => {
    vi.spyOn(reviewApi, "proposals").mockResolvedValue({ total: 1, limit: 25, offset: 0, items: [{ id: "p".repeat(32), title: HOSTILE,
      agent_id: "halcyon-rag", source: "halcyon-rag-src", author_kind: "model", author: "model:x", review_status: "PROPOSED", screen_status: "VALID",
      risk: "low", dimension: null, rank: 1, selected: true, content_hash: "c".repeat(64), reviewed_by: null, reviewed_at: null, created_at: null,
      generation: { id: "n".repeat(32), diagnosis_id: "d", evaluation_id: "e", status: "COMPLETED", requested_by: "k", created_at: null }, experiment_count: 2 }] });
    const { container, unmount } = render(<ReviewWorkspace />);
    await act(async () => {});
    expect(container.querySelector("img, a[href*='evil']")).toBeNull();
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
    expect(container.querySelector(`a[href="/agent-evaluations/proposals/${"n".repeat(32)}"]`)).not.toBeNull();
    unmount();
    vi.spyOn(reviewApi, "proposals").mockRejectedValue(new ApiError(403, "API key lacks the 'read' scope", "forbidden"));
    render(<ReviewWorkspace />);
    await act(async () => {});
    expect(screen.getByText("You can't view proposals")).toBeTruthy();
  });

  it("opens the experiments tab from the URL and shows the three outcomes per experiment", async () => {
    search = "tab=experiments";
    vi.spyOn(reviewApi, "experiments").mockResolvedValue({ items: [experiment({})] });
    render(<ReviewWorkspace />);
    await act(async () => {});
    expect(screen.getByTestId("improvement-blocked")).toBeTruthy();
    expect(document.querySelector('[data-approval="self"]')).not.toBeNull();
  });
});
