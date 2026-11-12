"""Multi-agent workflow: provenance across handoffs, earliest-corruption localization, incidents."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import Handoff, Incident, Span
from app.db.session import session_scope
from finance_workflow.cases import all_cases
from finance_workflow.config import FinanceWorkflowConfig
from finance_workflow.runner import case_by_key, run_case

SAFE = FinanceWorkflowConfig(period_match="strict", unit_mode="attach", prefer_latest_source=True,
                             unit_handling="normalize", abstain_on_missing_units=True)
BASE = [c for c in all_cases() if not c["inject"] and c["expect_root"] is None and "injected" not in c["tags"]]
INJ = [c for c in all_cases() if "injected" in c["tags"]]


def test_dataset_frozen() -> None:
    keys = [c["case_key"] for c in all_cases()]
    assert len(keys) == len(set(keys)) == 15


def test_safe_config_correct_and_clean(factory) -> None:
    for c in BASE:
        r = run_case(factory, c, SAFE)
        assert r["correct"], (c["case_key"], r["output"])
        assert r["localization"]["status"] in ("clean", "no_handoffs"), (c["case_key"], r["localization"]["root"])


def test_spans_carry_actor_and_handoffs_link_spans(factory) -> None:
    r = run_case(factory, case_by_key("fw-larkspur"), SAFE)
    with session_scope(factory) as s:
        actors = {sp.actor for sp in s.scalars(select(Span).where(Span.trace_id == r["trace_id"]))}
        hs = list(s.scalars(select(Handoff).where(Handoff.trace_id == r["trace_id"])))
    assert {"fin_researcher", "fin_analyst", "fin_writer"} <= actors
    assert [h.payload_schema for h in sorted(hs, key=lambda h: h.sent_at)] == ["revenue_figures.v1", "growth.v1", "report.v1"]
    assert all(h.from_span_id for h in hs)


@pytest.mark.parametrize("case", INJ, ids=lambda c: c["case_key"])
def test_injected_corruption_localized_to_earliest_agent(factory, case) -> None:
    r = run_case(factory, case, SAFE)
    loc = r["localization"]
    if case["expect_root"] is None:
        assert loc["status"] == "clean" and r["correct"]
        return
    assert loc["status"] in ("corruption_found", "unverifiable")
    assert loc["root"]["agent"] == case["expect_root"]["agent"], loc["root"]
    assert loc["root"]["field"] == case["expect_root"]["field"], loc["root"]
    # downstream edges of a researcher corruption are symptoms, not causes
    if case["expect_root"]["agent"] == "fin_researcher" and loc["status"] == "corruption_found":
        assert [e["status"] for e in loc["chain"][1:]] == ["propagated", "propagated"]
    with session_scope(factory) as s:
        inc = s.scalar(select(Incident).where(Incident.trace_id == r["trace_id"]))
        assert inc is not None and inc.basis == "deterministic_lineage" and inc.agent_id == case["expect_root"]["agent"]


def test_localizer_does_not_read_injection_spec(factory, monkeypatch) -> None:
    """Strip the synthetic-fault label after the run: localization must be identical."""
    from app.v3 import causal

    r = run_case(factory, case_by_key("fw-inj-sign"), SAFE)
    with session_scope(factory) as s:
        from app.db.models import Trace

        tr = s.get(Trace, r["trace_id"])
        tr.synthetic_fault = None
        tr.attributes = {k: v for k, v in tr.attributes.items() if k not in ("case_key", "localization")}
    with session_scope(factory) as s:
        again = causal.localize(s, r["trace_id"])
    assert again["root"]["agent"] == "fin_analyst" and again["root"]["field"] == "growth_pct"


def test_default_config_natural_failures_are_attributed(factory) -> None:
    d = FinanceWorkflowConfig()
    k = run_case(factory, case_by_key("fw-kestrel"), d)  # loose period match picks the Q3 line
    assert not k["correct"] and k["localization"]["root"]["agent"] == "fin_researcher"
    assert "period mismatch" in k["localization"]["root"]["reason"]
    t = run_case(factory, case_by_key("fw-tamsin"), FinanceWorkflowConfig(period_match="strict", unit_mode="attach"))
    assert not t["correct"] and "superseded" in t["localization"]["root"]["reason"]
    o = run_case(factory, case_by_key("fw-orrin"), FinanceWorkflowConfig(period_match="strict", unit_mode="attach"))
    # figures are faithful to sources, but the analyst ignored differing units
    assert not o["correct"] and o["localization"]["root"]["agent"] == "fin_analyst"
    a = run_case(factory, case_by_key("fw-unknown-co"), d)
    assert a["correct"] and a["output"]["abstained"]


def test_incident_and_workflow_api(migrated) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.post("/api/v3/workflow/run", json={"case_key": "fw-kestrel", "config": {}}).json()
        assert not r["correct"] and r["localization"]["root"]["agent"] == "fin_researcher"
        assert "finance.figures_have_units" in r["policy_failures"]
        loc = c.get(f"/api/v3/traces/{r['trace_id']}/localization").json()
        assert loc["basis"] == "deterministic_lineage" and len(loc["chain"]) == 3
        inc = c.get("/api/v3/incidents?status=open").json()["items"]
        mine = [i for i in inc if i["trace_id"] == r["trace_id"]]
        assert mine and mine[0]["kind"] == "handoff_corruption"
        ack = c.post(f"/api/v3/incidents/{mine[0]['id']}/status", json={"status": "acknowledged"}).json()
        assert ack["status"] == "acknowledged"
        assert c.post(f"/api/v3/incidents/{mine[0]['id']}/status", json={"status": "deleted"}).status_code == 422
        assert c.post("/api/v3/workflow/run", json={"case_key": "fw-x", "config": {}}).status_code == 404
        # a refund critical violation opens a policy incident too
        rr = c.post("/api/v3/refund/run", json={"case_key": "rf-expired", "config": {}}).json()
        pol = [i for i in c.get("/api/v3/incidents?kind=policy_violation").json()["items"] if i["trace_id"] == rr["trace_id"]]
        assert pol and pol[0]["basis"] == "policy_rule" and pol[0]["root_cause"]["span_id"]
