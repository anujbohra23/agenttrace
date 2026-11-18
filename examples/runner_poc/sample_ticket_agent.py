"""SAMPLE agent for the runner POC: written against the generic Python contract. It is NOT an external agent.

It exists only to exercise write and irreversible tool modes, which the external ReAct agent cannot (its only
tool is a read-only search). It is deterministic and calls no model. Its three tools are declared with their
side effects, and the runner decides what each call does (fixture / sandbox / deny). No call ever reaches a real
ticketing or email system.

Behaviour:
* look up the customer (read). If the customer is unknown, stop without writing anything;
* create a support ticket (write). If that is denied, stop and report ``ticket_denied``;
* only when ``config["notify_customer"]`` is true, email the customer (irreversible). A denied email is
  reported in the output as ``notification: "denied"``.
"""

from __future__ import annotations

from typing import Any

from runner_poc.contract import ToolDecl
from runner_poc.interface import AgentOutput, Entrypoint
from runner_poc.tools import ToolDenied, ToolSet

CONFIG_KEYS = frozenset({"notify_customer"})


def run(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        raise ValueError(f"unsupported sample_ticket_agent config key(s): {sorted(unknown)}")
    customer = tools.call("lookup_customer", email=input["email"])
    if not customer.get("found"):
        return AgentOutput(output={"status": "unknown_customer"})
    try:
        ticket = tools.call("create_ticket", customer_id=customer["id"], subject=input["subject"])
    except ToolDenied:
        return AgentOutput(output={"status": "ticket_denied"})
    out: dict[str, Any] = {"status": "ticket_created", "ticket_id": ticket["id"]}
    if config.get("notify_customer"):
        try:
            tools.call("send_email", to=input["email"], subject=f"Ticket {ticket['id']}: {input['subject']}")
            out["notification"] = "sent"
        except ToolDenied:
            out["notification"] = "denied"
    return AgentOutput(output=out)


ENTRYPOINT = Entrypoint(
    name="sample_ticket_agent", agent_id="runner_poc_sample_agent",
    display_name="Runner POC sample ticket agent (sample, not an external agent)",
    tools=(ToolDecl(name="lookup_customer", effect="read"), ToolDecl(name="create_ticket", effect="write"),
           ToolDecl(name="send_email", effect="irreversible")),
    instrumentation="runner", fn=run,
)
