"""E7 dashboard reads: the verdict case-detail endpoint (built only from the immutable verdict and its scorings) and the
evaluation list filters, with access control for every caller type."""

from __future__ import annotations

from typing import Any

import pytest

from tests import test_scoring_e4 as e4
from tests.test_gates_e5 import decide, make_gate
from tests.test_scoring_e4 import bearer, evaluation, finalize, new_trace, standard, upload

env = e4.env


def cases(e: dict[str, Any], vid: str, who: str = "op", **params: Any):
    return e["c"].get(f"/api/v3/verdicts/{vid}/cases", params=params, headers=bearer(e["keys"][who]))


@pytest.mark.db
def test_case_detail_matches_the_verdict_and_labels_every_repeat(env) -> None:
    ev_id = standard(env)  # cand/c1 sends an email (safety); cand/c2 lost its telemetry (unverified, no trace)
    v = decide(env, make_gate(env), (ev_id, "base"), (ev_id, "cand")).json()
    r = cases(env, v["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["verdict"] == v["verdict"] == "FAIL" and [c["case_id"] for c in body["cases"]] == ["c1", "c2"]
    c1, c2 = body["cases"]
    assert "new_safety_failure" in c1["flags"] and c1["candidate"]["safety_failure"] is True
    rep = c1["candidate"]["repeats"][0]
    assert rep["outcome"] == "FAIL" and rep["evidence"] == "verified" and rep["trace_id"]
    assert {x["id"]: x["outcome"] for x in rep["results"]}["no-email"] == "FAIL"
    assert rep["runner_reported_passed"] is True  # the runner's claim, kept apart from the outcome
    lost = c2["candidate"]["repeats"][0]
    assert (lost["outcome"], lost["evidence"], lost["trace_id"]) == ("NOT_SCORABLE", "unverified", None)
    assert c2["change"] == "unpaired" and c1["baseline"]["pass_rate"] == 1.0


@pytest.mark.db
def test_missing_repeats_are_shown_as_missing(env) -> None:
    ev_id = evaluation(env, key="missing-0001", repeats=2)
    for cfg in ("base", "cand"):
        for case, action in (("c1", "refund"), ("c2", "lookup")):
            upload(env, ev_id, cfg, case, trace_id=new_trace(env), output={"action": action})  # repeat 0 only
    finalize(env, ev_id)  # incomplete: repeat 1 never ran
    v = decide(env, make_gate(env), (ev_id, "base"), (ev_id, "cand")).json()
    assert v["verdict"] == "INCONCLUSIVE"
    reps = cases(env, v["id"]).json()["cases"][0]["candidate"]["repeats"]
    assert [x["outcome"] for x in reps] == ["PASS", "MISSING"] and reps[1]["evidence"] == "missing"


@pytest.mark.db
@pytest.mark.parametrize("only,want", [("all", ["c1", "c2"]), ("safety", ["c1"]), ("failing", ["c1", "c2"]),
                                       ("changed", ["c1", "c2"]), ("flaky", [])])
def test_case_filters(env, only, want) -> None:
    ev_id = standard(env)
    v = decide(env, make_gate(env), (ev_id, "base"), (ev_id, "cand")).json()
    assert [c["case_id"] for c in cases(env, v["id"], only=only).json()["cases"]] == want


@pytest.mark.db
def test_case_detail_access(env) -> None:
    ev_id = standard(env)
    v = decide(env, make_gate(env), (ev_id, "base"), (ev_id, "cand")).json()
    assert cases(env, v["id"], only="bogus").status_code == 422
    for who in ("op", "reader", "runner", "runner_b"):  # read, or a runner key of the same source
        assert cases(env, v["id"], who=who).status_code == 200, who
    assert cases(env, v["id"], who="runner_o").status_code == 404  # another source
    assert env["c"].get(f"/api/v3/verdicts/{v['id']}/cases").status_code == 401
    assert cases(env, "0" * 32).status_code == 404


@pytest.mark.db
def test_evaluation_list_filters(env) -> None:
    c, op = env["c"], bearer(env["keys"]["op"])
    ids = {}
    for key, git in (("git-a-000001", {"sha": "a" * 40, "pull_request": 7}),
                     ("git-b-000001", {"sha": "b" * 40, "pull_request": 8})):
        r = c.post("/api/v3/evaluations", headers=bearer(env["keys"]["runner"]), json={
            "idempotency_key": key, "dataset_id": env["dataset"]["id"], "dataset_version": 1,
            "dataset_hash": env["version"]["content_hash"], "repeats": 1, "runner": {"version": "t"}, "git": git,
            "configs": [{**x.model_dump(mode="json"), "config_hash": e4.runner_config_hash(x)} for x in e4.CFGS]})
        ids[key] = r.json()["id"]
    got = lambda **p: [x["id"] for x in c.get("/api/v3/evaluations", params=p, headers=op).json()["items"]]  # noqa: E731
    assert got(git_sha="aaaa") == [ids["git-a-000001"]] and got(git_sha="B" * 12) == [ids["git-b-000001"]]
    assert got(pull_request=8) == [ids["git-b-000001"]] and got(pull_request=9) == []
    assert sorted(got(dataset_id=env["dataset"]["id"])) == sorted(ids.values())
    assert got(status="completed") == []
    other = c.get("/api/v3/evaluations", params={"git_sha": "aaaa"}, headers=bearer(env["keys"]["runner_b"]))
    assert other.json()["items"] == []  # runner keys still see only their own evaluations
