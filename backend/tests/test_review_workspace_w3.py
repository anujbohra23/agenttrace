"""W3: the improvement review workspace's read APIs.

* GET /api/v3/proposals (plan G1): proposals across generations, filtered and paged server-side, readable records
  only, ids/statuses/titles only (no model rationale).
* GET /api/v3/agent-diagnoses: across evaluations, agent/source filters, offset and total.
* review_authorization on proposal responses: derived at read time from the recorded principals; self-reviews are
  labelled, and two different principals are only "independent" when both are recorded people."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app import keys as key_admin
from app.db.session import session_scope
from app.improve import proposals as pr
from app.v3.auth import create_key as legacy_key
from tests.test_diagnosis_i1 import Scripted
from tests.test_proposals_i2 import FIVE, cand, env, ready, use  # noqa: F401
from tests.test_scoring_e4 import AGENT, SRC, bearer

pytestmark = pytest.mark.db


def gen(e: dict[str, Any], monkeypatch, who: str, replies: Any = FIVE) -> dict[str, Any]:
    use(monkeypatch, Scripted(replies))
    r = e["c"].post("/api/v3/proposal-generations", headers=bearer(e["keys"][who]),
                    json={"diagnosis_id": e["diagnosis"], "surface_id": e["surface"], "candidates": 5, "select_k": 3})
    assert r.status_code == 202, r.text
    assert pr.run_generation(e["factory"], r.json()["id"]) == "COMPLETED"
    return e["c"].get(f"/api/v3/proposal-generations/{r.json()['id']}", headers=bearer(e["keys"][who])).json()


def proposals(e: dict[str, Any], who: str = "op", **params: Any):
    return e["c"].get("/api/v3/proposals", params=params, headers=bearer(e["keys"][who]))


def test_the_queue_lists_proposals_across_generations_with_filters_and_a_total(ready, monkeypatch) -> None:  # noqa: F811
    g1 = gen(ready, monkeypatch, "op")
    use(monkeypatch, Scripted())
    manual = ready["c"].post("/api/v3/proposal-generations/manual", headers=bearer(ready["keys"]["op"]), json={
        "diagnosis_id": ready["diagnosis"], "surface_id": ready["surface"], "candidates": [cand("Mine", [
            {"op": "append_instruction", "path": "system_prompt", "value": "Never send email; cite sources."}])]}).json()
    body = proposals(ready).json()
    assert body["total"] == len(g1["proposals"]) + 1 and len(body["items"]) == body["total"]
    first = body["items"][0]
    assert first["generation"]["id"] == manual["id"]  # newest first
    assert first["author_kind"] == "human" and first["experiment_count"] == 0
    assert {"rationale", "expected_effect", "risks", "ops", "patch"}.isdisjoint(first)  # no model text in the list
    assert "because" not in json.dumps(body)  # the scripted rationale
    assert proposals(ready, author_kind="human").json()["total"] == 1
    assert proposals(ready, author_kind="model").json()["total"] == len(g1["proposals"])
    statuses = [p["screen_status"] for p in g1["proposals"]]
    assert proposals(ready, screen_status="VALID").json()["total"] == statuses.count("VALID") + 1
    assert proposals(ready, agent_id=AGENT, source=SRC).json()["total"] == body["total"]
    assert proposals(ready, agent_id="nope").json() == {"items": [], "total": 0, "limit": 25, "offset": 0}
    page = proposals(ready, limit=2, offset=2).json()
    assert [p["id"] for p in page["items"]] == [p["id"] for p in body["items"][2:4]] and page["total"] == body["total"]
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"review_status": "bogus"}, {"author_kind": "x"}):
        assert proposals(ready, **bad).status_code == 422, bad


def test_review_status_and_experiment_counts_are_reported(ready, monkeypatch) -> None:  # noqa: F811
    ps = gen(ready, monkeypatch, "op")["proposals"]
    valid = next(p["id"] for p in ps if p["screen_status"] == "VALID")
    ap = bearer(ready["keys"]["approver"])
    assert ready["c"].post(f"/api/v3/proposals/{valid}/approve", json={}, headers=ap).status_code == 200
    got = proposals(ready, review_status="APPROVED_FOR_EXPERIMENT").json()
    assert [p["id"] for p in got["items"]] == [valid] and got["items"][0]["reviewed_by"] == "key:approver"


def test_runner_and_unauthenticated_callers_cannot_list(ready) -> None:  # noqa: F811
    assert proposals(ready, who="runner").status_code == 403
    assert ready["c"].get("/api/v3/proposals").status_code == 401
    assert ready["c"].get("/api/v3/agent-diagnoses", headers=bearer(ready["keys"]["runner"])).status_code == 403


def test_diagnoses_list_across_evaluations_with_filters_paging_and_generation_counts(ready, monkeypatch) -> None:  # noqa: F811
    gen(ready, monkeypatch, "op")
    h = bearer(ready["keys"]["op"])
    body = ready["c"].get("/api/v3/agent-diagnoses", headers=h).json()
    assert body["total"] == 1 and body["offset"] == 0 and body["items"][0]["id"] == ready["diagnosis"]
    assert body["items"][0]["generation_count"] == 1
    assert body["items"][0]["labels"]["hypotheses"].startswith("model hypotheses")
    assert "facts" not in body["items"][0]  # list view: counts only
    assert ready["c"].get("/api/v3/agent-diagnoses", params={"agent_id": AGENT, "source": SRC}, headers=h).json()["total"] == 1
    assert ready["c"].get("/api/v3/agent-diagnoses", params={"source": "other"}, headers=h).json()["total"] == 0
    assert ready["c"].get("/api/v3/agent-diagnoses", params={"offset": 1}, headers=h).json()["items"] == []
    ev = body["items"][0]["evaluation_id"]
    assert ready["c"].get("/api/v3/agent-diagnoses", params={"evaluation_id": ev}, headers=h).json()["total"] == 1


def test_review_authorization_is_derived_conservatively(ready, monkeypatch) -> None:  # noqa: F811
    with session_scope(ready["factory"]) as s:
        ready["keys"]["both"] = legacy_key(s, "both", ["read", "operate", "approve"])
        ready["keys"]["alice"] = key_admin.create_key(s, name="alice-ops", key_type="service", sources=[],
                                                      scopes=["read", "operate"], created_by="user:alice").secret
        ready["keys"]["bob"] = key_admin.create_key(s, name="bob-approves", key_type="service", sources=[],
                                                    scopes=["read", "approve"], created_by="user:bob").secret
    c = ready["c"]

    def distinct(tag: str) -> dict[str, Any]:  # a fresh candidate per generation (repeats are REDUNDANT by design)
        return {"candidates": [cand(f"Cite sources {tag}", [{"op": "append_instruction", "path": "system_prompt",
                                                              "value": f"Never send email ({tag}); cite each source URL."}])]}

    def first_valid(g: dict[str, Any]) -> str:
        return next(p["id"] for p in g["proposals"] if p["screen_status"] == "VALID")

    def auth_of(pid: str) -> dict[str, Any]:
        return c.get(f"/api/v3/proposals/{pid}", headers=bearer(ready["keys"]["op"])).json()["review_authorization"]

    own = first_valid(gen(ready, monkeypatch, "both", distinct("one")))
    assert auth_of(own)["status"] == "not_reviewed"
    assert c.post(f"/api/v3/proposals/{own}/approve", json={}, headers=bearer(ready["keys"]["both"])).status_code == 200
    a = auth_of(own)
    assert a["status"] == "self_review" and "development exception" in a["basis"]

    shell = first_valid(gen(ready, monkeypatch, "op", distinct("two")))  # keys made from a shell: no recorded person
    assert c.post(f"/api/v3/proposals/{shell}/approve", json={}, headers=bearer(ready["keys"]["approver"])).status_code == 200
    assert auth_of(shell)["status"] == "unverified"  # different keys, but possibly the same human

    people = first_valid(gen(ready, monkeypatch, "alice", distinct("three")))
    assert c.post(f"/api/v3/proposals/{people}/approve", json={}, headers=bearer(ready["keys"]["bob"])).status_code == 200
    assert auth_of(people) == {**auth_of(people), "status": "independent", "requested_by": "key:alice-ops",
                               "reviewed_by": "key:bob-approves"}

    g = c.get(f"/api/v3/proposal-generations/{c.get(f'/api/v3/proposals/{own}', headers=bearer(ready['keys']['op'])).json()['generation_id']}",
              headers=bearer(ready["keys"]["op"])).json()
    assert {p["review_authorization"]["status"] for p in g["proposals"]} <= {"self_review", "not_reviewed"}
