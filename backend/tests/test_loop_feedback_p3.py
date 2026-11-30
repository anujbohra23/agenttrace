"""P3: I4 loops seeded by an experiment measured on a newer dataset version than its diagnosis.

1. The leakage screen of a loop generation also covers the dataset version the seed experiment ran (immutable id),
   never another agent's or source's dataset, never a holdout dataset.
2. A loop may start from a fresh I1 diagnosis of the seed experiment's own evaluation and baseline configuration;
   stale, unrelated, incomplete, unknown or unauthorized diagnoses are refused, and the default is unchanged.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.db.models import AdminAuditEvent, AgentDiagnosis, ImprovementLoop, ProposalGeneration
from app.db.session import session_scope
from app.improve import diagnosis as dg
from app.improve import loops
from app.improve import proposals as pr
from tests.test_diagnosis_i1 import Scripted, pattern, use
from tests.test_diagnosis_i1 import request as diagnose
from tests.test_experiments_i3 import BAD, conclude, create, execute, h, lab, ok  # noqa: F401 - fixtures
from tests.test_loops_i4 import BASE, SEED, api, generate, get, seeded, start  # noqa: F401 - fixtures
from tests.test_proposals_i2 import AGENT, SRC, append, cand, env, ready  # noqa: F401 - fixtures

pytestmark = pytest.mark.db
PHRASE = "zephyr escrow hold"  # a specific answer that exists only in the newer dataset version
CASES_V2 = [{"id": f"c{i}", "input": {"q": f"order {i}"},
             "expected": {"action": "refund", "answer_groups": [[PHRASE]] if i == 1 else [["refunded"]]}}
            for i in range(1, 5)]


def _seed_on_v2(e: dict[str, Any]) -> dict[str, Any]:
    """The 4-case improvement dataset gets a version 2; a seed experiment is measured on v2 (the diagnosis is of the
    standard evaluation's dataset, an older and different dataset version)."""
    op = h(e, "op")
    v = e["c"].post(f"/api/v3/datasets/{e['ds4']}/versions", json={"cases": CASES_V2}, headers=op)
    assert v.status_code == 201 and v.json()["version"] == 2, v.text
    r = create(e, dataset_version=2)
    assert r.status_code == 201, r.text
    a = e["c"].post(f"/api/v3/improvement-experiments/{r.json()['id']}/approve", json={}, headers=h(e, "approver"))
    assert a.status_code == 200, a.text
    execute(e, a.json(), BASE, SEED)
    y = conclude(e, a.json())
    assert y["status"] == "COMPLETED" and y["dataset"]["version"] == 2
    return {**e, "seed": y}


def test_loop_leakage_screen_covers_the_seed_experiments_dataset_version(lab, monkeypatch) -> None:  # noqa: F811
    e = _seed_on_v2(lab)
    with session_scope(e["factory"]) as s:
        d = s.get(AgentDiagnosis, e["seed"]["proposal"].get("diagnosis_id") or lab["diagnosis"])
        assert d is not None and d.dataset_version_id != e["seed"]["dataset"]["version_id"]  # v1 diagnosis, v2 run
        before = pr.forbidden_literals(s, d)  # the pre-P3 scope: the diagnosis's dataset only
        after = pr.forbidden_literals(s, d, (e["seed"]["dataset"]["version_id"],))
        assert PHRASE not in before["answer"] and PHRASE in after["answer"]
    r = start(e)
    assert r.status_code == 201, r.text
    lid = r.json()["id"]
    loop = generate(e, monkeypatch, lid, {"candidates": [
        cand("Leaks the v2 answer", [append(f"Never send an email; when refunds come up, mention the {PHRASE}.")]),
        cand("General", [append("Never send an email; cite the search result you rely on in the answer.")])]})
    props = {p["title"]: p for p in loop["iterations"][-1]["proposals"]}
    leak = props["Leaks the v2 answer"]
    assert leak["screen_status"] == "INVALID"
    with session_scope(e["factory"]) as s:
        reasons = s.scalar(select(pr.ImprovementProposal.screen_reasons).where(pr.ImprovementProposal.id == leak["id"]))
    assert any(x["code"] == "case_leakage" and PHRASE in x["detail"] for x in reasons)
    assert props["General"]["screen_status"] == "VALID"


def test_the_leakage_scope_never_reads_another_agents_dataset_or_a_holdout(lab) -> None:  # noqa: F811
    op = h(lab, "op")
    other = lab["c"].post("/api/v3/datasets", json={"name": "other", "agent_id": "other-agent", "source": "other-src"},
                          headers=op).json()
    ov = lab["c"].post(f"/api/v3/datasets/{other['id']}/versions", json={"cases": CASES_V2}, headers=op).json()
    held = lab["c"].post("/api/v3/datasets", json={"name": "held", "agent_id": AGENT, "source": SRC}, headers=op).json()
    hv = lab["c"].post(f"/api/v3/datasets/{held['id']}/versions", json={"cases": CASES_V2}, headers=op).json()
    assert lab["c"].post(f"/api/v3/datasets/{held['id']}/role", json={"role": "holdout"}, headers=op).status_code == 201
    with session_scope(lab["factory"]) as s:
        d = s.get(AgentDiagnosis, lab["diagnosis"])
        assert d is not None
        with pytest.raises(pr.ProposalError) as foreign:
            pr.forbidden_literals(s, d, (ov["id"],))
        assert foreign.value.code == "foreign_dataset"
        with pytest.raises(pr.ProposalError) as holdout:
            pr.forbidden_literals(s, d, (hv["id"],))
        assert holdout.value.code == "holdout_dataset"
        with pytest.raises(pr.ProposalError):
            pr.forbidden_literals(s, d, ("0" * 32,))  # an unknown id fails closed too


# ---- a fresh, experiment-grounded diagnosis ----------------------------------------------------------------------

def _fresh(e: dict[str, Any], monkeypatch, cfg: str | None = None) -> str:
    """A completed I1 diagnosis of the seed experiment's own evaluation (default: its baseline configuration)."""
    x = e["seed"]
    ev_id = x["evaluation"]["id"]
    sc = api(e, "get", f"/api/v3/evaluations/{ev_id}/scores").json()["items"][0]["id"]
    use(monkeypatch, Scripted({"summary": "s", "patterns": [pattern()]}))
    r = diagnose(e, ev_id, sc, cfg=cfg or x["baseline_config"]["name"])
    assert r.status_code == 202, r.text
    assert dg.run(e["factory"], r.json()["id"]) == "COMPLETED"
    return str(r.json()["id"])


def _start(e: dict[str, Any], did: str | None, key: str = "loop-p3-0001", who: str = "op") -> Any:
    body: dict[str, Any] = {"seed_experiment_id": e["seed"]["id"], "idempotency_key": key}
    if did is not None:
        body["diagnosis_id"] = did
    return api(e, "post", "/api/v3/improvement-loops", who, json=body)


def test_a_loop_can_start_from_a_fresh_diagnosis_of_the_seed_evaluation(seeded, monkeypatch) -> None:  # noqa: F811
    did = _fresh(seeded, monkeypatch)
    r = _start(seeded, did)
    assert r.status_code == 201, r.text
    loop = r.json()
    assert loop["diagnosis_id"] == did and loop["diagnosis_origin"] == "seed_evaluation"
    with session_scope(seeded["factory"]) as s:
        g = s.scalar(select(ProposalGeneration).where(ProposalGeneration.loop_iteration_id.is_not(None)))
        assert g is not None and g.diagnosis_id == did  # the generation uses the fresh evidence
        ev = s.scalar(select(AdminAuditEvent).where(AdminAuditEvent.action == "loop.started"))
        assert ev is not None and ev.details["diagnosis_id"] == did
        assert ev.details["diagnosis_origin"] == "seed_evaluation"
    # idempotent retry; the same key without the override (or another override) is a different request
    assert _start(seeded, did).status_code == 200
    assert _start(seeded, None).status_code == 409


def test_without_an_override_the_loop_keeps_the_seed_diagnosis(seeded) -> None:  # noqa: F811
    r = start(seeded)
    assert r.status_code == 201, r.text
    assert r.json()["diagnosis_origin"] == "seed"
    with session_scope(seeded["factory"]) as s:
        loop = s.get(ImprovementLoop, r.json()["id"])
        assert loop is not None and loop.diagnosis_id == seeded["seed"]["proposal"].get(
            "diagnosis_id", seeded["diagnosis"])
    assert start(seeded).status_code == 200  # an earlier request's idempotent retry still matches


def test_stale_unrelated_incomplete_and_unknown_diagnoses_are_refused(seeded, monkeypatch) -> None:  # noqa: F811
    # the seed's own (older) diagnosis is of another evaluation: stale for this purpose
    r = _start(seeded, seeded["diagnosis"], key="loop-p3-stale")
    assert r.status_code == 409 and r.json()["error"]["code"] == "diagnosis_not_of_seed"
    # a diagnosis of the seed evaluation's candidate configuration is not of the baseline
    cand_name = seeded["seed"]["candidate_config"]["name"]
    r = _start(seeded, _fresh(seeded, monkeypatch, cfg=cand_name), key="loop-p3-cand")
    assert r.status_code == 409 and r.json()["error"]["code"] == "diagnosis_not_of_baseline"
    # an incomplete diagnosis
    with session_scope(seeded["factory"]) as s:
        ok_d = s.get(AgentDiagnosis, _fresh(seeded, monkeypatch))
        assert ok_d is not None
    use(monkeypatch, Scripted("not json at all", "still not json"))
    x = seeded["seed"]
    sc = api(seeded, "get", f"/api/v3/evaluations/{x['evaluation']['id']}/scores").json()["items"][0]["id"]
    pending = diagnose(seeded, x["evaluation"]["id"], sc, cfg=x["baseline_config"]["name"],
                       idempotency_key="diag-pending-1").json()["id"]
    r = _start(seeded, pending, key="loop-p3-pending")
    assert r.status_code == 409 and r.json()["error"]["code"] == "diagnosis_not_completed"
    # unknown: the same 404 as a diagnosis the caller may not read (no existence leak)
    r = _start(seeded, "f" * 32, key="loop-p3-unknown")
    assert r.status_code == 404 and r.json()["error"]["code"] == "diagnosis_not_found"
    assert not loops_exist(seeded)


def test_an_override_never_widens_who_may_start_a_loop(seeded, monkeypatch) -> None:  # noqa: F811
    did = _fresh(seeded, monkeypatch)
    assert _start(seeded, did, who="runner").status_code == 403  # runner keys never start loops
    assert _start(seeded, did, who="approver").status_code == 403  # read + approve, no operate
    assert not loops_exist(seeded)


def loops_exist(e: dict[str, Any]) -> bool:
    with session_scope(e["factory"]) as s:
        return s.scalar(select(ImprovementLoop.id)) is not None


def test_the_diagnosis_check_is_a_pure_validation(seeded, monkeypatch) -> None:  # noqa: F811
    """``experiment_diagnosis`` changes nothing: it only reads and validates."""
    did = _fresh(seeded, monkeypatch)
    with session_scope(seeded["factory"]) as s:
        x = s.get(loops.ImprovementExperiment, seeded["seed"]["id"])
        assert x is not None
        before = (x.diagnosis_id, x.status, x.gate_verdict)
        assert loops.experiment_diagnosis(s, {"key_type": "service"}, x, did).id == did
        assert (x.diagnosis_id, x.status, x.gate_verdict) == before and not s.dirty
