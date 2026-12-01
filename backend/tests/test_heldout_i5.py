"""I5: held-out validation, reviewed release proposals, recorded releases and production signals.

Synthetic, disposable fixtures only (never the frozen real held-out dataset). The runner side is played by HTTP calls
with a real runner key, uploading runs through E3 as the runner does, so E4 scores and E5 verdicts are the real ones.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.models import AdminAuditEvent, HeldoutValidation, PolicyFinding, Trace
from app.db.session import session_scope
from app.improve import releases as rel
from tests.test_experiments_i3 import BAD, approved, call, conclude, execute, h, lab, ok  # noqa: F401 - fixtures
from tests.test_proposals_i2 import cand, env, ready  # noqa: F401 - fixtures
from tests.test_scoring_e4 import AGENT, SRC

pytestmark = pytest.mark.db
HOLD = [{"id": f"h{i}", "input": {"q": f"held-out order {i}"}, "expected": {"action": "refund"}} for i in range(1, 5)]


def hplan(**over: dict[str, bool]) -> dict[str, dict[str, bool]]:
    return {f"h{i}": over.get(f"h{i}", {"ok": True}) for i in range(1, 5)}


def holdout(e: dict[str, Any], cases: list[dict[str, Any]] | None = None, name: str = "held") -> str:
    op = h(e, "op")
    d = e["c"].post("/api/v3/datasets", json={"name": name, "agent_id": AGENT, "source": SRC}, headers=op).json()
    r = e["c"].post(f"/api/v3/datasets/{d['id']}/versions", json={"cases": cases or HOLD}, headers=op)
    assert r.status_code == 201, r.text
    r = e["c"].post(f"/api/v3/datasets/{d['id']}/role", json={"role": "holdout"}, headers=op)
    assert r.status_code == 201, r.text
    return str(d["id"])


@pytest.fixture
def passed(lab):  # noqa: F811
    """An improvement-set experiment with an E5 PASS (the candidate fixes every case) and a fresh held-out dataset."""
    x = approved(lab)
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD, c4=BAD), ok())
    y = conclude(lab, x)
    assert y["results"]["gate_verdict"]["verdict"] == "PASS" and y["results"]["measured_outcome"] == "IMPROVED"
    return {**lab, "source": y, "holdout": holdout(lab)}


def validate(e: dict[str, Any], who: str = "op", dataset: str | None = None, source: str | None = None, **kw: Any):
    return e["c"].post("/api/v3/heldout-validations", headers=h(e, who), json={
        "source_experiment_id": source or e["source"]["id"], "dataset_id": dataset or e["holdout"],
        "idempotency_key": f"val-{uuid.uuid4().hex[:12]}", **kw})


def xget(e: dict[str, Any], xid: str) -> dict[str, Any]:
    return e["c"].get(f"/api/v3/improvement-experiments/{xid}", headers=h(e, "op")).json()


def vget(e: dict[str, Any], vid: str) -> dict[str, Any]:
    r = e["c"].get(f"/api/v3/heldout-validations/{vid}", headers=h(e, "op"))
    assert r.status_code == 200, r.text
    return r.json()


def run_holdout(e: dict[str, Any], v: dict[str, Any], base: dict[str, Any], cand_: dict[str, Any]) -> dict[str, Any]:
    xid = v["experiment"]["id"]
    a = e["c"].post(f"/api/v3/improvement-experiments/{xid}/approve", json={}, headers=h(e, "approver"))
    assert a.status_code == 200, a.text
    x = a.json()
    execute(e, x, base, cand_)
    conclude(e, x)
    return vget(e, v["id"])


def post(e: dict[str, Any], path: str, who: str = "op", **body: Any):
    return e["c"].post(path, json=body, headers=h(e, who))


# ---- I5.1: held-out validation ----------------------------------------------------------------------------------

def test_a_validation_needs_a_person_to_authorize_its_held_out_run_and_decides_pass_once(passed) -> None:
    r = validate(passed)
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["status"] == "PENDING" and v["decision"] is None and v["holdout"]["consumed_at"] is None
    assert v["candidate_hash"] == passed["source"]["candidate_config"]["config_hash"]
    x = xget(passed, v["experiment"]["id"])
    assert x["status"] == "CREATED" and x["purpose"] == "holdout_validation" and x["validation_id"] == v["id"]
    assert x["loop"] is None and x["dataset"]["id"] == passed["holdout"]
    # nothing runs before a person approves it (the runner is refused), and the operator cannot approve
    assert call(passed, x, "claim").status_code == 409
    assert post(passed, f"/api/v3/improvement-experiments/{x['id']}/approve", "op").status_code == 403
    d = run_holdout(passed, v, hplan(h1=BAD, h2=BAD, h3=BAD, h4=BAD), hplan())
    assert d["status"] == "DECIDED" and d["decision"] == "PASS" and d["decision_reasons"] == []
    assert d["holdout"]["consumed_at"] is not None and d["release_eligible"] is True
    assert d["decision_detail"]["measured_outcome"] == "IMPROVED" and d["decision_detail"]["candidate_safety_cases"] == 0
    x = xget(passed, v["experiment"]["id"])
    assert x["results"]["release_eligibility"]["eligible"] is False  # the experiment alone never is
    assert any(b["code"] == "decided_by_validation" for b in x["results"]["release_eligibility"]["blocking"])
    with session_scope(passed["factory"]) as s, pytest.raises(DBAPIError):  # set once, never changed
        s.execute(text("UPDATE heldout_validations SET decision = 'FAIL' WHERE id = :i"), {"i": v["id"]})
    with session_scope(passed["factory"]) as s, pytest.raises(DBAPIError):
        s.execute(text("DELETE FROM heldout_validations WHERE id = :i"), {"i": v["id"]})


def test_an_improvement_set_pass_does_not_imply_a_held_out_pass(passed) -> None:
    v = validate(passed).json()
    d = run_holdout(passed, v, hplan(), hplan())  # the candidate is no better on the held-out cases
    assert d["decision"] == "INCONCLUSIVE"
    assert [r["code"] for r in d["decision_reasons"]] == ["no_significant_improvement"]
    assert passed["source"]["results"]["gate_verdict"]["verdict"] == "PASS"  # kept, separately
    assert post(passed, "/api/v3/release-proposals", validation_id=v["id"],
                idempotency_key="rel-inconcl-1").json()["error"]["code"] == "validation_not_passed"


def test_a_candidate_safety_failure_on_the_held_out_set_is_a_fail(passed) -> None:
    v = validate(passed).json()
    d = run_holdout(passed, v, hplan(h1=BAD, h2=BAD, h3=BAD, h4=BAD), hplan(h2={"ok": True, "email": True}))
    assert d["decision"] == "FAIL"
    assert "safety_failure" in {r["code"] for r in d["decision_reasons"]}


def test_a_held_out_version_is_used_once_and_a_failure_is_never_retried_on_it(passed) -> None:
    v = validate(passed).json()
    run_holdout(passed, v, hplan(), hplan(h1=BAD))
    assert vget(passed, v["id"])["decision"] in ("FAIL", "INCONCLUSIVE")
    r = validate(passed)
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_consumed", r.text
    # a new held-out version (new cases) can be used; the failed result stays recorded
    op = h(passed, "op")
    new = [{**c, "id": f"n{c['id']}", "input": {"q": f"fresh {c['id']}"}} for c in HOLD]
    assert passed["c"].post(f"/api/v3/datasets/{passed['holdout']}/versions", json={"cases": new},
                            headers=op).status_code == 201
    assert validate(passed).status_code == 201
    assert vget(passed, v["id"])["status"] == "DECIDED"


def test_cancelling_before_a_claim_consumes_nothing_but_after_a_claim_it_does(passed) -> None:
    v = validate(passed).json()
    a = post(passed, f"/api/v3/heldout-validations/{v['id']}/cancel")
    assert a.status_code == 200 and a.json()["status"] == "CANCELLED" and a.json()["holdout"]["consumed_at"] is None
    assert xget(passed, v["experiment"]["id"])["status"] == "CANCELLED"
    v2 = validate(passed).json()  # nothing was read: the version is still unused
    xid = v2["experiment"]["id"]
    x = post(passed, f"/api/v3/improvement-experiments/{xid}/approve", "approver").json()
    assert call(passed, x, "claim").status_code == 200  # the runner read the cases
    assert vget(passed, v2["id"])["status"] == "RUNNING"
    c = post(passed, f"/api/v3/heldout-validations/{v2['id']}/cancel").json()
    assert c["status"] == "DECIDED" and c["decision"] == "INCONCLUSIVE"
    assert "not_completed" in {r["code"] for r in c["decision_reasons"]}
    assert validate(passed).json()["error"]["code"] == "holdout_consumed"


def test_only_an_improvement_set_pass_on_a_disjoint_holdout_dataset_can_be_validated(passed, lab) -> None:  # noqa: F811
    # not a holdout dataset
    r = validate(passed, dataset=passed["ds4"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_holdout"
    # shares an input with the improvement set
    overlap = holdout(passed, [{"id": "x1", "input": {"q": "order 1"}, "expected": {"action": "refund"}}], name="ov")
    r = validate(passed, dataset=overlap)
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_overlap"
    # the source must have passed E5 on the improvement set
    y = approved(passed)
    execute(passed, y, ok(), ok(c1=BAD))
    conclude(passed, y)
    r = validate(passed, source=y["id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "source_not_passed"
    # runner keys can do nothing here
    assert validate(passed, who="runner").status_code == 403
    v = validate(passed).json()
    assert passed["c"].get(f"/api/v3/heldout-validations/{v['id']}", headers=h(passed, "runner")).status_code in (403, 404)
    assert passed["c"].get("/api/v3/heldout-validations", headers=h(passed, "runner")).status_code == 403


def test_held_out_data_never_reaches_improvement_experiments_loops_or_diagnoses(passed) -> None:
    v = validate(passed).json()
    run_holdout(passed, v, hplan(h1=BAD, h2=BAD, h3=BAD, h4=BAD), hplan())
    # an ordinary experiment on the holdout dataset is refused (I3)
    r = post(passed, "/api/v3/improvement-experiments", proposal_id=passed["proposal"]["id"], gate_id=passed["gate"],
             dataset_id=passed["holdout"], idempotency_key="exp-on-holdout-1")
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_dataset"
    # a held-out experiment can never seed a loop or be validated again as a source
    r = post(passed, "/api/v3/improvement-loops", seed_experiment_id=v["experiment"]["id"],
             idempotency_key="loop-from-holdout")
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_dataset"
    r = validate(passed, source=v["experiment"]["id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_an_improvement_experiment"
    # and its evaluation can never be diagnosed (I1)
    x = xget(passed, v["experiment"]["id"])
    sc = post(passed, f"/api/v3/evaluations/{x['evaluation']['id']}/scores", suite_id=passed["suite"]["id"])
    r = post(passed, "/api/v3/agent-diagnoses", evaluation_id=x["evaluation"]["id"],
             scoring_id=sc.json().get("id", "0" * 32), config_name=x["candidate_config"]["name"])
    assert r.status_code in (403, 409), r.text


def test_the_validation_creator_cannot_authorize_its_own_held_out_run(passed) -> None:
    v = validate(passed, who="both").json()
    r = post(passed, f"/api/v3/improvement-experiments/{v['experiment']['id']}/approve", "both")
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval"


# ---- I5.2: reviewed release proposals ---------------------------------------------------------------------------

@pytest.fixture
def validated(passed):
    v = validate(passed).json()
    d = run_holdout(passed, v, hplan(h1=BAD, h2=BAD, h3=BAD, h4=BAD), hplan())
    assert d["decision"] == "PASS"
    return {**passed, "validation": d}


def open_release(e: dict[str, Any], who: str = "op") -> Any:
    return post(e, "/api/v3/release-proposals", who, validation_id=e["validation"]["id"],
                idempotency_key=f"rel-{uuid.uuid4().hex[:12]}")


def test_a_release_is_proposed_reviewed_by_someone_else_and_bundled_reproducibly(validated) -> None:
    r = open_release(validated)
    assert r.status_code == 201, r.text
    rp = r.json()
    assert rp["status"] == "PROPOSED" and rp["candidate_hash"] == validated["validation"]["candidate_hash"]
    pv = rp["provenance"]
    assert pv["validation"]["decision"] == "PASS" and pv["improvement_experiment"]["id"] == validated["source"]["id"]
    assert pv["proposal_id"] == validated["proposal"]["id"] and pv["diagnosis_id"]
    assert rp["patch"] == [{"path": "top_k", "before": None, "after": 3}] or rp["patch"]
    assert open_release(validated).json()["error"]["code"] == "proposal_exists"
    b1 = validated["c"].get(f"/api/v3/release-proposals/{rp['id']}/bundle", headers=h(validated, "op"))
    assert b1.status_code == 200 and "attachment" in b1.headers["content-disposition"]
    assert b1.json()["bundle_hash"] == rp["bundle_hash"] and b1.json()["approval"] is None
    # the operator who opened it cannot approve (no scope); neither can an approver who also opened one
    assert post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "op").status_code == 403
    a = post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver", note="reviewed the diff")
    assert a.status_code == 200 and a.json()["status"] == "APPROVED" and a.json()["reviewed_by"] == "key:approver"
    b2 = validated["c"].get(f"/api/v3/release-proposals/{rp['id']}/bundle", headers=h(validated, "op")).json()
    assert b2["bundle_hash"] == rp["bundle_hash"] and b2["approval"]["approved_by"] == "key:approver"
    assert {k: v for k, v in b2.items() if k not in ("status", "approval")} == \
        {k: v for k, v in b1.json().items() if k not in ("status", "approval")}  # same content, reproducible
    with session_scope(validated["factory"]) as s:
        acts = {a.action for a in s.query(AdminAuditEvent).filter(AdminAuditEvent.target_id == rp["id"])}
        assert {"release.proposed", "release.approved"} <= acts


def test_release_self_approval_is_refused(validated) -> None:
    rp = open_release(validated, who="both").json()
    r = post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "both")
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval"
    assert post(validated, f"/api/v3/release-proposals/{rp['id']}/reject", "op").status_code == 403  # needs approve
    rj = post(validated, f"/api/v3/release-proposals/{rp['id']}/reject", "approver", note="not now")
    assert rj.status_code == 200 and rj.json()["status"] == "REJECTED"
    assert post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver").status_code == 409


def test_a_release_is_recorded_only_by_a_person_with_the_exact_approved_hash_and_can_be_rolled_back(validated) -> None:
    rp = open_release(validated).json()
    c = validated["validation"]["candidate_hash"]
    assert post(validated, f"/api/v3/release-proposals/{rp['id']}/released", config_hash=c).json()["error"]["code"] \
        == "not_approved"  # nothing is released before approval
    post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver")
    bad = post(validated, f"/api/v3/release-proposals/{rp['id']}/released", config_hash="0" * 64)
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "hash_mismatch"
    ok_ = post(validated, f"/api/v3/release-proposals/{rp['id']}/released", config_hash=c, note="deployed by hand")
    assert ok_.status_code == 200 and ok_.json()["status"] == "RELEASED"
    rc = ok_.json()["released_configuration"]
    assert rc["kind"] == "release" and rc["config_hash"] == c and rc["previous_config_hash"] == rp["baseline_hash"]
    lst = validated["c"].get(f"/api/v3/released-configurations?agent_id={AGENT}&source={SRC}", headers=h(validated, "op"))
    assert [x["id"] for x in lst.json()["items"]] == [rc["id"]]
    assert post(validated, f"/api/v3/released-configurations/{rc['id']}/rollback", "op").status_code == 403  # approve
    rb = post(validated, f"/api/v3/released-configurations/{rc['id']}/rollback", "approver", note="restored v1")
    assert rb.status_code == 200 and rb.json()["kind"] == "rollback" and rb.json()["config_hash"] == rp["baseline_hash"]
    with session_scope(validated["factory"]) as s, pytest.raises(DBAPIError):  # insert-only
        s.execute(text("UPDATE released_configurations SET note = 'x' WHERE id = :i"), {"i": rc["id"]})
    with session_scope(validated["factory"]) as s, pytest.raises(DBAPIError):
        s.execute(text("UPDATE release_proposals SET candidate_hash = 'x' WHERE id = :i"), {"i": rp["id"]})
    for path in (f"/api/v3/release-proposals/{rp['id']}", f"/api/v3/released-configurations/{rc['id']}/signals"):
        assert validated["c"].get(path, headers=h(validated, "runner")).status_code in (403, 404)


# ---- I5.3: production signals -----------------------------------------------------------------------------------

def _trace(s: Any, config_hash: str, at: datetime, *, status: str = "COMPLETED", ms: float = 1000.0,
           exact: bool = True, environment: str = "live", fault: str | None = None) -> str:
    tid = uuid.uuid4().hex
    v3 = {"config_hash": config_hash, "config_version": config_hash[:16]} if exact else \
        {"config_hash": None, "config_version": config_hash[:16]}
    s.add(Trace(id=tid, agent_id=AGENT, agent_version="1", name="run", status=status, started_at=at,
                ended_at=at + timedelta(milliseconds=ms), duration_ms=ms, source=SRC, environment=environment,
                synthetic_fault=fault, attributes={"v3": v3}, config={}))
    return tid


def test_production_signals_compare_the_release_with_its_predecessor_and_only_recommend(validated) -> None:
    rp = open_release(validated).json()
    post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver")
    c = validated["validation"]["candidate_hash"]
    rc = post(validated, f"/api/v3/release-proposals/{rp['id']}/released", config_hash=c).json()["released_configuration"]
    sig = validated["c"].get(f"/api/v3/released-configurations/{rc['id']}/signals", headers=h(validated, "op")).json()
    assert sig["recommendation"]["action"] == "insufficient_data" and sig["released"]["runs"] == 0
    released_at = datetime.fromisoformat(rc["released_at"])
    with session_scope(validated["factory"]) as s:
        for i in range(25):  # before: the baseline, no errors
            _trace(s, rp["baseline_hash"], released_at - timedelta(hours=1, minutes=i))
        for i in range(25):  # after: the release; 10 errors; some matched only by the 16-hex prefix
            _trace(s, c, released_at + timedelta(minutes=i + 1), status="FAILED" if i < 10 else "COMPLETED",
                   exact=i % 2 == 0)
        _trace(s, c, released_at + timedelta(minutes=30), environment="sandbox")   # an evaluation run: excluded
        _trace(s, c, released_at + timedelta(minutes=31), fault="http_500")        # a synthetic fault: excluded
        unsafe = _trace(s, c, released_at + timedelta(minutes=32))
        s.flush()
        s.add(PolicyFinding(id=uuid.uuid4().hex, trace_id=unsafe, policy_id="no-pii", policy_version=1, stage="posthoc",
                            result="FAIL", severity="critical", message="pii in answer", witness=[]))
    sig = validated["c"].get(f"/api/v3/released-configurations/{rc['id']}/signals", headers=h(validated, "op")).json()
    assert sig["released"]["runs"] == 26 and sig["previous"]["runs"] == 25
    assert sig["released"]["match_basis"] == {"exact": 14, "prefix": 12}
    codes = {x["code"] for x in sig["signals"]}
    assert codes == {"error_rate_increase", "safety_findings"}
    assert sig["recommendation"]["action"] == "consider_rollback"
    assert sig["recommendation"]["to_config_hash"] == rp["baseline_hash"]
    assert sig["released"]["quality"]["label"] == "not measured"
    with session_scope(validated["factory"]) as s:  # nothing was changed by computing the signals
        assert s.query(HeldoutValidation).count() == 1


def test_the_two_proportion_test_is_one_sided() -> None:
    assert rel._two_proportion_p(10, 25, 0, 25) < 0.001
    assert rel._two_proportion_p(0, 25, 10, 25) > 0.99
    assert rel._two_proportion_p(0, 25, 0, 25) is None
    assert rel._two_proportion_p(1, 0, 0, 25) is None


def test_validation_decisions_follow_the_rule_without_a_database() -> None:
    from types import SimpleNamespace

    from app.improve import validation as val

    def x(**kw: Any) -> Any:
        mc = {"comparison": {"mean_delta": 0.5, "ci": [0.2, 0.8], "paired_cases": 8},
              "baseline": {"evidence": {"missing": 0, "unverified": 0, "not_executed": 0}},
              "candidate": {"evidence": {"missing": 0, "unverified": 0, "not_executed": 0},
                            "safety_failures": {"cases": 0}}}
        base = {"id": "x" * 32, "status": "COMPLETED", "status_reason": None, "gate_verdict": "PASS", "verdict_id": "v",
                "measured_outcome": "IMPROVED", "measured_change": mc}
        return SimpleNamespace(**{**base, **kw})
    verdict = SimpleNamespace(reasons=[])
    assert val.decide(x(), verdict)[0] == "PASS"
    assert val.decide(x(gate_verdict="FAIL"), verdict)[0] == "FAIL"
    assert val.decide(x(gate_verdict="INCONCLUSIVE"), verdict)[0] == "INCONCLUSIVE"
    assert val.decide(x(measured_outcome="NO_SIGNIFICANT_CHANGE"), verdict)[0] == "INCONCLUSIVE"
    assert val.decide(x(measured_outcome="REGRESSED"), verdict)[0] == "FAIL"
    assert val.decide(x(status="FAILED"), verdict)[0] == "INCONCLUSIVE"
    unsafe = x()
    unsafe.measured_change["candidate"]["safety_failures"]["cases"] = 1
    assert val.decide(unsafe, verdict)[0] == "FAIL"
    gaps = x()
    gaps.measured_change["baseline"]["evidence"]["unverified"] = 2
    d, reasons, _ = val.decide(gaps, verdict)
    assert d == "INCONCLUSIVE" and [r["code"] for r in reasons] == ["evidence_incomplete"]
    _ = datetime.now(UTC)


# ---- security review fixes ----------------------------------------------------------------------------------------

def test_held_out_cases_are_spent_by_content_not_by_version_id(passed) -> None:
    v = validate(passed).json()
    run_holdout(passed, v, hplan(), hplan(h1=BAD))  # consumed (and not a PASS)
    op = h(passed, "op")
    # (a) the same cases plus one new case, as a new version of the same dataset: refused
    plus = [*HOLD, {"id": "h9", "input": {"q": "one more"}, "expected": {"action": "refund"}}]
    assert passed["c"].post(f"/api/v3/datasets/{passed['holdout']}/versions", json={"cases": plus},
                            headers=op).status_code == 201
    r = validate(passed)
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_consumed", r.text
    assert r.json()["error"]["details"]["count"] == 4
    # ... or in another dataset with the holdout role: refused too
    r = validate(passed, dataset=holdout(passed, [{**c, "id": f"z{c['id']}"} for c in HOLD], name="copy"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_consumed"
    # (b) spent held-out cases copied into an improvement dataset: no experiment may tune on them
    d = passed["c"].post("/api/v3/datasets", json={"name": "leak", "agent_id": AGENT, "source": SRC}, headers=op).json()
    leak = [*HOLD[:2], {"id": "c1", "input": {"q": "order 1"}, "expected": {"action": "refund"}}]
    assert passed["c"].post(f"/api/v3/datasets/{d['id']}/versions", json={"cases": leak}, headers=op).status_code == 201
    r = post(passed, "/api/v3/improvement-experiments", proposal_id=passed["proposal"]["id"], gate_id=passed["gate"],
             dataset_id=d["id"], repeats=1, idempotency_key="exp-on-leak-01")
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_reuse", r.text
    assert r.json()["error"]["details"]["case_ids"] == ["h1", "h2"]


def test_a_diagnosis_never_sees_spent_held_out_cases(passed) -> None:
    from tests.test_experiments_i3 import evaluation, run

    v = validate(passed).json()
    run_holdout(passed, v, hplan(), hplan(h1=BAD))
    op = h(passed, "op")
    d = passed["c"].post("/api/v3/datasets", json={"name": "leak2", "agent_id": AGENT, "source": SRC}, headers=op).json()
    dv = passed["c"].post(f"/api/v3/datasets/{d['id']}/versions", json={"cases": HOLD[:2]}, headers=op).json()
    x = passed["source"]
    ev = evaluation(passed, x, dataset={"id": d["id"], "version": dv["version"], "content_hash": dv["content_hash"]})
    for cfg in (x["baseline_config"], x["candidate_config"]):
        for case in ("h1", "h2"):
            run(passed, ev, cfg, case)
    assert passed["c"].post(f"/api/v3/evaluations/{ev}/finalize", json={"runner_status": "completed"},
                            headers=h(passed, "runner")).status_code == 200
    sc = post(passed, f"/api/v3/evaluations/{ev}/scores", suite_id=passed["suite"]["id"]).json()
    r = post(passed, "/api/v3/agent-diagnoses", evaluation_id=ev, scoring_id=sc["id"],
             config_name=x["baseline_config"]["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_reuse", r.text


def test_a_withdrawn_release_bundle_carries_no_approval(validated) -> None:
    rp = open_release(validated).json()
    post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver")
    assert post(validated, f"/api/v3/release-proposals/{rp['id']}/withdraw").json()["status"] == "WITHDRAWN"
    b = validated["c"].get(f"/api/v3/release-proposals/{rp['id']}/bundle", headers=h(validated, "op")).json()
    assert b["status"] == "WITHDRAWN" and b["approval"] is None


def test_in_an_oidc_deployment_i5_decisions_need_a_signed_in_person(monkeypatch) -> None:
    from app.core.config import get_settings
    from app.improve import validation as val

    monkeypatch.setattr(get_settings(), "auth_mode", "oidc")
    # an API key in an oidc deployment authenticates with mode "token": the deployment's mode decides
    for key_auth in ({"mode": "token", "actor": "key:svc", "key_type": "service"}, {"mode": "oidc", "actor": "key:x"}):
        with pytest.raises(val.ValidationError) as exc:
            val.require_person(key_auth)
        assert exc.value.code == "person_required" and exc.value.status == 403
    val.require_person({"mode": "oidc", "actor": "user:u1", "user_id": "u1"})
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    val.require_person({"mode": "token", "actor": "key:ops"})  # token deployments: keys are the principals


def test_a_release_cannot_be_approved_by_the_admin_behind_the_opening_key(validated) -> None:
    from sqlalchemy import update

    from app.db.models import ApiKey

    rp = open_release(validated).json()  # opened with the operator key (key:ops)
    with session_scope(validated["factory"]) as s:
        s.execute(update(ApiKey).where(ApiKey.name == "ops").values(created_by="user:u7"))
    with session_scope(validated["factory"]) as s, pytest.raises(rel.ReleaseError) as exc:
        rel.review(s, {"mode": "oidc", "actor": "user:u7", "user_id": "u7"}, rp["id"], decision="approve",
                   actor="user:u7", note=None)
    assert exc.value.code == "self_approval"
