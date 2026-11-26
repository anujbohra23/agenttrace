"""Run the unmodified upstream LangGraph ReAct agent (langchain-ai/react-agent @ d3b77136) under AgentTrace.

Only public interfaces are used: the agent's own ``graph`` and ``Context``, LangChain callbacks, and the
AgentTrace SDK over HTTP. This module never imports AgentTrace's backend.

Integration-specific pieces, all outside the vendored upstream source:

* the Tavily client's API base URL (``langchain_tavily._utilities.TAVILY_API_URL``) is pointed at a local
  fixture server for the duration of a run, with a placeholder key, so no request leaves the machine;
* ``recursion_limit`` bounds the number of model/tool steps (the agent's own ``is_last_step`` logic then
  returns its "could not find an answer" message);
* a deliberately injected fault is labelled on the trace (``synthetic_fault``) and in the fixture log.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

UPSTREAM_SRC = Path(__file__).parent / "upstream" / "react-agent" / "src"
if str(UPSTREAM_SRC) not in sys.path:
    sys.path.insert(0, str(UPSTREAM_SRC))

from agenttrace_sdk import V3Client, record_metric, trace_run  # noqa: E402
from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler  # noqa: E402

from external_react_agent import policies  # noqa: E402
from external_react_agent.fixture_server import FixtureSearchServer, Mode  # noqa: E402

AGENT_ID = policies.AGENT_ID
UPSTREAM = json.loads((Path(__file__).parent / "upstream" / "UPSTREAM_MANIFEST.json").read_text())
AGENT_VERSION = f"react-agent@{UPSTREAM['commit'][:8]}"
DEFAULT_MODEL = "ollama/qwen2.5:7b-instruct"
DEFAULT_QUESTION = "When was the Orrin Valley Observatory founded, and by whom? Use the search tool."
FAULTS = {"ok": None, "http_500": "tavily_http_500"}
TOOL_EFFECTS = {"search": "read", "tavily_search": "read"}  # declared: both only read from a search index
# Upstream ``Context`` fields a caller (e.g. an evaluation runner) may set besides ``model``. Nothing else is accepted.
CONTEXT_OVERRIDES = frozenset({"system_prompt", "max_search_results"})


@dataclass
class RunReport:
    trace_id: str
    mode: str
    synthetic_fault: str | None
    answer: str | None
    error: str | None
    messages: int
    handler_stats: dict[str, int]
    fixture: dict[str, Any]
    delivery: dict[str, Any] = field(default_factory=dict)


@contextmanager
def tavily_pointed_at(url: str):  # type: ignore[no-untyped-def]
    """Redirect the Tavily client to the local fixture (library constant, read at request time)."""
    if urlparse(url).hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("the search fixture must be on loopback")
    import langchain_tavily._utilities as tavily_http

    saved_url, saved_key = tavily_http.TAVILY_API_URL, os.environ.get("TAVILY_API_KEY")
    tavily_http.TAVILY_API_URL = url
    os.environ["TAVILY_API_KEY"] = "local-fixture-placeholder"  # required by the client; never sent anywhere else
    try:
        yield
    finally:
        tavily_http.TAVILY_API_URL = saved_url
        if saved_key is None:
            os.environ.pop("TAVILY_API_KEY", None)
        else:
            os.environ["TAVILY_API_KEY"] = saved_key


def make_client(endpoint: str, http_client: httpx.Client | None = None) -> V3Client:
    client = V3Client(endpoint=endpoint, agent_id=AGENT_ID, source="sdk-external-react-agent", http_client=http_client)
    client.register(display_name="LangGraph ReAct agent (langchain-ai/react-agent, unmodified)",
                    agent_version=AGENT_VERSION, framework="langgraph", capabilities=("OBSERVE",),
                    tools=[{"name": "search", "effect": "read"}, {"name": "tavily_search", "effect": "read"}])
    return client


def run(question: str = DEFAULT_QUESTION, *, mode: Mode = "ok", endpoint: str = "http://127.0.0.1:8000",
        model: str = DEFAULT_MODEL, recursion_limit: int = 12, client: V3Client | None = None,
        context_overrides: dict[str, Any] | None = None, config_version: str | None = None,
        trace_id: str | None = None, run_attributes: dict[str, Any] | None = None,
        documents: list[dict[str, Any]] | None = None) -> RunReport:
    """Run the upstream graph once. ``context_overrides`` (optional) sets other upstream ``Context`` fields
    (only those in ``CONTEXT_OVERRIDES``); ``config_version`` (optional) is recorded on the run; ``trace_id``
    (optional) is a pre-allocated trace id (e.g. from an evaluation runner); ``run_attributes`` (optional) are
    recorded on the root span; ``documents`` (optional) replaces the static fixture index with a case's own
    synthetic search documents. With all of them left as ``None`` the behaviour is exactly the original one."""
    from react_agent import graph  # the upstream compiled graph, unmodified
    from react_agent.context import Context

    overrides = dict(context_overrides or {})
    unknown = set(overrides) - CONTEXT_OVERRIDES
    if unknown:
        raise ValueError(f"unsupported context override(s): {sorted(unknown)}; allowed: {sorted(CONTEXT_OVERRIDES)}")
    client = client or make_client(endpoint)
    fault = FAULTS[mode]
    answer, error, n_messages = None, None, 0
    with (FixtureSearchServer(mode, documents=documents) as fixture, tavily_pointed_at(fixture.url),
          trace_run(client, "react_agent", input={"question": question}, environment="sandbox",
                    agent_version=AGENT_VERSION, synthetic_fault=fault, config_version=config_version,
                    trace_id=trace_id, attributes=run_attributes) as root):
        handler = LangGraphV3Handler(tool_effects=TOOL_EFFECTS, tool_versions={"tavily_search": "langchain-tavily 0.2.18"})
        try:
            result = asyncio.run(graph.ainvoke(
                {"messages": [("user", question)]},
                config={"callbacks": [handler], "recursion_limit": recursion_limit},
                context=Context(model=model, **overrides)))
            msgs = result["messages"]
            n_messages = len(msgs)
            answer = str(msgs[-1].content)
            root.set_output({"answer": answer, "messages": n_messages})
        except Exception as exc:  # recorded on the run by trace_run; reported here as well
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            fx = fixture.summary()
            # harness-side evidence: what the local fixture server actually served (not used by policies)
            record_metric("fixture.search_requests", float(fx["requests"]), details={"statuses": fx["statuses"],
                          "mode": fx["mode"], "injected": fault is not None})
        trace_id = root.trace_id
    rep = client.flush()
    return RunReport(trace_id=trace_id, mode=mode, synthetic_fault=fault, answer=answer, error=error,
                     messages=n_messages, handler_stats=dict(handler.stats), fixture=fx,
                     delivery={"batches_sent": rep.batches_sent, "batches_failed": rep.batches_failed,
                               "accepted": rep.spans_accepted, "errors": rep.errors[:5], "dropped": client.dropped_events})
