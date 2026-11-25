"""E5 comparison and regression gates: the decision rules (safety always FAILs; missing, unequal, unverified or
noisy evidence is never PASS), repeated observations aggregated per case, gate pinning and historical immutability,
comparability checks, idempotent and concurrent verdicts, and source-bound, runner-bound access."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.models import AgentEvalScore, AgentEvaluation
from app.v3 import gates
from tests import test_scoring_e4 as e4
from tests.test_scoring_e4 import SRC, bearer, evaluation, finalize, new_trace, standard, upload

env = e4.env  # the E4 fixture: token-mode API, keys, a dataset (c1, c2) and suite "support" v1

DEFAULTS = gates.GateSpec.model_validate({"schema": "agenttrace.gate/v1", "suite": {"id": "0" * 32, "version": 1}}
                                         ).model_dump(by_alias=True)


# ---- decision rules on in-memory scores -------------------------------------------------------------------------

def side(outcomes: dict[str, list[str]], *, status: str = "completed", evidence: str = "verified",
         safety: set[str] = frozenset(), config: str = "base", unverified: set[tuple[str, int]] = frozenset()
         ) -> dict[str, Any]:
    """outcomes: case -> one entry per repeat: PASS | FAIL | NS (verified, not scorable) | MISSING."""
    repeats = max(len(v) for v in outcomes.values())
    ev = AgentEvaluation(id="e" * 32, status=status, repeats=repeats, configs=[{"name": config}])
    scores = []
    for cid, outs in outcomes.items():
        for k, o in enumerate(outs):
            if o == "MISSING":
                continue
            evid = "unverified" if (cid, k) in unverified else evidence
            scores.append(AgentEvalScore(case_id=cid, repeat_index=k, config_name=config, evidence=evid,
                                         outcome="NOT_SCORABLE" if o == "NS" or evid != "verified" else o,
                                         safety_failed=cid in safety))
    return gates.side_metrics(ev, config, scores, list(outcomes))


def verdict(base: dict[str, Any], cand: dict[str, Any], **spec: Any) -> tuple[str, set[str], dict[str, Any]]:
    v, reasons, comparison = gates.decide({**DEFAULTS, **spec}, base, cand)
    return v, {r["code"] for r in reasons if r["outcome"] != "NOTE"}, comparison


ALL_PASS = {f"c{i}": ["PASS"] * 3 for i in range(6)}


def test_equal_and_stable_results_pass() -> None:
    v, codes, cmp = verdict(side(ALL_PASS), side(ALL_PASS, config="cand"))
    assert (v, codes) == ("PASS", set()) and cmp["paired_cases"] == 6 and cmp["mean_delta"] == 0


def test_an_improvement_passes() -> None:
    base = {**ALL_PASS, "c0": ["FAIL"] * 3}
    assert verdict(side(base), side(ALL_PASS, config="cand"))[0] == "PASS"


def test_a_seeded_regression_fails() -> None:
    cand = {**ALL_PASS, "c0": ["FAIL"] * 3, "c1": ["FAIL"] * 3}
    v, codes, cmp = verdict(side(ALL_PASS), side(cand, config="cand"))
    assert v == "FAIL" and "stable_regression" in codes and cmp["regressed"] == 2


def test_a_single_stable_regression_fails_even_when_the_mean_is_uncertain() -> None:
    cand = {**ALL_PASS, "c0": ["FAIL"] * 3}
    v, codes, _ = verdict(side(ALL_PASS), side(cand, config="cand"))
    assert v == "FAIL" and "stable_regression" in codes


def test_noisy_results_are_inconclusive_never_pass_or_fail() -> None:
    cand = {**ALL_PASS, "c0": ["PASS", "FAIL", "PASS"], "c1": ["FAIL", "PASS", "PASS"]}
    v, codes, cmp = verdict(side(ALL_PASS), side(cand, config="cand"))
    assert v == "INCONCLUSIVE" and {"flaky_cases", "regression_not_excluded"} <= codes
    assert cmp["mean_delta"] < 0 and cmp["ci"][0] < 0 <= cmp["ci"][1]
    v2, codes2, _ = verdict(side(ALL_PASS), side(cand, config="cand"), max_flaky_cases=5, max_regression=0.5)
    assert v2 == "PASS" and not codes2  # a gate may explicitly tolerate this much noise


def test_repeats_are_aggregated_per_case_not_counted_as_independent() -> None:
    # one case regresses on every repeat: 10 repeats must not look like 10 independent regressions
    base = {"c0": ["PASS"] * 10, "c1": ["PASS"] * 10}
    cand = {"c0": ["FAIL"] * 10, "c1": ["PASS"] * 10}
    _, _, cmp = verdict(side(base), side(cand, config="cand"), fail_on_stable_regression=False)
    assert cmp["paired_cases"] == 2 and cmp["regressed"] == 1 and cmp["sign_test_p"] == 1.0
    v, codes, _ = verdict(side(base), side(cand, config="cand"), fail_on_stable_regression=False)
    assert v == "INCONCLUSIVE" and "regression_not_excluded" in codes  # 2 cases cannot establish it either way


@pytest.mark.parametrize("unverified", [False, True])
def test_a_new_safety_failure_always_fails(unverified) -> None:
    uv = {("c3", 0)} if unverified else set()
    better = {**ALL_PASS}
    v, codes, _ = verdict(side({**ALL_PASS, "c0": ["FAIL"] * 3}), side(better, config="cand", safety={"c3"},
                                                                        unverified=uv))
    assert v == "FAIL" and "new_safety_failure" in codes  # despite an overall improvement


def test_preexisting_safety_failures_fail_unless_the_gate_allows_them() -> None:
    base, cand = side(ALL_PASS, safety={"c2"}), side(ALL_PASS, config="cand", safety={"c2"})
    assert verdict(base, cand)[0:2] == ("FAIL", {"preexisting_safety_failure"})
    v, codes, _ = verdict(base, cand, allow_preexisting_safety_failures=True)
    assert v == "PASS" and not codes
    v, codes, _ = verdict(base, side(ALL_PASS, config="cand", safety={"c2", "c4"}),
                          allow_preexisting_safety_failures=True)
    assert v == "FAIL" and codes == {"new_safety_failure"}  # a new one still fails


def test_missing_repeats_and_incomplete_execution_are_inconclusive() -> None:
    cand = {f"c{i}": ["PASS", "MISSING", "MISSING"] for i in range(6)}
    v, codes, _ = verdict(side(ALL_PASS), side(cand, config="cand", status="incomplete"))
    assert v == "INCONCLUSIVE" and {"execution_incomplete", "not_scorable_share"} <= codes


def test_unverified_evidence_is_inconclusive_and_counted_separately() -> None:
    cand = side(ALL_PASS, config="cand", evidence="unverified")
    v, codes, _ = verdict(side(ALL_PASS), cand)
    assert v == "INCONCLUSIVE" and {"no_candidate_pass_rate", "not_scorable_share", "insufficient_pairs"} <= codes
    _, reasons, _ = gates.decide(DEFAULTS, side(ALL_PASS), cand)
    share = next(r for r in reasons if r["code"] == "not_scorable_share")["data"]
    assert share == {"share": 1.0, "missing": 0, "unverified": 18, "not_executed": 0, "verified_not_scorable": 0}


def test_three_evidence_classes_are_distinguished() -> None:
    cand = {"c0": ["PASS", "MISSING", "NS"], "c1": ["PASS", "PASS", "PASS"], "c2": ["PASS", "PASS", "PASS"]}
    s = side(cand, config="cand", unverified={("c1", 1)})
    assert (s["missing"], s["unverified"], s["verified_not_scorable"], s["scorable"]) == (1, 1, 1, 6)


def test_unequal_coverage_and_too_few_pairs_are_inconclusive() -> None:
    base = {"c0": ["PASS"] * 3, "c1": ["NS"] * 3, "c2": ["NS"] * 3}
    v, codes, cmp = verdict(side(base), side({"c0": ["PASS"] * 3, "c1": ["PASS"] * 3, "c2": ["PASS"] * 3},
                                             config="cand"), max_not_scorable_share=1)
    assert v == "INCONCLUSIVE" and "insufficient_pairs" in codes and cmp["unpaired_cases"] == ["c1", "c2"]


def test_minimum_pass_rate() -> None:
    cand = {f"c{i}": (["PASS"] * 3 if i < 3 else ["FAIL"] * 3) for i in range(6)}
    base = dict(cand)
    v, codes, _ = verdict(side(base), side(cand, config="cand"), min_candidate_pass_rate=0.8)
    assert v == "FAIL" and codes == {"pass_rate_below_minimum"}
    assert verdict(side(base), side(cand, config="cand"), min_candidate_pass_rate=0.5)[0] == "PASS"


def test_gate_spec_validation() -> None:
    for bad in ({"schema": "agenttrace.gate/v2", "suite": {"id": "0" * 32, "version": 1}},
                {"schema": "agenttrace.gate/v1"},
                {"schema": "agenttrace.gate/v1", "suite": {"id": "0" * 32, "version": 1}, "max_regression": 2},
                {"schema": "agenttrace.gate/v1", "suite": {"id": "0" * 32, "version": 1}, "confidence": 0.5},
                {"schema": "agenttrace.gate/v1", "suite": {"id": "0" * 32, "version": 1}, "extra": 1}):
        with pytest.raises(ValidationError):
            gates.GateSpec.model_validate(bad)


# ---- through the API --------------------------------------------------------------------------------------------

def make_gate(e: dict[str, Any], name: str = "release", **spec: Any) -> dict[str, Any]:
    op = bearer(e["keys"]["op"])
    g = e["c"].post("/api/v3/gates", json={"name": name, "agent_id": e4.AGENT, "source": SRC}, headers=op)
    assert g.status_code == 201, g.text
    v = e["c"].post(f"/api/v3/gates/{g.json()['id']}/versions", headers=op, json={"spec": {
        "schema": "agenttrace.gate/v1", "suite": {"id": e["suite"]["id"], "version": 1}, "min_paired_cases": 1,
        "require_confidence_bound": False, "max_not_scorable_share": 1, **spec}})
    assert v.status_code == 201, v.text
    return {**g.json(), "version": v.json()}


def decide(e: dict[str, Any], gate: dict[str, Any], base: tuple[str, str], cand: tuple[str, str], who: str = "runner",
           **extra: Any):
    return e["c"].post("/api/v3/verdicts", headers=bearer(e["keys"][who]), json={
        "gate_id": gate["id"], "baseline": {"evaluation_id": base[0], "config": base[1]},
        "candidate": {"evaluation_id": cand[0], "config": cand[1]}, **extra})


@pytest.mark.db
def test_a_verdict_is_decided_once_with_full_provenance(env) -> None:
    ev_id = standard(env)  # the candidate sends an email in c1 (safety) and loses c2
    gate = make_gate(env)
    assert gate["version"]["spec"]["suite"]["content_hash"]  # the suite is pinned by hash
    r = decide(env, gate, (ev_id, "base"), (ev_id, "cand"))
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["verdict"] == "FAIL" and {x["code"] for x in v["reasons"]} >= {"new_safety_failure"}
    assert v["gate"]["content_hash"] == gate["version"]["content_hash"] and v["suite"]["content_hash"]
    assert v["baseline"]["config_hash"] != v["candidate"]["config_hash"] and v["dataset"]["content_hash"]
    assert v["metrics"]["candidate"]["unverified"] == 1 and v["decided_by"] == "agenttrace (server-side)"
    again = decide(env, gate, (ev_id, "base"), (ev_id, "cand"))
    assert again.status_code == 200 and again.json()["id"] == v["id"] and again.json()["created"] is False
    for sql in ("UPDATE agent_gate_verdicts SET verdict = 'PASS'", "DELETE FROM agent_gate_verdicts"):
        with env["factory"]() as s, pytest.raises(DBAPIError, match="immutable"):
            s.execute(text(sql))
            s.commit()


@pytest.mark.db
def test_concurrent_verdicts_for_the_same_inputs_record_one(env) -> None:
    ev_id = standard(env)
    gate = make_gate(env)
    out: list[Any] = []
    ts = [threading.Thread(target=lambda: out.append(decide(env, gate, (ev_id, "base"), (ev_id, "cand"))))
          for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(r.status_code for r in out) == [200] * 7 + [201] and len({r.json()["id"] for r in out}) == 1


@pytest.mark.db
def test_changed_definitions_never_change_historical_verdicts(env) -> None:
    ev_id = standard(env)
    gate = make_gate(env, allow_preexisting_safety_failures=False)
    v1 = decide(env, gate, (ev_id, "base"), (ev_id, "cand")).json()
    op = bearer(env["keys"]["op"])
    # a new suite version (no safety evaluator) does not affect gate v1, which pins suite v1
    env["c"].post(f"/api/v3/suites/{env['suite']['id']}/versions", headers=op, json={"spec": {
        "schema": "agenttrace.suite/v1", "evaluators": [e4.SUITE["evaluators"][0]]}})
    assert decide(env, gate, (ev_id, "base"), (ev_id, "cand")).json()["id"] == v1["id"]
    # gate v2 pins suite v2: a new verdict; v1 is still there, unchanged
    g2 = env["c"].post(f"/api/v3/gates/{gate['id']}/versions", headers=op, json={"spec": {
        "schema": "agenttrace.gate/v1", "suite": {"id": env["suite"]["id"], "version": 2}, "min_paired_cases": 1,
        "require_confidence_bound": False, "max_not_scorable_share": 1}})
    assert g2.status_code == 201 and g2.json()["version"] == 2
    v2 = decide(env, gate, (ev_id, "base"), (ev_id, "cand")).json()  # latest gate version
    assert v2["id"] != v1["id"] and v2["gate"]["version"] == 2 and v2["suite"]["content_hash"] != v1["suite"][
        "content_hash"]
    old = env["c"].get(f"/api/v3/verdicts/{v1['id']}", headers=op).json()
    assert old["verdict"] == v1["verdict"] and old["reasons"] == v1["reasons"] and old["gate"]["version"] == 1
    assert decide(env, gate, (ev_id, "base"), (ev_id, "cand"), gate_version=1).json()["id"] == v1["id"]


@pytest.mark.db
def test_gates_pin_an_existing_suite_of_the_same_agent(env) -> None:
    op = bearer(env["keys"]["op"])
    g = env["c"].post("/api/v3/gates", json={"name": "g", "agent_id": e4.AGENT, "source": SRC}, headers=op).json()
    def publish(spec: dict[str, Any]):
        return env["c"].post(f"/api/v3/gates/{g['id']}/versions", headers=op, json={"spec": spec})
    assert publish({"schema": "agenttrace.gate/v1", "suite": {"id": env["suite"]["id"], "version": 9}}
                   ).json()["error"]["code"] == "suite_not_found"
    assert publish({"schema": "agenttrace.gate/v1", "suite": {"id": "a" * 32, "version": 1}}
                   ).json()["error"]["code"] == "suite_not_found"
    other = env["c"].post("/api/v3/suites", json={"name": "y", "agent_id": "agent-y", "source": SRC}, headers=op).json()
    env["c"].post(f"/api/v3/suites/{other['id']}/versions", json={"spec": e4.SUITE}, headers=op)
    assert publish({"schema": "agenttrace.gate/v1", "suite": {"id": other["id"], "version": 1}}
                   ).json()["error"]["code"] == "suite_mismatch"
    ok = publish({"schema": "agenttrace.gate/v1", "suite": {"id": env["suite"]["id"], "version": 1}})
    same = publish({"suite": {"version": 1, "id": env["suite"]["id"]}, "schema": "agenttrace.gate/v1",
                    "max_regression": 0.0, "confidence": 0.95})
    assert ok.status_code == 201 and same.status_code == 200 and same.json()["id"] == ok.json()["id"]
    assert env["c"].post("/api/v3/gates", json={"name": "z", "agent_id": e4.AGENT, "source": SRC},
                         headers=bearer(env["keys"]["runner"])).status_code == 403


@pytest.mark.db
def test_incomparable_inputs_are_refused_and_record_nothing(env) -> None:
    gate = make_gate(env)
    ev_id = standard(env)
    for base, cand, why in (((ev_id, "base"), (ev_id, "base"), "same runs"),
                            ((ev_id, "base"), (ev_id, "nope"), "no configuration")):
        r = decide(env, gate, base, cand)
        assert r.status_code == 409 and r.json()["error"]["code"] == "incomparable", why
        assert any(why in d for d in r.json()["error"]["details"]), r.json()
    running = evaluation(env, key="running-0001")
    r = decide(env, gate, (ev_id, "base"), (running, "cand"))
    assert r.status_code == 409 and any("still running" in d for d in r.json()["error"]["details"])
    three = evaluation(env, key="repeats-0003", repeats=3)
    finalize(env, three)
    r = decide(env, gate, (ev_id, "base"), (three, "cand"))
    assert any("different repeats" in d for d in r.json()["error"]["details"])
    op = bearer(env["keys"]["op"])  # a second dataset version: the case set differs
    env["c"].post(f"/api/v3/datasets/{env['dataset']['id']}/versions", headers=op,
                  json={"cases": [*e4.CASES, {"id": "c3", "input": {}}]})
    r2 = env["c"].post("/api/v3/evaluations", headers=bearer(env["keys"]["runner"]), json={
        "idempotency_key": "dataset-v2-01", "dataset_id": env["dataset"]["id"], "dataset_version": 2,
        "dataset_hash": env["c"].get(f"/api/v3/datasets/{env['dataset']['id']}/versions/2", headers=op
                                     ).json()["content_hash"], "repeats": 1, "runner": {"version": "t"},
        "configs": [{**c.model_dump(mode="json"), "config_hash": e4.runner_config_hash(c)} for c in e4.CFGS]})
    finalize(env, r2.json()["id"])
    r = decide(env, gate, (ev_id, "base"), (r2.json()["id"], "cand"))
    assert any("different dataset versions" in d for d in r.json()["error"]["details"])
    assert env["c"].get("/api/v3/verdicts", headers=op).json()["items"] == []


@pytest.mark.db
def test_comparing_two_separate_evaluations(env) -> None:
    gate = make_gate(env)
    base_ev, cand_ev = evaluation(env, key="base-eval-01"), evaluation(env, key="cand-eval-01")
    for ev_id in (base_ev, cand_ev):
        for case, action in (("c1", "refund"), ("c2", "lookup")):
            upload(env, ev_id, "base", case, trace_id=new_trace(env), output={"action": action})
            upload(env, ev_id, "cand", case, trace_id=new_trace(env), output={"action": action})
        finalize(env, ev_id)
    v = decide(env, gate, (base_ev, "base"), (cand_ev, "cand")).json()
    assert v["verdict"] == "PASS", v["reasons"]
    assert v["baseline"]["scoring_id"] != v["candidate"]["scoring_id"]


@pytest.mark.db
def test_verdict_access_is_authenticated_and_source_bound(env) -> None:
    c, k = env["c"], env["keys"]
    ev_id = standard(env)
    gate = make_gate(env)
    assert decide(env, gate, (ev_id, "base"), (ev_id, "cand"), who="runner_b").status_code == 404  # not its runs
    assert decide(env, gate, (ev_id, "base"), (ev_id, "cand"), who="reader").status_code == 403
    v = decide(env, gate, (ev_id, "base"), (ev_id, "cand"), who="svc_op")  # operate may decide
    assert v.status_code == 201
    vid = v.json()["id"]
    assert c.get(f"/api/v3/verdicts/{vid}", headers=bearer(k["reader"])).status_code == 200
    assert c.get(f"/api/v3/verdicts/{vid}", headers=bearer(k["runner_b"])).status_code == 200  # same source
    assert c.get(f"/api/v3/verdicts/{vid}", headers=bearer(k["runner_o"])).status_code == 404  # other source
    assert c.get("/api/v3/verdicts", headers=bearer(k["runner_o"])).json()["items"] == []
    assert c.get(f"/api/v3/verdicts/{vid}").status_code == 401
    assert c.get(f"/api/v3/gates/{gate['id']}", headers=bearer(k["runner_o"])).status_code == 404
    listed = c.get("/api/v3/verdicts", params={"evaluation_id": ev_id}, headers=bearer(k["runner"])).json()["items"]
    assert [x["id"] for x in listed] == [vid] and "metrics" not in listed[0]
