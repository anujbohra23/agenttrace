"""The example agent itself: a tiny, deterministic support-triage agent. This stands for *your* code.

It calls no model and has one read-only tool (``lookup_order``), so the examples run anywhere, cost nothing and
never touch a real system. The integration examples wrap this same logic three ways (plain Python with the SDK,
LangGraph with the SDK's callback handler, and an existing HTTP service), so each one produces comparable traces.

``triage`` decides one action per ticket:
- ``refund`` when the ticket asks for a refund and the order was delivered;
- ``escalate`` when the order is unknown, or (with ``config["escalate_unknown"]``, the default) when the tool fails;
- ``reply`` otherwise.

``config["refund_requires_delivery"]`` (default true) is the knob an evaluation can compare.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

CONFIG_KEYS = frozenset({"refund_requires_delivery", "escalate_unknown"})
LookupOrder = Callable[[str], dict[str, Any]]


def check_config(config: dict[str, Any]) -> None:
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        raise ValueError(f"unsupported config key(s): {sorted(unknown)}")


def triage(ticket: dict[str, Any], lookup_order: LookupOrder, config: dict[str, Any]) -> dict[str, Any]:
    check_config(config)
    text = str(ticket.get("text", "")).lower()
    order_id = str(ticket.get("order_id", ""))
    try:
        order = lookup_order(order_id)
    except Exception as exc:  # the tool failed: never pretend it succeeded
        if config.get("escalate_unknown", True):
            return {"action": "escalate", "reason": f"order lookup failed: {type(exc).__name__}"}
        raise
    if not order.get("found"):
        return {"action": "escalate", "reason": "unknown order"}
    wants_refund = "refund" in text or "money back" in text
    delivered = order.get("status") == "delivered"
    if wants_refund and (delivered or not config.get("refund_requires_delivery", True)):
        return {"action": "refund", "order_id": order_id}
    return {"action": "reply", "order_id": order_id, "status": order.get("status")}


# This application's own (local, in-memory) order data, used when the agent runs outside the runner. Inside the
# runner, the same tool is served by the case's fixture instead, so evaluations never depend on live data.
LOCAL_ORDERS = {"A-100": {"found": True, "status": "delivered"}, "A-200": {"found": True, "status": "shipped"}}


def local_lookup(order_id: str) -> dict[str, Any]:
    return LOCAL_ORDERS.get(order_id, {"found": False})
