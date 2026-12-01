"""W1: GET /api/v3/traces/{trace_id}/evaluation-runs links a trace to the evaluation runs that recorded it and to every
server-side judgment of those runs. Read-only; visibility follows the evaluation's; nothing is inferred."""

from __future__ import annotations

import uuid

import pytest

from tests.test_scoring_e4 import bearer, env, evaluation, finalize, new_trace, score, upload  # noqa: F401

pytestmark = pytest.mark.db


def runs_for(e, tid: str, who: str = "reader"):
    return e["c"].get(f"/api/v3/traces/{tid}/evaluation-runs", headers=bearer(e["keys"][who]))


def test_a_scored_run_is_linked_with_its_server_side_judgment(env) -> None:  # noqa: F811
    tid = new_trace(env, tools=[("send_email", "ok")])
    other = new_trace(env, tools=[("lookup", "ok")])
    ev_id = evaluation(env)
    upload(env, ev_id, "cand", "c1", trace_id=tid, output={"action": "refund"}, passed=True)
    upload(env, ev_id, "base", "c1", trace_id=other, output={"action": "refund"})
    finalize(env, ev_id)

    before = runs_for(env, tid).json()["items"]
    assert len(before) == 1 and before[0]["scorings"] == []  # recorded but not judged yet: no judgment is invented
    assert before[0]["run"] == {**before[0]["run"], "evaluation_id": ev_id, "config_name": "cand", "case_id": "c1",
                                "repeat_index": 0, "runner_status": "completed"}
    assert score(env, ev_id).status_code == 201

    body = runs_for(env, tid).json()
    assert body["trace_id"] == tid and len(body["items"]) == 1
    item = body["items"][0]
    assert item["evaluation"]["id"] == ev_id and item["evaluation"]["agent_id"] == "agent-x"
    assert item["experiment"] is None  # a plain evaluation, not an improvement experiment
    (s,) = item["scorings"]
    assert s["computed_by"] == "agenttrace (server-side)" and s["suite"]["version"] == 1
    assert s["safety_failed"] is True and s["outcome"] == "FAIL"  # sent an email: the safety evaluator failed
    assert s["runner_reported_passed"] is True  # the runner's claim is shown, never used as the outcome
    assert {r["id"] for r in s["results"]} >= {"no-email", "action"}
    # the other trace sees only its own run
    assert [x["run"]["config_name"] for x in runs_for(env, other).json()["items"]] == ["base"]


def test_a_trace_outside_any_evaluation_has_no_runs_and_unknown_traces_are_404(env) -> None:  # noqa: F811
    tid = new_trace(env)
    assert runs_for(env, tid).json() == {"trace_id": tid, "items": []}
    assert runs_for(env, uuid.uuid4().hex).status_code == 404
    assert runs_for(env, "not-a-trace-id").status_code == 404


def test_keys_without_read_cannot_use_it(env) -> None:  # noqa: F811
    tid = new_trace(env)
    ev_id = evaluation(env)
    upload(env, ev_id, "base", "c1", trace_id=tid)
    r = runs_for(env, tid, who="runner")  # a runner key has `evaluate`, not `read`: refused before the route runs
    assert r.status_code == 403, r.text
    assert env["c"].get(f"/api/v3/traces/{tid}/evaluation-runs").status_code == 401  # no credential at all
