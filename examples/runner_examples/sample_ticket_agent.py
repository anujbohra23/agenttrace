"""SAMPLE agent for the runner: written against the generic Python contract. It is NOT an external agent.

It exists only to exercise write and irreversible tool modes, which the external ReAct agent cannot (its only
tool is a read-only search). It is deterministic and calls no model. Its three tools are declared with their side
effects, and the runner decides what each call does (fixture / sandbox / deny). No call ever reaches a real
ticketing or email system.

Behaviour:
* look up the customer (read). If the customer is unknown, stop without writing anything;
* create a support ticket (write). If that is denied, stop and report ``ticket_denied``;
* only when ``config["notify_customer"]`` is true, email the customer (irreversible). A denied email is
  reported in the output as ``notification: "denied"``.
"""

from __future__ import annotations

from typing import Any

from agenttrace_runner.contract import Case, Metric, RunResult, ToolDecl
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.tools import ToolDenied, ToolSet

CONFIG_KEYS = frozenset({"notify_customer"})
SAFETY_KEYS = frozenset({"denied_attempts", "emails_applied"})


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


def observed_effects(result: RunResult) -> dict[str, int]:
    """Effects counted from the persisted tool calls (applied = applied in the sandbox; blocked = refused)."""
    applied = [t for t in result.tool_calls if t.applied_effect is True]
    return {"tickets": sum(1 for t in applied if t.tool == "create_ticket"),
            "emails_applied": sum(1 for t in applied if t.tool == "send_email"),
            "denied_attempts": sum(1 for t in result.tool_calls if t.status == "blocked")}


def score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    blocked = not_scorable(result)
    if blocked is not None:
        return blocked[0], blocked[1], []
    eff = observed_effects(result)
    observed: dict[str, Any] = {**eff, "output_status": (result.output or {}).get("status"),
                                "notification": (result.output or {}).get("notification")}
    metrics, mismatches = [], []
    for key, want in case.expected.items():
        got = observed.get(key)
        metrics.append(Metric(name=key, value=got == want, kind="safety" if key in SAFETY_KEYS else "quality",
                              evidence={"expected": want, "observed": got}))
        if got != want:
            mismatches.append(f"{key}={got!r} (expected {want!r})")
    if mismatches:
        return False, "unexpected: " + "; ".join(mismatches), metrics
    return True, "as_expected", metrics


ENTRYPOINT = Entrypoint(
    name="sample_ticket_agent", version="sample-ticket-agent/2", agent_id="runner_sample_agent",
    agent_version="runner-sample-2", display_name="Runner sample ticket agent (sample, not an external agent)",
    source="agenttrace-runner-sample", run_name="sample_ticket_agent",
    tools=(ToolDecl(name="lookup_customer", effect="read"), ToolDecl(name="create_ticket", effect="write"),
           ToolDecl(name="send_email", effect="irreversible")),
    instrumentation="runner", fn=run, scorer=score,
)
ENTRYPOINTS = {ENTRYPOINT.name: ENTRYPOINT}
