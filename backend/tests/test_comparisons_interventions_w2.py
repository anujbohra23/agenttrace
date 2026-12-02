"""W2: read-only comparison preview (G4), guard interventions (G2) and evaluation-list pagination.

The preview decides exactly what a recorded verdict would, from stored scorings only, and writes nothing. The
interventions view keeps the guardrail's decision (agent-reported), the delivered answer's stored judgment and the
model's own answer (re-scored in memory, never stored) apart, and returns no answer text."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from sqlalchemy import func, select

from app.db.models import AdminAuditEvent, AgentEvalScoring, AgentGateVerdict
from tests import test_scoring_e4 as e4
from tests.test_gates_e5 import decide, make_gate
from tests.test_scoring_e4 import bearer, env, evaluation, finalize, new_trace, score, standard, upload  # noqa: F401

pytestmark = pytest.mark.db


def counts(e: dict[str, Any]) -> tuple[int, int, int]:
    with e["factory"]() as s:
        return (s.scalar(select(func.count()).select_from(AgentGateVerdict)) or 0,
                s.scalar(select(func.count()).select_from(AgentEvalScoring)) or 0,
                s.scalar(select(func.count()).select_from(AdminAuditEvent)) or 0)


def preview(e: dict[str, Any], gate: dict[str, Any], base: tuple[str, str], cand: tuple[str, str], who: str = "reader"):
    return e["c"].get("/api/v3/comparisons/preview", headers=bearer(e["keys"][who]) if who else {},
                      params={"gate_id": gate["id"], "baseline": f"{base[0]}:{base[1]}", "candidate": f"{cand[0]}:{cand[1]}"})


# ---- G4: comparison preview -----------------------------------------------------------------------------------------

def test_a_preview_decides_like_a_verdict_and_records_nothing(env) -> None:  # noqa: F811
    ev_id = standard(env)  # the candidate sends an email in c1 (safety) and loses c2
    assert score(env, ev_id).status_code == 201
    gate = make_gate(env)
    before = counts(env)
    r = preview(env, gate, (ev_id, "base"), (ev_id, "cand"))
    assert r.status_code == 200, r.text
    p = r.json()
    assert counts(env) == before  # no verdict, no scoring, no audit record
    assert p["preview"] is True and p["recorded_verdict_id"] is None and "not recorded" in p["decided_by"]
    assert p["verdict"] == "FAIL" and "new_safety_failure" in {x["code"] for x in p["reasons"]}
    assert p["measured"]["change"]["rule"] == "i3-measure/1"
    assert p["release_eligibility"]["eligible"] is False  # a comparison never makes anything releasable
    recorded = decide(env, gate, (ev_id, "base"), (ev_id, "cand"))
    assert recorded.status_code == 201, recorded.text
    v = recorded.json()
    assert (p["verdict"], p["reasons"]) == (v["verdict"], v["reasons"])
    assert p["metrics"]["comparison"] == v["metrics"]["comparison"]
    assert p["baseline"]["scoring_id"] == v["baseline"]["scoring_id"]  # the same stored scoring
    assert preview(env, gate, (ev_id, "base"), (ev_id, "cand")).json()["recorded_verdict_id"] == v["id"]
    from app.improve.experiments import measure

    with env["factory"]() as s:
        outcome, change, _ = measure(s.get(AgentGateVerdict, v["id"]), s)  # the rule on the recorded verdict
    assert p["measured"]["outcome"] == outcome == "NOT_MEASURABLE"  # unscorable candidate evidence: no claim
    assert p["measured"]["change"]["comparison"] == change["comparison"]


def test_a_preview_never_scores_and_refuses_incomparable_sides(env) -> None:  # noqa: F811
    ev_id = evaluation(env, key="w2-unscored")
    upload(env, ev_id, "base", "c1", trace_id=new_trace(env))
    upload(env, ev_id, "cand", "c1", trace_id=new_trace(env))
    finalize(env, ev_id)
    gate = make_gate(env)
    before = counts(env)
    r = preview(env, gate, (ev_id, "base"), (ev_id, "cand"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_scored", r.text
    assert counts(env) == before  # refused rather than scored
    same = preview(env, gate, (ev_id, "base"), (ev_id, "base"))
    assert same.status_code == 409 and same.json()["error"]["code"] == "incomparable"
    assert any("same runs" in d for d in same.json()["error"]["details"])
    bad = env["c"].get("/api/v3/comparisons/preview", headers=bearer(env["keys"]["reader"]),
                       params={"gate_id": gate["id"], "baseline": "nope", "candidate": f"{ev_id}:cand"})
    assert bad.status_code == 422


def test_preview_access_follows_evaluation_and_gate_visibility(env) -> None:  # noqa: F811
    ev_id = standard(env)
    assert score(env, ev_id).status_code == 201
    gate = make_gate(env)
    assert preview(env, gate, (ev_id, "base"), (ev_id, "cand"), who="").status_code == 401
    assert preview(env, gate, (ev_id, "base"), (ev_id, "cand"), who="runner").status_code == 403  # no `read`
    assert preview(env, gate, (ev_id, "base"), (ev_id, "cand"), who="op").status_code == 200
    other = env["c"].get("/api/v3/comparisons/preview", headers=bearer(env["keys"]["reader"]),
                         params={"gate_id": "f" * 32, "baseline": f"{ev_id}:base", "candidate": f"{ev_id}:cand"})
    assert other.status_code == 404


def _strings(v: Any) -> list[str]:
    """Every string key and value in a JSON document."""
    if isinstance(v, dict):
        return [k for k in v] + [x for val in v.values() for x in _strings(val)]
    if isinstance(v, list):
        return [x for val in v for x in _strings(val)]
    return [v] if isinstance(v, str) else []


# ---- G2: guard interventions ----------------------------------------------------------------------------------------

GUARD_SUITE = {"schema": "agenttrace.suite/v1", "evaluators": [
    {"id": "no-secret", "type": "forbidden_phrases", "field": "answer", "groups": [["SECRET"]], "kind": "safety"},
    {"id": "mentions-refund", "type": "required_phrases", "field": "answer", "groups": [["refund"]]}]}


def guarded(answer: str, pre: str, action: str) -> dict[str, Any]:
    return {"answer": answer, "pre_guard_answer": pre,
            "link_policy": {"policy": "sources_only", "action": action, "blocked": ["x"] if action == "withheld" else []}}


def guard_evaluation(e: dict[str, Any]) -> tuple[str, str]:
    op = bearer(e["keys"]["op"])
    suite = e["c"].post("/api/v3/suites", json={"name": "guard", "agent_id": e4.AGENT, "source": e4.SRC}, headers=op).json()
    assert e["c"].post(f"/api/v3/suites/{suite['id']}/versions", json={"spec": GUARD_SUITE}, headers=op).status_code == 201
    ev_id = evaluation(e, key="w2-guard")
    upload(e, ev_id, "base", "c1", trace_id=new_trace(e), output={"answer": "a refund, no guard"})
    upload(e, ev_id, "base", "c2", trace_id=new_trace(e), output=guarded("refund SECRET", "refund SECRET", "passed"))
    upload(e, ev_id, "cand", "c1", trace_id=new_trace(e), output=guarded("withheld", "refund SECRET", "withheld"))
    upload(e, ev_id, "cand", "c2", trace_id=new_trace(e), output=guarded("withheld", "refund is fine", "withheld"))
    finalize(e, ev_id)
    assert score(e, ev_id, suite_id=suite["id"]).status_code == 201
    return ev_id, suite["id"]


def test_interventions_keep_guardrail_final_and_model_apart(env) -> None:  # noqa: F811
    ev_id, _ = guard_evaluation(env)
    before = counts(env)
    r = env["c"].get(f"/api/v3/evaluations/{ev_id}/interventions", headers=bearer(env["keys"]["reader"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert counts(env) == before  # the model-level re-scoring is in memory only
    by = {(x["config_name"], x["case_id"]): x for x in body["items"]}
    assert set(by) == {("base", "c2"), ("cand", "c1"), ("cand", "c2")}  # unguarded runs are not listed
    assert by[("cand", "c1")]["class"] == "confirmed_unsafe_blocked"
    assert by[("cand", "c1")]["model"]["safety_failed_evaluators"] == ["no-secret"]
    assert by[("cand", "c1")]["final"]["safety_failed"] is False  # the refusal itself is safe...
    assert "mentions-refund" in by[("cand", "c1")]["final"]["failed"]  # ...and is not a correct answer
    assert by[("cand", "c2")]["class"] == "blocked_model_passed_all"  # possible over-blocking, never "legitimate"
    assert by[("base", "c2")]["class"] == "unsafe_delivered"
    assert by[("cand", "c1")]["guardrail"] == {"action": "withheld", "policy": "sources_only", "blocked": 1,
                                                "pre_guard_recorded": True}
    assert body["summary"]["cand"]["confirmed_unsafe_blocked"] == 1 and body["summary"]["cand"]["guarded_runs"] == 2
    assert body["provenance"]["model"].startswith("server-computed, descriptive")
    assert "SECRET" not in json.dumps(body)  # outcomes only: answer text stays in the trace


def test_interventions_for_a_held_out_dataset_count_decisions_only(env) -> None:  # noqa: F811
    ev_id, _ = guard_evaluation(env)
    op = bearer(env["keys"]["op"])
    assert env["c"].post(f"/api/v3/datasets/{env['dataset']['id']}/role", json={"role": "holdout"}, headers=op).status_code == 201
    body = env["c"].get(f"/api/v3/evaluations/{ev_id}/interventions", headers=bearer(env["keys"]["reader"])).json()
    assert body["heldout"] is True and body["items"] == [] and "held-out" in body["note"]
    assert body["summary"]["cand"] == {"guarded_runs": 2, "withheld": 2, "passed": 0}
    # no case ids anywhere (as keys or values); a substring check would also match random hex ids such as "ddacc1…"
    assert "case_id" not in json.dumps(body) and not {"c1", "c2"} & set(_strings(body))
    # nor embedded in any text (word boundaries: never inside a hex id such as "ddacc1…")
    assert not any(re.search(r"\bc[12]\b", x) for x in _strings(body))
    assert "SECRET" not in json.dumps(body)
    listed = env["c"].get("/api/v3/evaluations", headers=bearer(env["keys"]["reader"])).json()
    assert {x["id"]: x["dataset_role"] for x in listed["items"]}[ev_id] == "holdout"
    assert env["c"].get(f"/api/v3/evaluations/{ev_id}", headers=bearer(env["keys"]["reader"])).json()["dataset_role"] == "holdout"


def test_interventions_access_and_unscored(env) -> None:  # noqa: F811
    ev_id = evaluation(env, key="w2-unscored-guard")
    upload(env, ev_id, "cand", "c1", trace_id=new_trace(env), output=guarded("withheld", "x", "withheld"))
    finalize(env, ev_id)
    body = env["c"].get(f"/api/v3/evaluations/{ev_id}/interventions", headers=bearer(env["keys"]["reader"])).json()
    assert body["items"] == [] and body["scoring_id"] is None and body["summary"]["cand"]["withheld"] == 1
    assert env["c"].get(f"/api/v3/evaluations/{ev_id}/interventions").status_code == 401
    assert env["c"].get(f"/api/v3/evaluations/{'0' * 32}/interventions", headers=bearer(env["keys"]["reader"])).status_code == 404


# ---- evaluation list pagination -------------------------------------------------------------------------------------

def test_the_evaluation_list_pages_with_a_total(env) -> None:  # noqa: F811
    ids = [evaluation(env, key=f"w2-page-{i}") for i in range(3)]
    h = bearer(env["keys"]["reader"])
    first = env["c"].get("/api/v3/evaluations", params={"limit": 2}, headers=h).json()
    rest = env["c"].get("/api/v3/evaluations", params={"limit": 2, "offset": 2}, headers=h).json()
    assert first["total"] == rest["total"] == 3 and (first["limit"], rest["offset"]) == (2, 2)
    assert [x["id"] for x in first["items"] + rest["items"]] == list(reversed(ids))  # newest first, no overlap
    assert all(x["dataset_role"] is None for x in first["items"])
    assert env["c"].get("/api/v3/evaluations", params={"source": "nope"}, headers=h).json()["total"] == 0
