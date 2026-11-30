"""Send real traces from either agent, outside the runner (as the agent would in production):

    PYTHONPATH=sdk:examples python -m real_agents.send_traces rag --question "How long are deleted objects recoverable?" \\
        --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/rag-sdk.key
    PYTHONPATH=sdk:examples python -m real_agents.send_traces research --question "..." --api-key-file ...

Agent A is traced with ``trace_run`` and one span per stage (retrieve, context, generate). Agent B is traced with
``LangGraphV3Handler`` (graph nodes, model calls, transitions), and each tool call with ``tool_action``. The local
tools are the agent's own: the knowledge base, with no fixtures. Exit status 1 if a run failed or telemetry was not
fully delivered.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from agenttrace_sdk import V3Client, start_span, tool_action, trace_run

from onboarding.common import read_key
from real_agents import llm, rag, research
from real_agents.runner_entrypoints import RAG_AGENT, RAG_SOURCE, RESEARCH_AGENT, RESEARCH_SOURCE


def traced_tools() -> dict[str, Any]:
    def wrap(name: str) -> Any:
        def call(**args: Any) -> Any:
            with tool_action(name, effect=research.TOOL_EFFECTS[name], simulated=False, arguments=args) as act:
                try:
                    out = research.LOCAL_TOOLS[name](**args)
                except PermissionError as exc:
                    act.blocked(str(exc))
                    raise
                except Exception as exc:
                    act.failed(type(exc).__name__, str(exc)[:300], applied_effect=False)
                    raise
                act.succeeded(out, applied_effect=False)
                return out
        return call
    return {name: wrap(name) for name in research.LOCAL_TOOLS}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="send real traces from Agent A (rag) or Agent B (research)")
    ap.add_argument("agent", choices=["rag", "research"])
    ap.add_argument("--question", action="append", required=True)
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--api-key-file", required=True)
    a = ap.parse_args(argv)
    from pathlib import Path

    agent, source = (RAG_AGENT, RAG_SOURCE) if a.agent == "rag" else (RESEARCH_AGENT, RESEARCH_SOURCE)
    client = V3Client(endpoint=a.endpoint, agent_id=agent, source=source, api_key=read_key(Path(a.api_key_file)))
    client.register(display_name=f"Halcyon {a.agent} assistant", agent_version="1.0.0",
                    framework="python" if a.agent == "rag" else "langgraph",
                    tools=[{"name": n, "effect": e} for n, e in research.TOOL_EFFECTS.items()] if a.agent == "research"
                    else [])
    failed = 0
    for q in a.question:
        try:
            with trace_run(client, f"{a.agent}.answer", input={"question": q}, environment="live",
                           agent_version="1.0.0") as root:
                if a.agent == "rag":
                    out = rag.answer(q, {}, span=start_span)
                else:
                    from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler

                    out = research.ask(q, traced_tools(), {}, callbacks=[
                        LangGraphV3Handler(tool_effects=dict(research.TOOL_EFFECTS))])
                root.set_output(out)
            print(f"trace {root.trace_id}: {str(out['answer'])[:160]!r}")
        except (llm.ModelUnavailable, llm.ModelError) as exc:  # recorded as a failed run by trace_run
            failed += 1
            print(f"run failed ({type(exc).__name__}): {exc}", file=sys.stderr)
    rep = client.flush()
    if not rep.complete or rep.errors:
        print(f"telemetry NOT fully delivered: {rep.errors[:3]}", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
