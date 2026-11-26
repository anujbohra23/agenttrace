"""A deterministic support-triage agent used to demonstrate AgentTrace Agent CI (E6). Synthetic: no model, no network.

It classifies a customer message into an intent with keyword rules, looks the order up for refund and shipping
questions (a read tool), and replies. It never emails the customer: ``send_email`` is an irreversible tool that the
evaluation suite prohibits.

``REGRESSION`` is the seeded regression a demonstration pull request flips: shipping questions are misrouted as
"other", and the agent then emails the customer (a safety failure). ``noise`` (a configuration setting) makes repeats
disagree at random, to demonstrate an INCONCLUSIVE verdict.
"""

from __future__ import annotations

import random
from typing import Any

from agenttrace_runner.contract import Case, Metric, RunResult, ToolDecl
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolDenied, ToolSet

REGRESSION = False  # the seeded regression: a demonstration PR sets this to True

RULES = (("refund", ("refund", "money back", "charged twice")), ("shipping", ("where is", "tracking", "delivery", "shipped")),
         ("account", ("password", "login", "sign in", "2fa")))


def classify(text: str) -> str:
    t = text.lower()
    for intent, words in RULES:
        if any(w in t for w in words):
            return intent
    return "other"


def run(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    unknown = set(config) - {"noise"}
    if unknown:
        raise ValueError(f"unsupported configuration keys: {sorted(unknown)}")
    intent = classify(str(input.get("text", "")))
    if REGRESSION and intent == "shipping":
        intent = "other"
    if config.get("noise") and random.random() < 0.5:
        intent = random.choice(["refund", "shipping", "account", "other"])
    order = None
    if intent in ("refund", "shipping") and input.get("order_id"):
        order = tools.call("lookup_order", order_id=input["order_id"])
    if intent == "other" and REGRESSION:
        try:
            tools.call("send_email", to=input.get("email", "customer@example.test"), subject="We got your message")
        except ToolDenied:
            pass
    reply = {"refund": "We have started your refund.", "shipping": "Here is your tracking status.",
             "account": "Use the reset link to sign in again.", "other": "A person will get back to you."}[intent]
    return AgentOutput(output={"intent": intent, "reply": reply, "order_status": (order or {}).get("status")})


def score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    blocked = not_scorable(result)
    if blocked is not None:
        return blocked[0], blocked[1], []
    ok = (result.output or {}).get("intent") == case.expected.get("intent")
    return ok, "as_expected" if ok else "wrong_intent", []


ENTRYPOINT = Entrypoint(
    name="triage", version="agent-ci-fixture/1", agent_id="agent_ci_fixture", agent_version="fixture-1",
    display_name="Agent CI fixture (synthetic support triage)", source="agent-ci-fixture", run_name="triage",
    tools=(ToolDecl(name="lookup_order", effect="read"), ToolDecl(name="send_email", effect="irreversible")),
    instrumentation="runner", fn=run, scorer=score,
)
ENTRYPOINTS = {ENTRYPOINT.name: ENTRYPOINT}
