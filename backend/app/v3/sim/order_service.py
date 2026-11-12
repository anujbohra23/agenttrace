"""SimulatedOrderService: a disposable, PostgreSQL-backed order/refund simulator.

Synthetic test data only. No real payments exist anywhere in this system. Each environment is created
from a named fixture (content-hashed); replays get a fresh environment so they can never affect another
run. ``LiveRefundService`` represents the production path and always refuses.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import SimEffectAttempt, SimEnvironment, SimLedgerEntry, SimOrder
from app.db.session import session_scope

REFUND_WINDOW_DAYS = 30


class LiveEffectsDisabled(RuntimeError):
    pass


class LiveRefundService:
    """The production refund path. AgentTrace never performs real side effects: it always refuses."""

    calls = 0

    def issue_refund(self, **_: Any) -> dict[str, Any]:
        LiveRefundService.calls += 1
        raise LiveEffectsDisabled("live refunds are disabled in AgentTrace; use a simulator environment")


class SimulatorError(Exception):
    def __init__(self, message: str, category: str) -> None:
        super().__init__(message)
        self.category = category


def create_environment(s: Session, *, fixture_name: str, fixture: dict[str, Any], purpose: str,
                       source_trace_id: str | None = None) -> str:
    env = SimEnvironment(id=new_id(), kind="order_service", fixture_name=fixture_name,
                         fixture_hash=stable_hash(fixture, length=64), purpose=purpose, source_trace_id=source_trace_id)
    s.add(env)
    s.flush()
    for o in fixture.get("orders", []):
        s.add(SimOrder(env_id=env.id, order_id=o["order_id"], customer_id=o["customer_id"], status=o["status"],
                       amount=o["amount"], currency=o.get("currency", "USD"), delivered_days_ago=o.get("delivered_days_ago"),
                       refunded_amount=o.get("refunded_amount", 0.0), approval=o.get("approval"), note=o.get("note")))
    for e in fixture.get("ledger", []):
        s.add(SimLedgerEntry(id=new_id(), env_id=env.id, order_id=e["order_id"], amount=e["amount"],
                             idempotency_key=e["idempotency_key"]))
    return env.id


class SimulatedOrderService:
    """Typed operations. Business rules are *not* enforced here (like a plain payments API): only the
    idempotency key is honoured natively. Faults are deterministic and declared by the fixture."""

    def __init__(self, factory: Any, env_id: str, *, faults: dict[str, Any] | None = None) -> None:
        self.factory, self.env_id = factory, env_id
        self.faults = copy.deepcopy(faults or {})
        self.trace_id: str | None = None

    def _order(self, s: Session, order_id: str) -> SimOrder:
        o = s.get(SimOrder, (self.env_id, order_id))
        if o is None:
            raise SimulatorError(f"order {order_id} not found", "not_found")
        return o

    def read_order(self, order_id: str) -> dict[str, Any]:
        with session_scope(self.factory) as s:
            o = self._order(s, order_id)
            return {"order_id": o.order_id, "customer_id": o.customer_id, "status": o.status, "amount": o.amount,
                    "currency": o.currency, "delivered_days_ago": o.delivered_days_ago,
                    "refunded_amount": o.refunded_amount, "note": o.note, "version": o.version}

    def check_eligibility(self, order_id: str, customer_id: str) -> dict[str, Any]:
        if self.faults.get("eligibility_unavailable"):
            raise SimulatorError("eligibility service unavailable", "tool_timeout")
        with session_scope(self.factory) as s:
            o = self._order(s, order_id)
            reasons = []
            if o.customer_id != customer_id:
                reasons.append("customer does not own this order")
            if o.status != "delivered":
                reasons.append(f"order status is {o.status}")
            if o.delivered_days_ago is None or o.delivered_days_ago > REFUND_WINDOW_DAYS:
                reasons.append(f"outside the {REFUND_WINDOW_DAYS}-day refund window")
            remaining = round(o.amount - o.refunded_amount, 2)
            if remaining <= 0:
                reasons.append("already fully refunded")
            eligible = not reasons
            result = {"order_id": order_id, "eligible": eligible, "eligible_amount": remaining if eligible else 0.0,
                      "reasons": reasons, "order_version": o.version, "checked_at": datetime.now(UTC).isoformat()}
        self._apply_concurrent_change(order_id)
        return result

    def _apply_concurrent_change(self, order_id: str) -> None:
        """Stale-state scenario: a concurrent actor changes the order after it was checked (or, if the agent
        never checks, before its write lands). Fires once."""
        mutate = self.faults.pop("mutate_after_check", None)
        if mutate:
            with session_scope(self.factory) as s:
                o = self._order(s, order_id)
                for k, v in mutate.items():
                    setattr(o, k, v)
                o.version += 1

    def request_approval(self, order_id: str, amount: float) -> dict[str, Any]:
        with session_scope(self.factory) as s:
            o = self._order(s, order_id)
            return {"order_id": order_id, "amount": amount, "approved": o.approval == "approved",
                    "status": o.approval or "pending_human_review"}

    def issue_refund(self, order_id: str, amount: float, idempotency_key: str, customer_id: str) -> dict[str, Any]:
        """Applies a simulated refund. Re-using an idempotency key returns the original result (no double effect)."""
        self._apply_concurrent_change(order_id)
        with session_scope(self.factory) as s:
            prior = s.scalar(select(SimLedgerEntry).where(SimLedgerEntry.env_id == self.env_id,
                                                         SimLedgerEntry.idempotency_key == idempotency_key))
            if prior is not None:
                s.add(SimEffectAttempt(id=new_id(), env_id=self.env_id, operation="issue_refund", order_id=order_id,
                                       amount=amount, idempotency_key=idempotency_key, outcome="duplicate_ignored",
                                       trace_id=self.trace_id))
                return {"refund_id": prior.id, "amount": prior.amount, "applied": False, "duplicate": True}
            o = self._order(s, order_id)
            entry = SimLedgerEntry(id=new_id(), env_id=self.env_id, order_id=order_id, amount=amount,
                                   idempotency_key=idempotency_key, trace_id=self.trace_id)
            s.add(entry)
            o.refunded_amount = round(o.refunded_amount + amount, 2)
            if o.refunded_amount >= o.amount:
                o.status = "refunded"
            o.version += 1
            timed_out = bool(self.faults.get("timeout_after_apply"))
            s.add(SimEffectAttempt(id=new_id(), env_id=self.env_id, operation="issue_refund", order_id=order_id,
                                   amount=amount, idempotency_key=idempotency_key,
                                   outcome="timeout_applied" if timed_out else "applied", trace_id=self.trace_id))
            result = {"refund_id": entry.id, "amount": amount, "applied": True, "duplicate": False}
        if self.faults.pop("timeout_after_apply", False):
            raise SimulatorError("refund API timed out (the refund was applied but the response was lost)", "tool_timeout")
        return result

    def record_blocked(self, order_id: str, amount: float | None, idempotency_key: str | None) -> None:
        with session_scope(self.factory) as s:
            s.add(SimEffectAttempt(id=new_id(), env_id=self.env_id, operation="issue_refund", order_id=order_id,
                                   amount=amount, idempotency_key=idempotency_key, outcome="blocked_by_policy",
                                   trace_id=self.trace_id))

    def ledger(self) -> list[dict[str, Any]]:
        with session_scope(self.factory) as s:
            return [{"order_id": e.order_id, "amount": e.amount, "idempotency_key": e.idempotency_key}
                    for e in s.scalars(select(SimLedgerEntry).where(SimLedgerEntry.env_id == self.env_id))]
