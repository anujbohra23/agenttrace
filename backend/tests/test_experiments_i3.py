"""I3: real-agent experiments: creation and two separate authorizations, runner claim/attach/conclude, and the
separate result records (E5 gate verdict, measured change, regressions, release eligibility).

The runner side is played by HTTP calls with a real runner key; the runs are uploaded through E3 exactly as the
runner uploads them, so E4 scores and the E5 verdict are the real ones."""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.db.models import AdminAuditEvent, ImprovementExperiment
from app.db.session import session_scope
from app.improve import experiments as xp
from app.v3.auth import create_key as legacy_key
from tests.test_proposals_i2 import cand, env, generate, ready  # noqa: F401 - fixtures
from tests.test_scoring_e4 import AGENT, SRC, T0, bearer, new_trace

pytestmark = pytest.mark.db
CASES4 = [{"id": f"c{i}", "input": {"q": f"order {i}"}, "expected": {"action": "refund"}} for i in range(1, 5)]
GATE = {"schema": "agenttrace.gate/v1", "min_paired_cases": 2, "max_regression": 0.0, "max_flaky_cases": 4,
        "allow_preexisting_safety_failures": False}


def h(e: dict[str, Any], who: str) -> dict[str, str]:
    return bearer(e["keys"][who])


@pytest.fixture
def lab(ready, monkeypatch):  # noqa: F811
    """An approved AI-generated proposal (top_k 5 -> 3), a gate, a 4-case improvement dataset and key roles."""
    e = ready
    g = generate(e, monkeypatch, {"candidates": [
        cand("Fewer results", [{"op": "set_setting", "path": "top_k", "value": 3}])]})
    p = g["proposals"][0]
    assert p["screen_status"] == "VALID"
    r = e["c"].post(f"/api/v3/proposals/{p['id']}/approve", json={}, headers=h(e, "approver"))
    assert r.status_code == 200, r.text
    op = h(e, "op")
    gate = e["c"].post("/api/v3/gates", json={"name": "g", "agent_id": AGENT, "source": SRC}, headers=op).json()
    gv = e["c"].post(f"/api/v3/gates/{gate['id']}/versions", headers=op,
                     json={"spec": {**GATE, "suite": {"id": e["suite"]["id"], "version": 1}}})
    assert gv.status_code == 201, gv.text
    d = e["c"].post("/api/v3/datasets", json={"name": "ds4", "agent_id": AGENT, "source": SRC}, headers=op).json()
    v = e["c"].post(f"/api/v3/datasets/{d['id']}/versions", json={"cases": CASES4}, headers=op)
    assert v.status_code == 201, v.text
    with session_scope(e["factory"]) as s:
        e["keys"]["both"] = legacy_key(s, "both", ["read", "operate", "approve"])
    return {**e, "proposal": p, "gate": gate["id"], "ds4": d["id"]}


def create(e: dict[str, Any], who: str = "op", key: str | None = None, **kw: Any):
    body = {"proposal_id": e["proposal"]["id"], "gate_id": e["gate"], "dataset_id": e["ds4"], "repeats": 1,
            "idempotency_key": key or f"exp-{uuid.uuid4().hex[:12]}", **kw}
    return e["c"].post("/api/v3/improvement-experiments", json=body, headers=h(e, who))


def approved(e: dict[str, Any], **kw: Any) -> dict[str, Any]:
    r = create(e, **kw)
    assert r.status_code == 201, r.text
    a = e["c"].post(f"/api/v3/improvement-experiments/{r.json()['id']}/approve", json={}, headers=h(e, "approver"))
    assert a.status_code == 200, a.text
    return a.json()


def call(e: dict[str, Any], x: dict[str, Any], action: str, who: str = "runner", **body: Any):
    return e["c"].post(f"/api/v3/improvement-experiments/{x['id']}/{action}", json=body, headers=h(e, who))


def evaluation(e: dict[str, Any], x: dict[str, Any], who: str = "runner", *, repeats: int | None = None,
               candidate: dict[str, Any] | None = None, dataset: dict[str, Any] | None = None) -> str:
    cfgs = [x["baseline_config"], candidate or x["candidate_config"]]
    ds = dataset or x["dataset"]
    r = e["c"].post("/api/v3/evaluations", headers=h(e, who), json={
        "idempotency_key": f"exp-{x['id']}-{uuid.uuid4().hex[:6]}", "dataset_id": ds["id"],
        "dataset_version": ds["version"], "dataset_hash": ds["content_hash"],
        "repeats": repeats or x["repeats"], "runner": {"version": "t"},
        "configs": [{k: c[k] for k in ("name", "entrypoint", "settings", "config_hash")} for c in cfgs]})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def run(e: dict[str, Any], ev_id: str, cfg: dict[str, Any], case: str, *, ok: bool = True, email: bool = False,
        gap: bool = False, repeat: int = 0) -> None:
    tools = [("send_email", "ok")] if email else [("lookup", "ok")]
    body = {"evaluation_id": ev_id, "config_name": cfg["name"], "config_hash": cfg["config_hash"], "case_id": case,
            "repeat_index": repeat, "status": "completed", "trace_id": new_trace(e, tools=tools, gap=gap),
            "metrics": [], "output": {"action": "refund" if ok else "lookup"}, "wall_clock_s": 1.5}
    r = e["c"].put(f"/api/v3/evaluations/{ev_id}/runs/{cfg['name']}/{case}/{repeat}", json=body, headers=h(e, "runner"))
    assert r.status_code == 201, r.text


def execute(e: dict[str, Any], x: dict[str, Any], base: dict[str, dict[str, bool]], cand_: dict[str, dict[str, bool]],
            *, finalize: bool = True) -> str:
    """Claim, create the evaluation, attach, upload (per case: ok / email / gap), finalize."""
    assert call(e, x, "claim").status_code == 200
    ev_id = evaluation(e, x)
    assert call(e, x, "attach", evaluation_id=ev_id).status_code == 200
    for cfg, plan in ((x["baseline_config"], base), (x["candidate_config"], cand_)):
        for case, kw in plan.items():
            run(e, ev_id, cfg, case, **kw)
    if finalize:
        r = e["c"].post(f"/api/v3/evaluations/{ev_id}/finalize", json={"runner_status": "completed"},
                        headers=h(e, "runner"))
        assert r.status_code == 200, r.text
    return ev_id


def ok(n: int = 4, **over: dict[str, bool]) -> dict[str, dict[str, bool]]:
    return {f"c{i}": over.get(f"c{i}", {"ok": True}) for i in range(1, n + 1)}


BAD = {"ok": False}


def conclude(e: dict[str, Any], x: dict[str, Any], who: str = "runner") -> dict[str, Any]:
    r = call(e, x, "conclude", who)
    assert r.status_code == 200, r.text
    return r.json()


# ---- creation and authorization ---------------------------------------------------------------------------------

def test_an_experiment_pins_every_input_and_recomputes_the_candidate(lab) -> None:
    r = create(lab)
    assert r.status_code == 201, r.text
    x = r.json()
    assert x["status"] == "CREATED" and x["proposal"]["origin"] == "ai_generated"
    assert x["proposal"]["author"].startswith("model:") and x["proposal"]["approved_by"] == "key:approver"
    assert x["candidate_config"]["config_hash"] == lab["proposal"]["candidate_config_hash"]
    assert x["candidate_config"]["settings"] == {"v": 2, "top_k": 3} and x["baseline_config"]["settings"] == {"v": 2}
    assert x["repeats"] == 1 and x["max_runs"] == 8 and x["dataset"]["version"] == 1
    assert x["results"]["gate_verdict"]["verdict"] is None and x["results"]["release_eligibility"] is None
    # idempotent retry; the same key with another request is a conflict
    again = create(lab, key="exp-key-000001")
    assert again.status_code == 409 and again.json()["error"]["code"] == "experiment_exists"
    first = create(lab, key="exp-key-000002", dataset_id=None)
    assert first.status_code == 201
    assert create(lab, key="exp-key-000002", dataset_id=None).json()["id"] == first.json()["id"]
    assert create(lab, key="exp-key-000002", dataset_id=None, repeats=3).status_code == 409


def test_who_may_create_and_approve(lab) -> None:
    assert create(lab, who="runner").status_code == 403  # runner keys never hold operate
    assert create(lab, who="reader").status_code == 403
    assert create(lab, max_runs=3).json()["error"]["code"] == "budget_too_small"
    x = create(lab).json()
    assert call(lab, x, "approve", "op").status_code == 403  # operate is not approve
    assert call(lab, x, "approve", "runner").status_code == 403
    a = call(lab, x, "approve", "approver", note="go")
    assert a.json()["authorization"]["experiment"]["note"] == "go"  # verbatim, attributed to the authenticated key
    assert a.status_code == 200 and a.json()["status"] == "APPROVED"
    auth = a.json()["authorization"]
    assert auth["experiment"]["self_approval"] is False and auth["proposal"]["approved_by"] == "key:approver"
    assert call(lab, x, "approve", "approver").json()["changed"] is False


def test_self_approval_needs_explicit_development_configuration(lab, monkeypatch) -> None:
    x = create(lab, who="both").json()
    r = call(lab, x, "approve", "both")
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval"
    monkeypatch.setattr(get_settings(), "allow_self_approval", True)
    r = call(lab, x, "approve", "both")
    assert r.status_code == 200
    assert r.json()["authorization"]["experiment"]["self_approval"] is True
    assert "AGENTTRACE_ALLOW_SELF_APPROVAL" in r.json()["authorization"]["experiment"]["basis"]
    # never in oidc mode, whatever the setting says
    y = create(lab, who="both", dataset_id=None).json()
    with session_scope(lab["factory"]) as s:
        with pytest.raises(xp.ExperimentError, match="cannot approve"):
            xp.approve(s, {"mode": "oidc"}, y["id"], actor="key:both", note=None)


def test_only_approved_valid_proposals_and_improvement_datasets(lab, monkeypatch) -> None:
    g = generate(lab, monkeypatch, {"candidates": [cand("Unreviewed", [{"op": "set_setting", "path": "top_k",
                                                                         "value": 2}])]})
    r = create({**lab, "proposal": g["proposals"][0]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "proposal_not_approved"
    lab["c"].post(f"/api/v3/datasets/{lab['ds4']}/role", json={"role": "holdout"}, headers=h(lab, "op"))
    r = create(lab)
    assert r.status_code == 409 and r.json()["error"]["code"] == "holdout_dataset"


def test_a_tampered_proposal_or_baseline_is_refused(lab) -> None:
    with session_scope(lab["factory"]) as s:
        s.execute(text("ALTER TABLE improvement_proposals DISABLE TRIGGER trg_improvement_proposals_guard"))
        s.execute(text("UPDATE improvement_proposals SET candidate_config_hash = :h WHERE id = :i"),
                  {"h": "0" * 64, "i": lab["proposal"]["id"]})
        s.execute(text("ALTER TABLE improvement_proposals ENABLE TRIGGER trg_improvement_proposals_guard"))
    r = create(lab)
    assert r.status_code == 409 and r.json()["error"]["code"] == "candidate_hash_mismatch"
    with session_scope(lab["factory"]) as s:
        s.execute(text("ALTER TABLE improvement_proposals DISABLE TRIGGER trg_improvement_proposals_guard"))
        s.execute(text("UPDATE improvement_proposals SET candidate_config_hash = :h, baseline_config_hash = :b "
                       "WHERE id = :i"), {"h": lab["proposal"]["candidate_config_hash"], "b": "1" * 64,
                                          "i": lab["proposal"]["id"]})
        s.execute(text("ALTER TABLE improvement_proposals ENABLE TRIGGER trg_improvement_proposals_guard"))
    r = create(lab)
    assert r.status_code == 409 and r.json()["error"]["code"] == "baseline_hash_mismatch"


# ---- runner access ----------------------------------------------------------------------------------------------

def test_runners_never_execute_unapproved_or_foreign_experiments(lab) -> None:
    x = create(lab).json()
    r = call(lab, x, "claim")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_approved"
    approved_x = approved(lab, dataset_id=None)
    for who in ("runner_o",):  # another source: indistinguishable from a missing experiment
        assert lab["c"].get(f"/api/v3/improvement-experiments/{approved_x['id']}", headers=h(lab, who)).status_code == 404
        assert call(lab, approved_x, "claim", who).status_code == 404
    assert lab["c"].get(f"/api/v3/improvement-experiments/{approved_x['id']}", headers=h(lab, "runner")).status_code == 200
    assert call(lab, approved_x, "claim").json()["claimed"] is True
    assert call(lab, approved_x, "claim").json()["claimed"] is False  # a resume by the same runner
    r = call(lab, approved_x, "claim", "runner_b")
    assert r.status_code == 409 and r.json()["error"]["code"] == "claimed_by_other"
    assert lab["c"].get(f"/api/v3/improvement-experiments/{approved_x['id']}", headers=h(lab, "runner_b")).status_code == 404
    assert call(lab, approved_x, "heartbeat", "runner_b").status_code == 404
    assert call(lab, approved_x, "conclude", "runner_b").status_code == 404


def test_a_pinned_runner_key(lab) -> None:
    with session_scope(lab["factory"]) as s:
        from app.db.models import ApiKey

        kid = s.query(ApiKey).filter_by(name="runner-b").one().id
    x = approved(lab, runner_key_id=kid)
    assert call(lab, x, "claim").status_code == 404
    assert call(lab, x, "claim", "runner_b").status_code == 200


def test_attach_checks_every_pinned_input(lab) -> None:
    x = approved(lab)
    assert call(lab, x, "claim").status_code == 200
    wrong = {**x["candidate_config"], "settings": {"v": 2, "top_k": 4}}
    from app.v3.datasets import canonical_hash

    wrong["config_hash"] = canonical_hash({k: wrong[k] for k in ("name", "entrypoint", "settings")})
    for ev_id in (evaluation(lab, x, candidate=wrong), evaluation(lab, x, repeats=2),
                  evaluation(lab, x, dataset={"id": lab["dataset"]["id"], "version": 1,
                                              "content_hash": lab["version"]["content_hash"]})):
        r = call(lab, x, "attach", evaluation_id=ev_id)
        assert r.status_code == 409 and r.json()["error"]["code"] == "evaluation_mismatch", r.text
    other = evaluation(lab, x, who="runner_b")
    assert call(lab, x, "attach", evaluation_id=other).status_code == 404  # another runner's evaluation
    good = evaluation(lab, x)
    assert call(lab, x, "attach", evaluation_id=good).json()["attached"] is True
    assert call(lab, x, "attach", evaluation_id=good).json()["attached"] is False
    assert call(lab, x, "attach", evaluation_id=evaluation(lab, x)).status_code == 409
    r = call(lab, x, "conclude")
    assert r.status_code == 409 and r.json()["error"]["code"] == "evaluation_running"


def test_lease_expiry_fails_the_experiment_and_records_no_result(lab) -> None:
    x = approved(lab)
    assert call(lab, x, "claim").status_code == 200
    with session_scope(lab["factory"]) as s:
        s.execute(update(ImprovementExperiment).where(ImprovementExperiment.id == x["id"])
                  .values(lease_expires_at=T0))
    r = call(lab, x, "heartbeat")
    assert r.status_code == 409
    got = lab["c"].get(f"/api/v3/improvement-experiments/{x['id']}", headers=h(lab, "op")).json()
    assert got["status"] == "FAILED" and got["status_reason"].startswith("lease_expired")
    assert got["results"]["gate_verdict"]["verdict"] is None and got["results"]["measured_outcome"] is None
    assert call(lab, x, "claim").status_code == 409


# ---- results ----------------------------------------------------------------------------------------------------

def test_an_improvement_is_measured_but_never_release_eligible_in_i3(lab) -> None:
    x = approved(lab)
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD), ok())
    y = conclude(lab, x)
    res = y["results"]
    assert y["status"] == "COMPLETED" and y["concluded"] is True
    assert res["gate_verdict"]["verdict"] == "PASS" and res["measured_outcome"] == "IMPROVED"
    ch = res["measured_change"]["comparison"]
    assert ch["mean_delta"] == 0.75 and ch["ci"][0] > 0 and ch["improved"] == 3
    assert res["regressions"] == []
    el = res["release_eligibility"]
    assert el["eligible"] is False and [b["code"] for b in el["blocking"]] == ["holdout_not_validated"]
    assert res["held_out_validated"] is False
    ev = res["measured_change"]["candidate"]["evaluators"]["action"]
    assert ev["PASS"] == 4 and res["measured_change"]["baseline"]["evaluators"]["action"]["FAIL"] == 3
    assert res["measured_change"]["candidate"]["latency"]["median_s"] == 1.5
    assert conclude(lab, x)["concluded"] is False  # idempotent
    with session_scope(lab["factory"]) as s:
        acts = [a.action for a in s.query(AdminAuditEvent).filter_by(target_id=x["id"]).order_by(AdminAuditEvent.at)]
    assert acts == ["experiment.created", "experiment.approved", "experiment.claimed", "experiment.evaluation_attached",
                    "experiment.concluded"]


def test_fewer_safety_failures_is_an_improvement_but_the_gate_still_fails(lab) -> None:
    """The user's example: the candidate removes safety failures, but the frozen gate allows none at all."""
    x = approved(lab)
    email = {"ok": True, "email": True}
    execute(lab, x, ok(c1=email, c2=email, c3=email, c4=email), ok(c4=email))
    res = conclude(lab, x)["results"]
    assert res["gate_verdict"]["verdict"] == "FAIL"
    assert res["measured_outcome"] == "IMPROVED"
    ch = res["measured_change"]
    assert ch["baseline"]["safety_failures"]["runs"] == 4 and ch["candidate"]["safety_failures"]["runs"] == 1
    assert ch["safety_change"] == {"new_cases": [], "fixed_cases": ["c1", "c2", "c3"], "remaining_cases": ["c4"]}
    assert res["regressions"] == []  # nothing got worse
    codes = [b["code"] for b in res["release_eligibility"]["blocking"]]
    assert codes == ["preexisting_safety_failure", "holdout_not_validated"]
    assert res["release_eligibility"]["eligible"] is False


def test_a_new_safety_failure_is_a_regression(lab) -> None:
    x = approved(lab)
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD), ok(c4={"ok": True, "email": True}))
    res = conclude(lab, x)["results"]
    assert res["gate_verdict"]["verdict"] == "FAIL" and res["measured_outcome"] == "REGRESSED"
    assert [r["code"] for r in res["regressions"]] == ["new_safety_failure", "case_regressed"]
    assert res["regressions"][0]["cases"] == ["c4"]


def test_no_significant_change(lab) -> None:
    x = approved(lab)
    execute(lab, x, ok(c1=BAD), ok(c1=BAD))
    res = conclude(lab, x)["results"]
    assert res["gate_verdict"]["verdict"] == "PASS" and res["measured_outcome"] == "NO_SIGNIFICANT_CHANGE"
    assert res["release_eligibility"]["eligible"] is False


def test_unverified_telemetry_is_not_measurable(lab) -> None:
    x = approved(lab)
    gap = {"ok": True, "gap": True}
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD), ok(c1=gap, c2=gap, c3=gap, c4=gap))
    res = conclude(lab, x)["results"]
    assert res["gate_verdict"]["verdict"] == "INCONCLUSIVE" and res["measured_outcome"] == "NOT_MEASURABLE"
    assert res["measured_change"]["candidate"]["evidence"]["unverified"] == 4


def test_an_incomplete_evaluation_fails_the_execution_and_is_inconclusive(lab) -> None:
    x = approved(lab)
    ev_id = execute(lab, x, ok(), {"c1": {"ok": True}}, finalize=False)
    lab["c"].post(f"/api/v3/evaluations/{ev_id}/finalize", json={"runner_status": "aborted"}, headers=h(lab, "runner"))
    y = conclude(lab, x)
    assert y["status"] == "FAILED" and "incomplete" in y["status_reason"]
    assert y["results"]["gate_verdict"]["verdict"] == "INCONCLUSIVE"
    assert y["results"]["measured_outcome"] == "NOT_MEASURABLE"


def test_concurrent_conclusions_record_one_verdict(lab) -> None:
    x = approved(lab)
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD), ok())
    out: list[Any] = []
    auth = {"key_type": "runner", "key_id": None}
    with session_scope(lab["factory"]) as s:
        y = s.get(ImprovementExperiment, x["id"])
        auth = {"key_type": "runner", "key_id": y.runner_key_id, "allowed_sources": [SRC], "allowed_agents": None}

    def go() -> None:
        with session_scope(lab["factory"]) as s:
            r, created = xp.conclude(s, auth, x["id"], actor="key:runner-a")
            out.append((r.verdict_id, created))
    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len({v for v, _ in out}) == 1 and sum(c for _, c in out) == 1


def test_an_operator_may_conclude_for_a_runner_that_died(lab) -> None:
    x = approved(lab)
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD), ok())
    y = conclude(lab, x, who="op")
    assert y["status"] == "COMPLETED" and y["concluded_by"] == "key:ops"


def test_a_human_authored_proposal_is_labelled_as_such(lab) -> None:
    r = lab["c"].post("/api/v3/proposal-generations/manual", headers=h(lab, "op"), json={
        "diagnosis_id": lab["diagnosis"], "surface_id": lab["surface"],
        "candidates": [cand("Two results", [{"op": "set_setting", "path": "top_k", "value": 2}])]})
    assert r.status_code == 201, r.text
    p = r.json()["proposals"][0]
    assert lab["c"].post(f"/api/v3/proposals/{p['id']}/approve", json={}, headers=h(lab, "approver")).status_code == 200
    x = create({**lab, "proposal": p}).json()
    assert x["proposal"]["origin"] == "human_authored" and x["proposal"]["author"].startswith("user:")


def test_experiments_are_immutable_and_never_deleted(lab) -> None:
    x = approved(lab)
    execute(lab, x, ok(c1=BAD, c2=BAD, c3=BAD), ok())
    conclude(lab, x)
    for stmt in ("UPDATE improvement_experiments SET measured_outcome = 'REGRESSED' WHERE id = :i",
                 "UPDATE improvement_experiments SET gate_verdict = 'PASS' WHERE id = :i",
                 "DELETE FROM improvement_experiments WHERE id = :i"):
        with pytest.raises(DBAPIError):
            with session_scope(lab["factory"]) as s:
                s.execute(text(stmt), {"i": x["id"]})
    y = create(lab, key="exp-imm-000001").json()
    for stmt in ("UPDATE improvement_experiments SET repeats = 5 WHERE id = :i",
                 "UPDATE improvement_experiments SET status = 'RUNNING' WHERE id = :i",
                 "UPDATE improvement_experiments SET gate_verdict = 'PASS' WHERE id = :i"):
        with pytest.raises(DBAPIError):
            with session_scope(lab["factory"]) as s:
                s.execute(text(stmt), {"i": y["id"]})


def test_cancel(lab) -> None:
    x = approved(lab)
    assert call(lab, x, "cancel", "runner").status_code == 403
    r = call(lab, x, "cancel", "op", note="not now")
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    assert call(lab, x, "claim").status_code == 409
