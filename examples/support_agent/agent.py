"""A small customer-support triage agent, instrumented only through agenttrace-sdk.

It is deliberately unlike the research agent: no retrieval, no LLM by default, a real tool that
can fail (unknown order ids), and deterministic routing. It shows that AgentTrace can observe an
external application without importing any AgentTrace backend code.

    classify -> (order_question) lookup_order -> draft_reply
             -> (other)          draft_reply
"""

from __future__ import annotations

import re
from typing import Any, TypedDict

from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph

ORDERS = {
    "A-1001": {"status": "shipped", "carrier": "Gullhaven Freight", "eta_days": 2},
    "A-1002": {"status": "processing", "carrier": None, "eta_days": None},
}


class Ticket(TypedDict, total=False):
    text: str
    intent: str
    order_id: str | None
    order: dict[str, Any] | None
    reply: str


@tool
def lookup_order(order_id: str) -> dict[str, Any]:
    """Look up an order by id (raises if the order does not exist)."""
    if order_id not in ORDERS:
        raise KeyError(f"order {order_id} not found")
    return ORDERS[order_id]


def classify(state: Ticket) -> Ticket:
    m = re.search(r"\b[A-Z]-\d{4}\b", state["text"])
    intent = "order_question" if m or "order" in state["text"].lower() else "other"
    return {"intent": intent, "order_id": m.group(0) if m else None}


def fetch_order(state: Ticket) -> Ticket:
    if not state.get("order_id"):
        return {"order": None}
    return {"order": lookup_order.invoke({"order_id": state["order_id"]})}


def draft_reply(state: Ticket) -> Ticket:
    o = state.get("order")
    if state["intent"] == "order_question" and o:
        reply = f"Your order {state['order_id']} is {o['status']}" + (
            f" with {o['carrier']}, arriving in about {o['eta_days']} days." if o.get("carrier") else ".")
    elif state["intent"] == "order_question":
        reply = "Could you share your order number (for example A-1001)?"
    else:
        reply = "Thanks for reaching out. A support specialist will reply shortly."
    return {"reply": reply}


def route(state: Ticket) -> str:
    return "fetch_order" if state["intent"] == "order_question" else "draft_reply"


def build() -> Any:
    g = StateGraph(Ticket)
    g.add_node("classify", classify)
    g.add_node("fetch_order", fetch_order)
    g.add_node("draft_reply", draft_reply)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", route, {"fetch_order": "fetch_order", "draft_reply": "draft_reply"})
    g.add_edge("fetch_order", "draft_reply")
    g.add_edge("draft_reply", END)
    return g.compile()
