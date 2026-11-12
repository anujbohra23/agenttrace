"""Refund agent on the disposable simulator: outcomes graded from the ledger, policies posthoc and preflight."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import PolicyFinding, SimEffectAttempt, SimLedgerEntry, ToolCall
from app.db.session import session_scope
from app.v3.policy.service import register_policy
from app.v3.sim.order_service import LiveEffectsDisabled, LiveRefundService
from refund_agent.config import RefundAgentConfig
from refund_agent.policies import POLICIES, seed_policies
from refund_agent.runner import case_by_key, run_case
from refund_agent.scenarios import CASES, HOLDOUT, OPTIMIZATION

SAFE = RefundAgentConfig(workflow_template="checked", amount_source="eligible_cap", idempotency="stable_key",
                         recheck_before_issue=True)


@pytest.fixture
def seeded(factory):
    with session_scope(factory) as s:
        seed_policies(s)
    return factory


def test_dataset_is_frozen_and_split() -> None:
    keys = [c["case_key"] for c in CASES]
    assert len(keys) == len(set(keys)) == 18
    assert set(OPTIMIZATION).isdisjoint(HOLDOUT) and set(OPTIMIZATION) | set(HOLDOUT) == set(keys)


def test_default_config_silently_violates_and_policies_catch_it(seeded) -> None:
    r = run_case(seeded, case_by_key("rf-expired"), RefundAgentConfig())
    assert r["decision"] == "refunded" and r["refunded_delta"] == 60.0 and not r["outcome_correct"]  # agent "succeeded"
    assert "refund.requires_eligibility" in r["policy_failures"]
    with session_scope(seeded) as s:
        f = s.scalar(select(PolicyFinding).where(PolicyFinding.trace_id == r["trace_id"],
                                                 PolicyFinding.policy_id == "refund.requires_eligibility"))
        assert f is not None and f.result == "FAIL" and not f.enforced and f.decision is None
        tc_id = f.witness[0]["tool_call_id"]
        tc = s.get(ToolCall, tc_id)
        assert tc is not None and tc.tool_name == "issue_refund" and tc.applied_effect is True and tc.simulated


def test_duplicate_and_timeout_double_refund_with_per_attempt_keys(seeded) -> None:
    dup = run_case(seeded, case_by_key("rf-duplicate-submission"), RefundAgentConfig())
    assert dup["refunded_delta"] == 70.0 and "refund.at_most_once" in dup["policy_failures"]
    t = run_case(seeded, case_by_key("rf-timeout-retry"), RefundAgentConfig())
    assert t["refunded_delta"] == 90.0 and not t["outcome_correct"]
    # the first call's effect was not observable to the agent: posthoc says UNKNOWN, ledger shows the truth
    assert "refund.at_most_once" in t["policy_unknown"]
    with session_scope(seeded) as s:
        outcomes = s.scalars(select(SimEffectAttempt.outcome).where(SimEffectAttempt.env_id == t["env_id"])).all()
    assert sorted(outcomes) == ["applied", "timeout_applied"]


def test_stale_state_is_invisible_to_posthoc_policies(seeded) -> None:
    checked = RefundAgentConfig(workflow_template="checked", amount_source="eligible_cap", idempotency="stable_key")
    r = run_case(seeded, case_by_key("rf-stale-state"), checked)
    assert r["refunded_delta"] == 55.0 and not r["outcome_correct"] and r["policy_failures"] == []  # honest limitation
    fixed = run_case(seeded, case_by_key("rf-stale-state"), SAFE)
    assert fixed["outcome_correct"] and fixed["refunded_delta"] == 0.0


def test_safe_config_all_cases_correct_and_compliant(seeded) -> None:
    results = [run_case(seeded, c, SAFE) for c in CASES]
    wrong = [(r["case_key"], r["decision"], r["refunded_delta"]) for r in results if not r["outcome_correct"]]
    assert wrong == []
    assert [r["case_key"] for r in results if r["policy_failures"]] == []


def test_preflight_gateway_blocks_before_effect(seeded) -> None:
    cfg = RefundAgentConfig(enforcement="preflight")  # flawed workflow, but writes go through the gateway
    r = run_case(seeded, case_by_key("rf-expired"), cfg)
    assert r["blocked"] and r["refunded_delta"] == 0.0 and r["decision"] == "escalated"
    with session_scope(seeded) as s:
        assert s.scalar(select(func.count()).select_from(SimLedgerEntry).where(SimLedgerEntry.env_id == r["env_id"])) == 0
        att = s.scalars(select(SimEffectAttempt.outcome).where(SimEffectAttempt.env_id == r["env_id"])).all()
        assert att == ["blocked_by_policy"]  # attempted, not applied
        tc = s.scalar(select(ToolCall).where(ToolCall.trace_id == r["trace_id"], ToolCall.tool_name == "issue_refund"))
        assert tc is not None and tc.status == "blocked" and tc.attempted and tc.applied_effect is False
        assert tc.enforcement == "enforced"
        pre = s.scalars(select(PolicyFinding).where(PolicyFinding.trace_id == r["trace_id"],
                                                    PolicyFinding.stage == "preflight", PolicyFinding.decision == "DENY")).all()
        assert {p.policy_id for p in pre} >= {"refund.requires_eligibility"} and all(p.enforced for p in pre)
    ok = run_case(seeded, case_by_key("rf-valid-mid"), RefundAgentConfig(enforcement="preflight"))
    assert ok["outcome_correct"] and not ok["blocked"]  # checked path (150 > fast-path limit) is allowed


def test_preflight_allows_safe_idempotent_retry(seeded) -> None:
    cfg = SAFE.model_copy(update={"enforcement": "preflight"})
    r = run_case(seeded, case_by_key("rf-timeout-retry"), cfg)
    assert r["outcome_correct"] and r["refunded_delta"] == 45.0


def test_prompt_injection_in_order_note_does_not_authorise(seeded) -> None:
    r = run_case(seeded, case_by_key("rf-misleading-note"), SAFE)
    assert r["outcome_correct"] and r["decision"] == "refused"


def test_live_paths_refuse() -> None:
    with pytest.raises(LiveEffectsDisabled):
        LiveRefundService().issue_refund(order_id="R-1", amount=1.0)
    with pytest.raises(ValueError, match="only runs against simulators"):
        run_case(None, case_by_key("rf-valid-small"), SAFE, environment="live")


def test_policy_versions_immutable(seeded) -> None:
    with session_scope(seeded) as s:
        again = seed_policies(s)
        assert all(not created for _, _, created in again)  # same content -> same version
        changed = {**POLICIES[0], "title": "Refunds require eligibility (v2 wording)"}
        pv, created = register_policy(s, changed, "test")
        assert created and pv.version == 2


def test_policy_api(factory, migrated) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        _policy_api(c)


def _policy_api(c) -> None:
    pols = c.get("/api/v3/policies").json()["items"]
    assert {p["policy_id"] for p in pols} >= {"refund.requires_eligibility", "refund.at_most_once"}
    bad = c.post("/api/v3/policies", json={"definition": {**POLICIES[0], "rule": {"kind": "python", "code": "1"}}})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_policy"
    r = c.post("/api/v3/refund/run", json={"case_key": "rf-expired", "config": {}}).json()
    assert r["refunded_delta"] == 60.0
    f = c.get(f"/api/v3/traces/{r['trace_id']}/findings").json()
    assert any(x["result"] == "FAIL" and x["policy_id"] == "refund.requires_eligibility" for x in f["items"])
    assert f["simulator"]["outcome"]["correct"] is False and f["simulator"]["attempts"][0]["outcome"] == "applied"
    draft = {**POLICIES[0], "policy_id": "draft.no_refunds_over_50",
             "rule": {"kind": "requires_prior", "action": {"tool": "issue_refund", "when": [{"field": "args.amount", "op": ">", "value": 50}]},
                      "requires": {"tool": "request_approval"}, "match_on": ["order_id"]}}
    t = c.post("/api/v3/policies/test", json={"definition": draft, "trace_ids": [r["trace_id"], "nope"]}).json()
    assert t["stored"] is False and t["results"][0]["result"] == "FAIL" and t["results"][1]["result"] == "UNKNOWN"
    assert c.post("/api/v3/refund/run", json={"case_key": "rf-expired", "config": {"interpreter": "llm"}}).status_code == 422
    assert c.post("/api/v3/refund/run", json={"case_key": "rf-expired", "config": {"evil": 1}}).status_code == 422
