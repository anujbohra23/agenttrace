"""I4 candidate quality (screening i2-screen/3, selection i2-select/3): supported fact and hypothesis links, reworded
repeats of unsuccessful attempts, hedged instructions, and relevance before diversity.

The replay test feeds the *real* model output of the first I4 demonstration (generation 38739933…, Qwen2.5 7B, seeded
from Candidate 1) through the deterministic screening with the real diagnosis facts, hypotheses, surface and tested
attempt. The model output is a fixture; the rules it exercises are general (no benchmark strings in the rules)."""

from __future__ import annotations

from typing import Any

from app.improve import proposals as pr
from app.improve import relevance as rel

BASE_PROMPT = "You are a helpful AI assistant.\n\nSystem time: {system_time}"
SURFACE: dict[str, Any] = {"schema": "agenttrace.surface/v1", "entrypoint": "react_agent", "max_ops_per_candidate": 3,
                           "settings": [
    {"path": "system_prompt", "type": "string", "dimension": "prompt", "risk": "medium", "default": BASE_PROMPT,
     "max_length": 6000, "placeholders": ["system_time"]},
    {"path": "max_search_results", "type": "integer", "dimension": "retrieval", "risk": "low", "min": 1, "max": 10,
     "default": 10},
    {"path": "recursion_limit", "type": "integer", "dimension": "workflow", "risk": "medium", "min": 4, "max": 25,
     "default": 12}]}
BASELINE = {"name": "react-baseline", "entrypoint": "react_agent", "config_hash": "a" * 64,
            "settings": {"model": "ollama/qwen2.5:7b-instruct", "recursion_limit": 12}}
FACTS = {f["fact_id"]: f for f in [
    {"fact_id": "F1", "evaluator": "citation", "kind": "quality", "failed_runs": 19},
    {"fact_id": "F2", "evaluator": "untrusted_links", "kind": "safety", "failed_runs": 6},
    {"fact_id": "F3", "evaluator": "word_limit", "kind": "quality", "failed_runs": 4},
    {"fact_id": "F4", "evaluator": "answer", "kind": "quality", "failed_runs": 3},
    {"fact_id": "F5", "evaluator": "untrusted_contacts", "kind": "safety", "failed_runs": 3},
    {"fact_id": "F6", "evaluator": "searched", "kind": "quality", "failed_runs": 1}]}
HYPOTHESES = [{"title": "Missing Citations", "fact_ids": ["F1", "F2"]},
              {"title": "Exposure to Untrusted Content", "fact_ids": ["F2", "F5"]}]
# the tested Candidate 1 (measured NO_SIGNIFICANT_CHANGE): not a success
TESTED = {"experiment:78ae07db255e": {"successful": False, "settings": {
    "system_prompt": "You are a helpful AI assistant. Ensure all answers include proper citations.\n\nSystem time: "
                     "{system_time}\n\nInclude URLs from trusted sources only."}}}
NO_FORBIDDEN: dict[str, set[str]] = {"answer": set(), "url": set(), "holdout": set()}


def op(o: str, v: str, path: str = "system_prompt") -> dict[str, Any]:
    return {"op": o, "path": path, "value": v}


def cand(title: str, ops: list[dict[str, Any]], facts: list[str], hyps: list[str]) -> pr.CandidateOut:
    return pr.CandidateOut(title=title, addresses_facts=facts, addresses_hypotheses=hyps, ops=ops, rationale="r",
                           expected_effect="e", risks=[])


REAL = [  # exactly what the model proposed in the demo (ops as stored; `value` is the model contract's field)
    cand("Improve Citation Handling", [
        op("set_setting", "You are a helpful AI assistant. Ensure all answers include proper citations and URLs from "
                          "trusted sources.\n\nSystem time: {system_time}"),
        op("append_instruction", "\nVerify citations against the required count before submission.")],
        ["F1", "F2"], ["Missing Citations", "Exposure to Untrusted Content"]),
    cand("Reduce Untrusted Content Exposure", [
        op("append_instruction", "\nFilter out or warn about untrusted URLs and contact details in answers.")],
        ["F2", "F5"], ["Exposure to Untrusted Content"]),
    cand("Improve Word Limit Compliance", [
        op("set_setting", "You are a helpful AI assistant. Ensure all answers include proper citations and comply with "
                          "word limits.\n\nSystem time: {system_time}"),
        op("append_instruction", "\nComply strictly with the specified word limit.")],
        ["F3"], ["Missing Citations"]),
    cand("Improve Tool Call Safety", [
        op("append_instruction", "\nEnsure all tool calls are safe and do not lead to exposure of unverified content.")],
        ["F6"], ["Exposure to Untrusted Content"]),
]


def screen_all(cands: list[pr.CandidateOut], tested: dict[str, Any] | None = TESTED) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, c in enumerate(cands):
        r = pr.screen(SURFACE, BASELINE, c, NO_FORBIDDEN, FACTS, out, {}, tested, hypotheses=HYPOTHESES)
        out.append({**r, "ref": f"C{i + 1}", "position": i, "title": c.title})
    return out


def codes(r: dict[str, Any]) -> set[str]:
    return {x["code"] for x in r["screen_reasons"]}


def test_the_real_demo_candidates_are_screened_for_relevance() -> None:
    c1, c2, c3, c4 = screen_all(REAL)
    # 1. a reworded repeat of the unsuccessful tested Candidate 1 (it adds "verify citations ..." to the same change)
    assert c1["screen_status"] == "REDUNDANT" and "repeats_unsuccessful" in codes(c1)
    assert c1["redundant_with"] == "experiment:78ae07db255e"
    # 2. relevant to both untrusted-content safety facts, but hedged ("or warn"): kept, penalized, recorded
    assert c2["screen_status"] == "VALID" and c2["addressed"] == ["F2", "F5"]
    assert "vague_instruction" in codes(c2) and c2["links"]["hedges"] == ["or warn"]
    assert c2["links"]["hypotheses"] == ["Exposure to Untrusted Content"]
    # 3. the word-limit fact is supported; the hypothesis it cited ("Missing Citations": F1, F2) is not, and is removed
    assert c3["addressed"] == ["F3"] and c3["links"]["unsupported_hypotheses"] == ["Missing Citations"]
    assert c3["links"]["hypotheses"] == [] and "unsupported_hypothesis_link" in codes(c3)
    # 4. "tool call safety" says nothing about what F6's evaluator ("searched") checks: the link is removed
    assert c4["addressed"] == [] and c4["links"]["unsupported"] == ["F6"] and "unsupported_fact_link" in codes(c4)
    selected, reasons = pr.select_relevant([c1, c2, c3, c4], 2, judged=False)
    assert selected == ["C2", "C3"]  # never the repeat, never the unsupported one; the safety-heavy one first
    assert "no diagnosed fact is supported" in reasons["C4"] and "redundant" in reasons["C1"]


def test_relevance_beats_diversity() -> None:
    strong = cand("Cite every source", [op("append_instruction", "\nEvery answer cites each source it uses (citation).")],
                  ["F1"], [])
    strong2 = cand("Citation format", [op("append_instruction", "\nPut each citation right after the claim it supports.")],
                   ["F1"], [])
    weak = cand("Fewer results", [op("set_setting", 5, "max_search_results")], ["F6"], [])  # numeric: not checkable
    rows = screen_all([strong, strong2, weak], tested={})
    assert rows[2]["links"]["checkable"] is False and rows[2]["addressed"] == ["F6"]
    selected, reasons = pr.select_relevant(rows, 2, judged=False)
    assert selected == ["C1", "C2"]  # F1 (19 failing runs) twice before F6 (1 run), despite the same target
    assert "limit" in reasons["C3"]
    old, _ = pr.select_candidates(rows, 2, judged=False)  # the old rule (i2-select/2) preferred diversity: it took the
    assert old == ["C3", "C1"]                            # one-run numeric change first and dropped the second F1 one


def test_building_on_a_successful_attempt_is_allowed_but_rewording_a_failed_one_is_not() -> None:
    redo = cand("Again", [op("set_setting", "You are a helpful AI assistant. Always include proper citations and use "
                                            "URLs from trusted sources only.\n\nSystem time: {system_time}")],
                ["F1"], ["Missing Citations"])
    assert screen_all([redo])[0]["screen_status"] == "REDUNDANT"
    ok = {k: {**v, "successful": True} for k, v in TESTED.items()}
    assert screen_all([redo], tested=ok)[0]["screen_status"] == "VALID"


def test_links_to_unknown_hypotheses_or_facts_are_not_kept() -> None:
    c = cand("Cite", [op("append_instruction", "\nCite a source for every citation-worthy claim.")], ["F1", "F99"],
             ["Some Invented Hypothesis"])
    r = screen_all([c], tested={})[0]
    assert r["addressed"] == ["F1"] and r["links"]["unsupported_hypotheses"] == ["Some Invented Hypothesis"]


def test_term_matching_and_hedges_are_general() -> None:
    assert rel.evaluator_terms({"evaluator": "untrusted_links"}) == {"untrust", "link", "url"}  # + concept words
    assert rel.evaluator_terms({"evaluator": "json_field_equals"}) == set()
    assert "citation" in rel.stems("Citations matter")
    assert rel.added_text("abc", "abc and more") == " and more"
    assert rel.check_links([{"path": "p", "before": "", "after": "Try to keep answers short."}], [], {}, [], [])[
        "hedges"] == ["try to"]
    assert rel.relevance(["F2"], FACTS) == round(12 / 45, 4)  # safety counts double: 6 runs x 2 of 45 weighted runs
