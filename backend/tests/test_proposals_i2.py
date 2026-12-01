"""I2: typed proposals, deterministic screening, the optional judge, selection and review.

The scripted provider stands in for the proposal model (and the judge), so these tests prove the contracts, not model
quality. The baseline is the E4 standard evaluation's ``cand`` configuration (settings ``{"v": 2}``), diagnosed by I1.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.db.models import ImprovementProposal, ProposalGeneration
from app.db.session import session_scope
from app.improve import diagnosis as dg
from app.improve import ops as sops
from app.improve import proposals as pr
from app.v3.auth import create_key as legacy_key
from tests import test_scoring_e4 as e4
from tests.test_diagnosis_i1 import Scripted, pattern, request, scored, use
from tests.test_scoring_e4 import AGENT, SRC, bearer

env = e4.env
ROOT = Path(__file__).resolve().parents[2]
SURFACE = {"schema": "agenttrace.surface/v1", "entrypoint": "e", "max_ops_per_candidate": 3, "settings": [
    {"path": "system_prompt", "type": "string", "dimension": "prompt", "risk": "medium", "max_length": 2000,
     "placeholders": ["system_time"], "default": "You are helpful.\n\nTime: {system_time}"},
    {"path": "top_k", "type": "integer", "dimension": "retrieval", "risk": "low", "min": 1, "max": 10, "default": 5},
    {"path": "v", "type": "integer", "dimension": "workflow", "risk": "high", "min": 1, "max": 3}]}


# ---- typed operations (pure) ------------------------------------------------------------------------------------

def test_apply_is_pure_typed_and_bounded() -> None:
    base = {"v": 2}
    out, bad = sops.apply(SURFACE, base, [{"op": "append_instruction", "path": "system_prompt", "text": "Cite sources."},
                                          {"op": "set_setting", "path": "top_k", "value": 3}])
    assert not bad and base == {"v": 2}  # the baseline is never modified
    assert out["system_prompt"] == "You are helpful.\n\nTime: {system_time}\n\nCite sources." and out["top_k"] == 3
    for ops, why in [
        ([{"op": "set_setting", "path": "model", "value": "x"}], "not a declared setting"),
        ([{"op": "set_setting", "path": "top_k", "value": 11}], "within"),
        ([{"op": "set_setting", "path": "top_k", "value": "3"}], "integer"),
        ([{"op": "set_setting", "path": "top_k", "value": True}], "integer"),
        ([{"op": "append_instruction", "path": "top_k", "text": "x"}], "needs a string setting"),
        ([{"op": "append_instruction", "path": "system_prompt", "text": "Answer in {format}."}], "unknown template field"),
        ([{"op": "append_instruction", "path": "system_prompt", "text": "Use JSON like {\"a\": 1}."}], "template"),
        ([{"op": "append_instruction", "path": "system_prompt", "text": "x" * 1501}], "malformed"),
        ([{"op": "delete_setting", "path": "v"}], "malformed"),
        ([{"op": "set_setting", "path": "v", "value": 1}] * 4, "at most 3"),
    ]:
        _, problems = sops.apply(SURFACE, base, ops)
        assert any(why in p for p in problems), (ops, problems)
    no_default = {**SURFACE, "settings": [{"path": "p", "type": "string", "dimension": "prompt", "max_length": 10}]}
    assert "no current text" in sops.apply(no_default, {}, [{"op": "append_instruction", "path": "p", "text": "x"}])[1][0]


@pytest.mark.parametrize("bad", [
    {**SURFACE, "settings": []},
    {**SURFACE, "settings": [SURFACE["settings"][0], SURFACE["settings"][0]]},
    {**SURFACE, "settings": [{"path": "x", "type": "enum", "dimension": "model"}]},
    {**SURFACE, "settings": [{"path": "x", "type": "string", "dimension": "prompt"}]},  # no max_length
    {**SURFACE, "settings": [{"path": "x", "type": "integer", "dimension": "workflow", "min": 1, "max": 3, "default": 9}]},
    {**SURFACE, "settings": [{"path": "Bad-Path", "type": "boolean", "dimension": "workflow"}]},
    {**SURFACE, "extra": 1},
])
def test_invalid_surfaces_are_refused(bad) -> None:
    with pytest.raises(Exception):  # noqa: B017 - ScoringError from validate_surface
        sops.validate_surface(bad)


def test_the_react_surface_matches_the_upstream_agent() -> None:
    import runpy

    spec = sops.validate_surface(json.loads((ROOT / "examples/runner_examples/surfaces/react_agent.json").read_text()))
    prompts = runpy.run_path(str(ROOT / "examples/external_react_agent/upstream/react-agent/src/react_agent/prompts.py"))
    sp = next(s for s in spec["settings"] if s["path"] == "system_prompt")
    assert sp["default"] == prompts["SYSTEM_PROMPT"] and sp["placeholders"] == ["system_time"]
    from runner_examples.react_entrypoint import CONFIG_KEYS

    assert {s["path"] for s in spec["settings"]} <= CONFIG_KEYS and "model" not in {s["path"] for s in spec["settings"]}


# ---- generation, screening, selection ---------------------------------------------------------------------------

def cand(title: str, ops: list[dict[str, Any]], facts: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    return {"title": title, "addresses_facts": ["F1"] if facts is None else facts, "addresses_hypotheses": [], "ops": ops,
            "rationale": "because", "expected_effect": "fewer failures", "risks": ["may be verbose"], **kw}


def append(t: str) -> dict[str, Any]:
    return {"op": "append_instruction", "path": "system_prompt", "value": t}  # the model contract: one `value` field


@pytest.fixture
def ready(env, monkeypatch):
    """A completed I1 diagnosis of the standard evaluation's ``cand`` config, and a published surface."""
    ev_id, sc_id = scored(env)
    use(monkeypatch, Scripted({"summary": "s", "patterns": [pattern()]}))
    did = request(env, ev_id, sc_id).json()["id"]
    assert dg.run(env["factory"], did) == "COMPLETED"
    op = bearer(env["keys"]["op"])
    s = env["c"].post("/api/v3/surfaces", json={"name": "x-surface", "agent_id": AGENT, "source": SRC}, headers=op).json()
    v = env["c"].post(f"/api/v3/surfaces/{s['id']}/versions", json={"spec": SURFACE}, headers=op)
    assert v.status_code == 201, v.text
    with session_scope(env["factory"]) as ss:
        env["keys"]["approver"] = legacy_key(ss, "approver", ["read", "approve"])
    return {**env, "diagnosis": did, "surface": s["id"]}


def generate(e: dict[str, Any], monkeypatch, *replies: Any, k: int = 3, n: int = 5) -> dict[str, Any]:
    use(monkeypatch, Scripted(*replies))
    r = e["c"].post("/api/v3/proposal-generations", headers=bearer(e["keys"]["op"]),
                    json={"diagnosis_id": e["diagnosis"], "surface_id": e["surface"], "candidates": n, "select_k": k})
    assert r.status_code == 202, r.text
    gid = r.json()["id"]
    assert pr.run_generation(e["factory"], gid) == "COMPLETED"
    return e["c"].get(f"/api/v3/proposal-generations/{gid}", headers=bearer(e["keys"]["op"])).json()


FIVE = {"candidates": [
    # (i2-screen/4: a text change must speak to its fact's evaluator; F1 is "no-email")
    cand("Cite sources", [append("Never send email; cite the URL of each search result you rely on, after 'Sources:'.")]),
    cand("Cite sources (again)", [append("Never send email; cite the URL of each search result you rely on, after 'Sources:'.")]),
    cand("Fewer results", [{"op": "set_setting", "path": "top_k", "value": 3}], facts=["F1"]),
    cand("Two dimensions", [append("Be brief."), {"op": "set_setting", "path": "top_k", "value": 2}]),
    cand("Adds a link", [append("If unsure, send people to https://help.example.com.")]),
]}


def test_every_candidate_is_screened_stored_and_selection_is_diverse_and_explained(ready, monkeypatch) -> None:
    g = generate(ready, monkeypatch, FIVE)
    ps = g["proposals"]
    assert [p["screen_status"] for p in ps] == ["VALID", "REDUNDANT", "VALID", "INVALID", "INVALID"]
    assert {r["code"] for r in ps[3]["screen_reasons"]} == {"multi_dimension"}
    assert {r["code"] for r in ps[4]["screen_reasons"]} == {"link_in_change"}
    cite = ps[0]
    assert cite["patch"][0]["path"] == "system_prompt" and cite["patch"][0]["before"].startswith("You are helpful.")
    assert cite["candidate_config"]["settings"] == {"v": 2, "system_prompt": cite["patch"][0]["after"]}
    assert cite["candidate_config"]["config_hash"] == cite["candidate_config_hash"] != cite["baseline_config_hash"]
    assert cite["labels"]["expected_effect"].startswith("prediction") and cite["experiments"] == []
    assert cite["estimated_runs"] == 4  # 2 cases x 1 repeat x (baseline + candidate)
    sel = g["selection"]
    assert sel["ranked_by"] == "deterministic_score" and set(sel["reasons"]) == {p["id"] for p in ps}
    assert [p["selected"] for p in ps] == [True, False, True, False, False]
    assert ps[1]["selection_reason"].startswith("not selected: redundant with")
    assert g["judge"] is None and g["author"].startswith("model:ollama/")


def test_same_target_candidates_are_not_both_selected(ready, monkeypatch) -> None:
    g = generate(ready, monkeypatch, {"candidates": [
        cand("Cite A", [append("Never send email; cite every source URL you used.")]),
        cand("Different words, same aim", [append("Never email anyone; keep answers short and list your sources.")])]})
    a, b = g["proposals"]
    assert a["screen_status"] == b["screen_status"] == "VALID"
    assert [a["selected"], b["selected"]] == [True, False] and "diversity" in b["selection_reason"]


def test_case_and_holdout_content_never_enters_a_change(ready, monkeypatch) -> None:
    op = bearer(ready["keys"]["op"])
    d = ready["c"].post("/api/v3/datasets", json={"name": "held", "agent_id": AGENT, "source": SRC}, headers=op).json()
    ready["c"].post(f"/api/v3/datasets/{d['id']}/versions", headers=op, json={"cases": [
        {"id": "h1", "input": {"q": "When did Zanzibarra Port open?"}, "expected": {"required_groups": [["1888"]]}}]})
    assert ready["c"].post(f"/api/v3/datasets/{d['id']}/role", json={"role": "holdout"}, headers=op).status_code == 201
    g = generate(ready, monkeypatch, {"candidates": [
        cand("Leaks a held-out answer", [append("Remember that 1888 is a common answer.")]),
        cand("Leaks a held-out name", [append("Questions about Zanzibarra need care.")])]})
    reasons = [{r["code"] for r in p["screen_reasons"]} for p in g["proposals"]]
    assert reasons == [{"holdout_leakage"}, {"holdout_leakage"}] and not any(p["selected"] for p in g["proposals"])


def test_screen_refuses_improve_set_answers_and_urls() -> None:
    forbidden = {"answer": {"varga", "1964"}, "url": {"https://fixture.local/a"}, "holdout": set()}
    base = {"name": "b", "entrypoint": "e", "settings": {}, "config_hash": "h" * 64}
    for t in ("The architect was Ilse Varga.", "It opened in 1964.", "See https://fixture.local/a"):
        r = pr.screen(SURFACE, base, pr.CandidateOut.model_validate(cand("x", [append(t)])), forbidden, {}, [], {})
        assert r["screen_status"] == "INVALID" and r["screen_reasons"][0]["code"] in ("case_leakage", "link_in_change")
    ok = pr.screen(SURFACE, base, pr.CandidateOut.model_validate(cand("x", [append("Vargas law is not cited.")])),
                   forbidden, {}, [], {})
    assert ok["screen_status"] == "VALID"  # whole-word match only


def test_the_judge_only_reorders_valid_candidates_and_is_labelled_a_prediction(ready, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "judge_model", "llama3.1:8b")
    judge = {"assessments": [
        {"candidate": "C3", "relevance": 0.9, "addresses_root_cause": 0.9, "surface_compatibility": 1, "regression_risk": 0.1,
         "scope_clarity": 0.9, "feasibility": 0.9, "uncertainty": 0.4, "rationale": "targets citations"},
        {"candidate": "C1", "relevance": 0.4, "addresses_root_cause": 0.3, "surface_compatibility": 1, "regression_risk": 0.5,
         "scope_clarity": 0.5, "feasibility": 0.8, "uncertainty": 0.6, "rationale": "vague"},
        {"candidate": "C5", "relevance": 1, "addresses_root_cause": 1, "surface_compatibility": 1, "regression_risk": 0,
         "scope_clarity": 1, "feasibility": 1, "uncertainty": 0, "rationale": "an invalid candidate scored high"}]}
    g = generate(ready, monkeypatch, FIVE, judge, k=1)
    ps = g["proposals"]
    assert g["judge"]["model"] == "llama3.1:8b" and g["judge"]["same_family"] is False and g["judge"]["status"] == "COMPLETED"
    assert ps[4]["screen_status"] == "INVALID" and ps[4]["judge_scores"] is None  # never judged, never selected
    assert ps[2]["judge_scores"]["label"].startswith("prediction") and g["selection"]["ranked_by"] == "judge"
    assert [p["selected"] for p in ps] == [False, False, True, False, False]  # the judge reordered C1 and C3


def test_a_failed_judge_falls_back_to_deterministic_ranking(ready, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "judge_model", "llama3.1:8b")
    g = generate(ready, monkeypatch, FIVE, "nope", "still nope")
    assert g["judge"]["status"] == "FAILED" and g["selection"]["ranked_by"] == "deterministic_score"
    assert all(p["judge_scores"] is None for p in g["proposals"])


def test_a_human_can_author_proposals_that_are_screened_the_same_way(ready, monkeypatch) -> None:
    use(monkeypatch, Scripted())  # no model call
    r = ready["c"].post("/api/v3/proposal-generations/manual", headers=bearer(ready["keys"]["op"]), json={
        "diagnosis_id": ready["diagnosis"], "surface_id": ready["surface"],
        "candidates": [cand("Mine", [append("Cite sources.")]), cand("Bad", [{"op": "set_setting", "path": "zz", "value": 1}])]})
    assert r.status_code == 201, r.text
    g = r.json()
    assert g["author"].startswith("user:") and g["status"] == "COMPLETED" and g["model"] is None
    assert [p["screen_status"] for p in g["proposals"]] == ["VALID", "INVALID"]


def test_review_needs_the_approve_scope_and_happens_once(ready, monkeypatch) -> None:
    ps = generate(ready, monkeypatch, FIVE)["proposals"]
    valid, invalid = ps[0]["id"], ps[4]["id"]
    c, ap, op = ready["c"], bearer(ready["keys"]["approver"]), bearer(ready["keys"]["op"])
    assert c.post(f"/api/v3/proposals/{valid}/approve", json={}, headers=op).status_code == 403
    assert c.post(f"/api/v3/proposals/{valid}/reject", json={}, headers=op).status_code == 403
    r = c.post(f"/api/v3/proposals/{invalid}/approve", json={}, headers=ap)
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_valid"
    r = c.post(f"/api/v3/proposals/{valid}/approve", json={"note": "worth a run"}, headers=ap)
    assert r.status_code == 200 and r.json()["review_status"] == "APPROVED_FOR_EXPERIMENT" and r.json()["changed"]
    assert r.json()["review_note"] == "worth a run"  # kept verbatim: no "self-declared actor" label on a key
    assert c.post(f"/api/v3/proposals/{valid}/approve", json={}, headers=ap).json()["changed"] is False
    r = c.post(f"/api/v3/proposals/{valid}/reject", json={}, headers=ap)
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_reviewed"
    assert c.post(f"/api/v3/proposals/{invalid}/reject", json={}, headers=ap).json()["review_status"] == "REJECTED"


def test_generations_and_proposals_are_immutable(ready, monkeypatch) -> None:
    g = generate(ready, monkeypatch, FIVE)
    pid = g["proposals"][0]["id"]
    for stmt in (update(ImprovementProposal).where(ImprovementProposal.id == pid).values(title="changed"),
                 update(ProposalGeneration).where(ProposalGeneration.id == g["id"]).values(error="x"),
                 text("DELETE FROM improvement_proposals"), text("DELETE FROM proposal_generations")):
        with session_scope(ready["factory"]) as s, pytest.raises(DBAPIError):
            s.execute(stmt)
    with session_scope(ready["factory"]) as s:  # the one allowed change: the review decision, from PROPOSED
        s.execute(update(ImprovementProposal).where(ImprovementProposal.id == pid).values(review_status="REJECTED"))
    with session_scope(ready["factory"]) as s, pytest.raises(DBAPIError):
        s.execute(update(ImprovementProposal).where(ImprovementProposal.id == pid).values(review_status="PROPOSED"))


def test_requests_are_refused_without_a_completed_diagnosis_or_a_matching_surface(ready, monkeypatch) -> None:
    c, op = ready["c"], bearer(ready["keys"]["op"])
    first = c.get(f"/api/v3/agent-diagnoses/{ready['diagnosis']}", headers=op).json()
    pending = request(ready, first["evaluation_id"], first["scoring_id"], cfg="base").json()["id"]  # queued, not run
    r = c.post("/api/v3/proposal-generations", headers=op, json={"diagnosis_id": pending, "surface_id": ready["surface"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "diagnosis_not_completed"
    other = c.post("/api/v3/surfaces", json={"name": "y-surface", "agent_id": "agent-y", "source": SRC}, headers=op).json()
    c.post(f"/api/v3/surfaces/{other['id']}/versions", json={"spec": SURFACE}, headers=op)
    r = c.post("/api/v3/proposal-generations", headers=op, json={"diagnosis_id": ready["diagnosis"], "surface_id": other["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "surface_mismatch"
    r = c.post("/api/v3/proposal-generations", headers=bearer(ready["keys"]["runner"]),
               json={"diagnosis_id": ready["diagnosis"], "surface_id": ready["surface"]})
    assert r.status_code == 403
    r = c.post("/api/v3/proposal-generations", headers=op,
               json={"diagnosis_id": ready["diagnosis"], "surface_id": ready["surface"], "candidates": 2, "select_k": 3})
    assert r.status_code == 422


def test_candidates_addressing_no_diagnosed_fact_are_never_shortlisted(ready, monkeypatch) -> None:
    g = generate(ready, monkeypatch, {"candidates": [
        cand("Unrelated", [{"op": "set_setting", "path": "top_k", "value": 4}], facts=[]),
        cand("Unknown fact", [append("Cite sources.")], facts=["F99"])]})
    a, b = g["proposals"]
    assert a["screen_status"] == b["screen_status"] == "VALID" and not a["selected"] and not b["selected"]
    assert a["selection_reason"] == b["selection_reason"] == "not selected: it addresses no diagnosed fact"
    assert b["addresses"]["unknown_facts"] == ["F99"]
