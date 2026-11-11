"""Run the support agent on a few tickets and send traces to AgentTrace.

    PYTHONPATH=sdk:examples .venv/bin/python -m support_agent.run [--endpoint http://127.0.0.1:8000]
"""

from __future__ import annotations

import argparse

from agenttrace_sdk import AgentTraceClient, instrument_langgraph

from support_agent.agent import build

TICKETS = [
    "Where is my order A-1001?",
    "Hi, my order A-1002 hasn't arrived yet.",
    "Can you check order Z-9999 for me? My email is jane@example.com",  # unknown order: tool error
    "Do you sell gift cards?",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    client = AgentTraceClient(endpoint=args.endpoint, project="support_agent", agent_version="0.1.0")
    app = instrument_langgraph(build(), client=client)
    for t in TICKETS:
        try:
            out = app.invoke({"text": t})
            print(f"OK    {t!r} -> {out['reply']}")
        except KeyError as exc:  # the agent's own exception, unchanged by instrumentation
            print(f"ERROR {t!r} -> {exc}")
    report = client.flush()
    print(f"delivery: {report.batches_sent} batches sent, {report.batches_failed} failed, "
          f"{report.spans_accepted} spans accepted" + (f", errors: {report.errors}" if report.errors else ""))


if __name__ == "__main__":
    main()
