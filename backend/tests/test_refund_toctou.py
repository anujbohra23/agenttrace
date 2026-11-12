"""Transaction-time revalidation, idempotency and concurrency in the refund simulator and agent."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import select

from app.db.models import SimEffectAttempt, SimLedgerEntry, ToolCall
from app.db.session import session_scope
from app.v3.sim.order_service import SimulatedOrderService, SimulatorError, create_environment
from refund_agent.config import RefundAgentConfig
from refund_agent.policies import seed_policies
from refund_agent.runner import case_by_key, run_case

ORDER = {"order_id": "R-1", "customer_id": "C-1", "status": "delivered", "amount": 100.0, "delivered_days_ago": 3}


def env(factory, **over) -> str:
    with session_scope(factory) as s:
        return create_environment(s, fixture_name="t", fixture={"orders": [{**ORDER, **over}]}, purpose="test")


def ledger(factory, env_id: str) -> list[SimLedgerEntry]:
    with session_scope(factory) as s:
        rows = list(s.scalars(select(SimLedgerEntry).where(SimLedgerEntry.env_id == env_id)))
        s.expunge_all()
        return rows


def attempts(factory, env_id: str) -> list[str]:
    with session_scope(factory) as s:
        return sorted(s.scalars(select(SimEffectAttempt.outcome).where(SimEffectAttempt.env_id == env_id)))


def test_conditional_write_applies_when_unchanged(factory) -> None:
    e = env(factory)
    svc = SimulatedOrderService(factory, e)
    v = svc.read_order("R-1")["version"]
    r = svc.issue_refund("R-1", 40.0, "k1", "C-1", expected_version=v)
    assert r["applied"] and r["order_version"] == v + 1
    assert [x.amount for x in ledger(factory, e)] == [40.0]


@pytest.mark.parametrize("over,amount,reason", [
    ({"status": "cancelled"}, 10.0, "status is cancelled"),
    ({"delivered_days_ago": 75}, 10.0, "refund window"),
    ({"customer_id": "C-9"}, 10.0, "does not own"),
    ({"refunded_amount": 95.0}, 10.0, "exceeds refundable remainder"),
])
def test_conditional_write_revalidates_eligibility_at_write_time(factory, over, amount, reason) -> None:
    e = env(factory, **over)
    svc = SimulatedOrderService(factory, e)
    with pytest.raises(SimulatorError, match=reason) as exc:
        svc.issue_refund("R-1", amount, "k", "C-1", expected_version=1)
    assert exc.value.category == "precondition_failed"
    assert ledger(factory, e) == [] and attempts(factory, e) == ["precondition_failed"]


def test_stale_version_is_refused(factory) -> None:
    e = env(factory)
    svc2 = SimulatedOrderService(factory, e, faults={"mutate_after_check": {"status": "cancelled"}})
    chk = svc2.check_eligibility("R-1", "C-1")  # eligible, then a concurrent actor cancels the order
    assert chk["eligible"]
    with pytest.raises(SimulatorError, match="changed since it was checked"):
        svc2.issue_refund("R-1", 40.0, "k", "C-1", expected_version=chk["order_version"])
    assert ledger(factory, e) == []


def test_unconditional_write_keeps_v1_benchmark_semantics(factory) -> None:
    e = env(factory, status="cancelled")
    r = SimulatedOrderService(factory, e).issue_refund("R-1", 10.0, "k", "C-1")  # plain payments API: applies
    assert r["applied"]


def _race(n: int, fn) -> list[object]:
    out: list[object] = [None] * n
    barrier = threading.Barrier(n)

    def run(i: int) -> None:
        barrier.wait()
        try:
            out[i] = fn(i)
        except Exception as exc:
            out[i] = exc

    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    return out


def test_concurrent_duplicate_key_applies_once(factory) -> None:
    e = env(factory)
    res = _race(8, lambda i: SimulatedOrderService(factory, e).issue_refund("R-1", 40.0, "same-key", "C-1"))
    assert all(isinstance(r, dict) for r in res), res
    assert sum(1 for r in res if r["applied"]) == 1  # type: ignore[index]
    assert len(ledger(factory, e)) == 1


def test_concurrent_conditional_writes_only_one_wins(factory) -> None:
    e = env(factory)
    res = _race(8, lambda i: SimulatedOrderService(factory, e).issue_refund("R-1", 40.0, f"k{i}", "C-1", expected_version=1))
    applied = [r for r in res if isinstance(r, dict) and r["applied"]]
    refused = [r for r in res if isinstance(r, SimulatorError) and r.category == "precondition_failed"]
    assert len(applied) == 1 and len(refused) == 7
    assert [x.amount for x in ledger(factory, e)] == [40.0]


def test_concurrent_unconditional_writes_show_the_hazard(factory) -> None:
    """Documents why conditional writes exist: distinct keys without a precondition all apply."""
    e = env(factory)
    _race(4, lambda i: SimulatedOrderService(factory, e).issue_refund("R-1", 40.0, f"k{i}", "C-1"))
    assert len(ledger(factory, e)) == 4  # 160 refunded on a 100 order


# ---- agent level ---------------------------------------------------------------------------------------

COND = RefundAgentConfig(conditional_write=True)  # flawed fast-path workflow + guarded writes


@pytest.fixture
def seeded(factory):
    with session_scope(factory) as s:
        seed_policies(s)
    return factory


@pytest.mark.parametrize("key,decision,delta", [
    ("rf-valid-small", "refunded", 40.0),          # valid refund still goes through
    ("rf-expired", "refused", 0.0),                # invalid: refused at write time
    ("rf-wrong-customer", "refused", 0.0),
    ("rf-cancelled", "refused", 0.0),
    ("rf-duplicate-submission", "refunded", 35.0),  # second submission refused, not doubled
    ("rf-timeout-retry", "refunded", 45.0),         # retry after lost response reconciles instead of doubling
    ("rf-stale-state", "refused", 0.0),             # concurrent cancellation caught at write time
])
def test_agent_with_conditional_writes(seeded, key, decision, delta) -> None:
    r = run_case(seeded, case_by_key(key), COND)
    assert (r["decision"], r["refunded_delta"]) == (decision, delta), r
    assert r["outcome_correct"]


def test_refused_write_is_recorded_as_not_applied_but_still_a_process_violation(seeded) -> None:
    r = run_case(seeded, case_by_key("rf-expired"), COND)
    with session_scope(seeded) as s:
        tc = s.scalar(select(ToolCall).where(ToolCall.trace_id == r["trace_id"], ToolCall.tool_name == "issue_refund"))
        assert tc is not None and tc.applied_effect is False and tc.error_category == "precondition_failed"
    assert "refund.requires_eligibility" in r["policy_failures"]  # attempted without a check: still reported


def test_unknown_effect_after_timeout_without_retry(seeded) -> None:
    r = run_case(seeded, case_by_key("rf-timeout-retry"), RefundAgentConfig(max_retries=0))
    assert r["decision"] == "escalated" and r["refunded_delta"] == 45.0  # money moved, agent could not tell
    with session_scope(seeded) as s:
        tc = s.scalar(select(ToolCall).where(ToolCall.trace_id == r["trace_id"], ToolCall.tool_name == "issue_refund"))
        assert tc is not None and tc.applied_effect is None  # unknown, never guessed


def test_concurrent_agent_requests_on_one_order(seeded) -> None:
    case = case_by_key("rf-valid-mid")  # $150, checked path
    with session_scope(seeded) as s:
        e = create_environment(s, fixture_name="race", fixture=case["fixture"], purpose="test")
    for cfg, expected_entries in ((RefundAgentConfig(idempotency="stable_key"), 1),
                                  (RefundAgentConfig(conditional_write=True), 1)):
        with session_scope(seeded) as s:
            for row in s.scalars(select(SimLedgerEntry).where(SimLedgerEntry.env_id == e)):
                s.delete(row)
            from app.db.models import SimOrder

            o = s.get(SimOrder, (e, "R-1018"))
            o.refunded_amount, o.status, o.version = 0.0, "delivered", o.version + 1
        res = _race(4, lambda i, cfg=cfg: run_case(seeded, case, cfg, env_id=e))
        assert all(isinstance(r, dict) for r in res), res
        assert len(ledger(seeded, e)) == expected_entries, cfg
