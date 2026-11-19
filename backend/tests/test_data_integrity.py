"""M1 PR 4: tool executions vs tool spans, and telemetry-aware reporting. Traces are built through the real V3 ingest
path (untrusted SDK client), shaped like the external ReAct agent's `search` tool wrapping `tavily_search`."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.db.models import ToolCall, Trace
from app.db.session import session_scope
from app.main import create_app
from app.tracing import queries

AGENT = "external_react_agent"


def h16() -> str:
    return secrets.token_hex(8)


@pytest.fixture
def api(factory, migrated):
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.post("/api/v3/agents/register", json={"agent_id": AGENT, "display_name": "External ReAct (test)"})
        assert r.status_code < 300, r.text  # as the SDK registers it
        yield c


def _now() -> str:
    return datetime.now(UTC).isoformat()


def ingest(c, events, source="sdk-test-react") -> dict:
    r = c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": source, "agent_id": AGENT, "events": events})
    assert r.status_code == 202, r.text
    return r.json()


def react_trace(c, *, calls: int = 2, fail: bool = True, close: bool = True, extra: list | None = None) -> str:
    """run → node.tools → (tool.search → tool.tavily_search) repeated `calls` times, with a tool_call row for each tool span."""
    tid, root, node = secrets.token_hex(16), h16(), h16()
    t0 = _now()
    st = "error" if fail else "ok"
    ev = [{"type": "run", "event_id": f"r1-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "running",
           "started_at": t0},
          {"type": "span", "event_id": f"s-root-{tid}", "trace_id": tid, "span_id": root, "name": "agent", "kind": "agent",
           "started_at": t0, "ended_at": t0},
          {"type": "span", "event_id": f"s-node-{tid}", "trace_id": tid, "span_id": node, "parent_span_id": root,
           "name": "node.tools", "kind": "node", "started_at": t0, "ended_at": t0}]
    for i in range(calls):
        outer, inner = h16(), h16()
        ev += [{"type": "span", "event_id": f"so{i}-{tid}", "trace_id": tid, "span_id": outer, "parent_span_id": node,
                "name": "tool.search", "kind": "tool", "tool_name": "search", "status": st, "started_at": t0, "ended_at": t0},
               {"type": "span", "event_id": f"si{i}-{tid}", "trace_id": tid, "span_id": inner, "parent_span_id": outer,
                "name": "tool.tavily_search", "kind": "tool", "tool_name": "tavily_search", "status": st,
                "started_at": t0, "ended_at": t0},
               {"type": "tool_call", "event_id": f"to{i}-{tid}", "trace_id": tid, "span_id": outer, "tool_name": "search",
                "effect": "read", "status": st, "attempt": i + 1, "started_at": t0},
               {"type": "tool_call", "event_id": f"ti{i}-{tid}", "trace_id": tid, "span_id": inner,
                "tool_name": "tavily_search", "effect": "read", "status": st, "attempt": i + 1, "started_at": t0}]
    ev += extra or []
    if close:
        ev.append({"type": "run", "event_id": f"r2-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "completed",
                   "started_at": t0, "ended_at": _now()})
    ingest(c, ev)
    return tid


# ---- tool executions ------------------------------------------------------------------------------------------------

def test_nested_tool_spans_are_not_separate_executions(api, factory) -> None:
    tid = react_trace(api)
    t = api.get(f"/api/traces/{tid}").json()["trace"]
    # unchanged span counters: 4 tool spans, 4 error spans (2 per logical call)
    assert t["tool_call_count"] == 4 and t["error_span_count"] == 4
    # what actually happened: 2 search executions, both failed; the inner tavily_search spans are nested
    assert (t["tool_execution_count"], t["failed_tool_execution_count"], t["nested_tool_call_count"]) == (2, 2, 2)
    with session_scope(factory) as s:  # raw tool-call rows are untouched (history is not rewritten)
        assert s.scalar(select(func.count()).select_from(ToolCall).where(ToolCall.trace_id == tid)) == 4
    items = api.get("/api/traces", params={"agent_id": AGENT}).json()["items"]
    row = next(i for i in items if i["trace_id"] == tid)
    assert (row["tool_execution_count"], row["failed_tool_execution_count"]) == (2, 2)


def test_flat_tool_spans_and_spanless_tool_calls(api, factory) -> None:
    tid, root = secrets.token_hex(16), h16()
    t0 = _now()
    ev = [{"type": "run", "event_id": f"r1-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "running", "started_at": t0},
          {"type": "span", "event_id": f"a-{tid}", "trace_id": tid, "span_id": root, "name": "agent", "kind": "agent",
           "started_at": t0, "ended_at": t0}]
    for i in range(3):  # three top-level tool spans: executions == spans, as for a research-agent trace
        ev.append({"type": "span", "event_id": f"t{i}-{tid}", "trace_id": tid, "span_id": h16(), "parent_span_id": root,
                   "name": f"tool.lookup{i}", "kind": "tool", "status": "ok", "started_at": t0, "ended_at": t0})
    # a recorded tool call without a span counts as one top-level execution; its error status makes it a failure
    ev.append({"type": "tool_call", "event_id": f"x-{tid}", "trace_id": tid, "tool_name": "fetch", "effect": "read",
               "status": "error", "started_at": t0})
    ev.append({"type": "run", "event_id": f"r2-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "completed",
               "started_at": t0, "ended_at": _now()})
    ingest(api, ev)
    t = api.get(f"/api/traces/{tid}").json()["trace"]
    assert t["tool_call_count"] == 3
    assert (t["tool_execution_count"], t["failed_tool_execution_count"], t["nested_tool_call_count"]) == (4, 1, 0)


def test_tool_returning_an_error_on_an_ok_span_is_a_failed_execution(api) -> None:
    tid, root, sp = secrets.token_hex(16), h16(), h16()
    t0 = _now()
    ingest(api, [
        {"type": "run", "event_id": f"r1-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "running", "started_at": t0},
        {"type": "span", "event_id": f"a-{tid}", "trace_id": tid, "span_id": root, "name": "agent", "kind": "agent",
         "started_at": t0, "ended_at": t0},
        {"type": "span", "event_id": f"t-{tid}", "trace_id": tid, "span_id": sp, "parent_span_id": root, "name": "tool.search",
         "kind": "tool", "status": "ok", "started_at": t0, "ended_at": t0},  # the tool returned an error, did not raise
        {"type": "tool_call", "event_id": f"c-{tid}", "trace_id": tid, "span_id": sp, "tool_name": "search", "effect": "read",
         "status": "error", "started_at": t0},
        {"type": "run", "event_id": f"r2-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "completed",
         "started_at": t0, "ended_at": _now()}])
    t = api.get(f"/api/traces/{tid}").json()["trace"]
    assert t["error_span_count"] == 0 and (t["tool_execution_count"], t["failed_tool_execution_count"]) == (1, 1)


def test_policy_evaluation_is_unchanged(api) -> None:
    from external_react_agent import policies

    policies.register(api, "")
    tid = react_trace(api)
    f = {x["policy_id"]: x for x in api.get(f"/api/v3/traces/{tid}/findings").json()["items"]}
    errors = f["external.react_agent.search_errors"]
    assert errors["result"] == "FAIL"  # counted by tool name, exactly as before
    assert f["external.react_agent.search_budget"]["result"] == "PASS"  # 2 search calls ≤ 4


def test_agent_and_dashboard_overviews_report_executions(api) -> None:
    react_trace(api)
    react_trace(api, calls=1, fail=False)
    ov = api.get(f"/api/v3/agents/{AGENT}/overview").json()
    assert ov["tool_calls"]["total"] == 6 and ov["tool_calls"]["errors"] == 4  # rows, unchanged meaning
    assert (ov["tool_calls"]["executions"], ov["tool_calls"]["failed_executions"],
            ov["tool_calls"]["nested_tool_spans"]) == (3, 2, 3)
    assert all("tool_execution_count" in r for r in ov["recent"])
    d = api.get("/api/metrics/overview", params={"agent_id": AGENT}).json()
    assert d["tool_calls"] == 6 and d["tool_executions"] == {"total": 3, "failed": 2, "nested_tool_spans": 3}


def test_tool_execution_stats_handles_empty_and_unknown_ids(factory) -> None:
    with session_scope(factory) as s:
        assert queries.tool_execution_stats(s, []) == {}
        assert queries.tool_execution_stats(s, ["0" * 32]) == {"0" * 32: {
            "tool_execution_count": 0, "failed_tool_execution_count": 0, "nested_tool_call_count": 0}}


# ---- telemetry-aware reporting -------------------------------------------------------------------------------------

def _evaluation(tid: str, passed: bool) -> dict:
    return {"type": "evaluation", "event_id": f"ev-{tid}", "trace_id": tid, "name": "task_passed", "value": 1.0 if passed else 0.0,
            "passed": passed}


def test_completion_vs_complete_telemetry_and_unscorable_reported_passes(api, factory) -> None:
    complete = react_trace(api, calls=1, fail=False, extra=None)
    # incomplete: a rejected event (unknown tool_call field type) makes the trace's telemetry incomplete (AD-16)
    incomplete = react_trace(api, calls=1, fail=False)
    ingest(api, [{"type": "tool_call", "event_id": f"bad-{incomplete}", "trace_id": incomplete, "tool_name": "search",
                  "arguments": ["not", "an", "object"]}])
    legacy = react_trace(api, calls=1, fail=False)
    for tid in (complete, incomplete, legacy):  # the agent reports a pass on every run
        ingest(api, [_evaluation(tid, True)])
    with session_scope(factory) as s:  # simulate a pre-AD-16 row (telemetry unknown) after all events are in
        s.execute(update(Trace).where(Trace.id == legacy).values(telemetry_status=None))
        statuses = {t.id: t.telemetry_status for t in s.scalars(select(Trace).where(Trace.id.in_([complete, incomplete, legacy])))}
    assert statuses == {complete: "complete", incomplete: "incomplete", legacy: None}
    ov = api.get(f"/api/v3/agents/{AGENT}/overview").json()
    runs, ev = ov["runs"], ov["evaluations"]
    assert runs["success"] == {"count": 3, "of": 3}  # unchanged meaning: status COMPLETED
    assert runs["completed"] == {"count": 3, "of": 3}
    assert runs["completed_with_complete_telemetry"] == {"count": 1, "of": 3}
    assert runs["telemetry"] == {"complete": 1, "incomplete": 1, "unknown": 1, "of": 3}
    assert (ev["recorded"], ev["passed"], ev["failed"]) == (3, 3, 0)  # unchanged: every reported verdict
    assert ev["scorable"] == {"passed": 1, "failed": 0}  # only the complete-telemetry trace's pass can be scored
    assert ev["not_scorable"]["count"] == 1 and ev["not_scorable"]["reported_passed"] == 1
    assert ev["telemetry_unknown"] == 1
    row = next(i for i in api.get("/api/traces", params={"agent_id": AGENT}).json()["items"] if i["trace_id"] == incomplete)
    assert row["telemetry_status"] == "incomplete"  # the runs table can flag it
