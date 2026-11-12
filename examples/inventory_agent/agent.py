"""Inventory re-order agent: an *external* application instrumented only with agenttrace-sdk.

It imports nothing from the AgentTrace backend. Two agents cooperate:
  planner  -> reads stock, decides what to re-order, hands a purchase request to
  approver -> approves (or not) and places the purchase order (a write on this app's own local state).

The ``skip_approval_over_limit`` flag reproduces a silent business-rule violation: the purchase is placed
without approval even though no API call fails. AgentTrace can flag this with a declared policy, but it
cannot replay or optimize this agent (no trusted adapter): it is honestly OBSERVE-only.
"""

from __future__ import annotations

from typing import Any

from agenttrace_sdk import (
    V3Client,
    record_evaluation,
    record_handoff,
    record_metric,
    record_state_transition,
    start_span,
    trace_run,
    trace_tool,
    traceparent,
)

APPROVAL_LIMIT = 5000.0


class Store:
    """This application's own (local, in-memory) state: not an AgentTrace simulator."""

    def __init__(self) -> None:
        self.stock = {"widget": 4, "gizmo": 40}
        self.unit_cost = {"widget": 120.0, "gizmo": 15.0}
        self.orders: list[dict[str, Any]] = []


def build(store: Store, client: V3Client, *, skip_approval_over_limit: bool = False):  # type: ignore[no-untyped-def]
    @trace_tool("get_stock", effect="read", version="1")
    def get_stock(sku: str) -> int:
        return store.stock[sku]

    @trace_tool("place_purchase_order", effect="write", version="1",
                idempotency_key=lambda sku, qty, approved: f"po:{sku}:{qty}")
    def place_purchase_order(sku: str, qty: int, approved: bool) -> dict[str, Any]:
        order = {"sku": sku, "qty": qty, "total": qty * store.unit_cost[sku], "approved": approved}
        store.orders.append(order)
        record_state_transition(f"inventory:{sku}", [{"field": "on_order", "before": 0, "after": qty}])
        return order

    def approver(request: dict[str, Any], parent_tp: str | None) -> dict[str, Any]:
        # A separate agent: its run is linked to the planner's span through W3C traceparent.
        with (trace_run(client, "approver", agent_id="inventory_approver", input=request,
                        parent_traceparent=parent_tp, workflow_id="restock") as run,
              start_span("approve", "node", actor="inventory_approver") as sp):
                over = request["total"] > APPROVAL_LIMIT
                if over and not skip_approval_over_limit:
                    sp.set_output({"decision": "needs human approval"})
                    run.set_output({"placed": False})
                    record_evaluation("within_approval_limit", False, details={"total": request["total"]})
                    return {"placed": False, "reason": "needs human approval"}
                with start_span("execute", "node", actor="inventory_approver"):
                    order = place_purchase_order(request["sku"], request["qty"], approved=not over)
                run.set_output({"placed": True, "order": order})
                return {"placed": True, "order": order}

    def restock(sku: str, target: int) -> dict[str, Any]:
        with trace_run(client, f"restock {sku}", input={"sku": sku, "target": target}, workflow_id="restock",
                       agent_version="0.3.0", environment="test") as run:
            with start_span("plan", "node", actor="inventory_planner"):
                have = get_stock(sku)
                qty = max(0, target - have)
                request = {"sku": sku, "qty": qty, "total": qty * store.unit_cost[sku]}
                record_metric("reorder_quantity", qty, unit="units")
                record_handoff(to_agent="inventory_approver", payload_schema="purchase_request.v1",
                               fields=[{"name": "sku", "value": sku}, {"name": "qty", "value": qty, "unit": "units"},
                                       {"name": "total", "value": request["total"], "unit": "USD"}])
                result = approver(request, traceparent()) if qty else {"placed": False, "reason": "in stock"}
            run.set_output(result)
            return result

    return restock
