"""SDK 0.4.0 additions: ``tool_action`` (honest tool-action records) and ``trace_run(trace_id=, attributes=)``.

Also proves backward compatibility: existing ``trace_tool`` events and root spans keep their exact shape.
"""

from __future__ import annotations

import inspect

import pytest
from agenttrace_sdk import V3Client, tool_action, trace_run, trace_tool
from agenttrace_sdk import __all__ as sdk_all
from fastapi.testclient import TestClient

from app.main import create_app

pytestmark = pytest.mark.db
TID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def api(factory, migrated):
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        yield c


def client(api: TestClient | None = None) -> V3Client:
    return V3Client(endpoint="http://testserver", agent_id="sdk_test_agent", source="sdk-test", http_client=api)


def tool_events(c: V3Client) -> list[dict]:
    return [e for e in c._buf if e["type"] == "tool_call"]


def spans(c: V3Client) -> dict[str, dict]:
    return {e["name"]: e for e in c._buf if e["type"] == "span"}


def test_tool_action_outcomes_are_recorded_exactly() -> None:
    c = client()
    with trace_run(c, "run", trace_id=TID):
        with tool_action("lookup", effect="read", simulated=True, arguments={"q": 1}) as a:
            a.succeeded({"hit": True})
        with tool_action("save", effect="write", simulated=True) as a:
            a.succeeded({"id": 1})  # applied unknown unless stated
        with tool_action("save", effect="write", simulated=True, attempt=2) as a:
            a.succeeded({"id": 2}, applied_effect=True)  # applied to a sandbox
        with pytest.raises(PermissionError), tool_action("email", effect="irreversible", simulated=True) as a:
            a.blocked("not permitted")
            raise PermissionError("denied")  # the refusal stays 'blocked', not 'error'
        with tool_action("pay", effect="write", simulated=True) as a:
            a.failed("http_5xx", "upstream 500")
        with tool_action("noop", effect="read", simulated=False):
            pass  # no outcome stated -> unknown, never ok
        with pytest.raises(ValueError), tool_action("boom", effect="write", simulated=True):
            raise ValueError("bug")
    got = [(e["tool_name"], e["status"], e["attempted"], e["applied_effect"], e["simulated"], e["enforcement"],
            e["error_category"]) for e in tool_events(c)]
    assert got == [
        ("lookup", "ok", True, False, True, "none", None),
        ("save", "ok", True, None, True, "none", None),
        ("save", "ok", True, True, True, "none", None),
        ("email", "blocked", True, False, True, "observed", "tool_blocked"),
        ("pay", "error", True, None, True, "none", "http_5xx"),
        ("noop", "unknown", True, None, False, "none", None),
        ("boom", "error", True, None, True, "none", "exception"),
    ]
    assert all(e["trace_id"] == TID for e in tool_events(c))
    sp = spans(c)
    assert sp["tool.email"]["status"] == "error" and sp["tool.email"]["error_category"] == "tool_blocked"
    assert sp["tool.lookup"]["attributes"]["simulated"] is True


def test_sdk_never_claims_server_side_enforcement() -> None:
    assert "enforcement" not in inspect.signature(tool_action).parameters
    src = inspect.getsource(tool_action)
    assert '"enforced"' not in src and "'enforced'" not in src


def test_tool_action_requires_an_active_run() -> None:
    with pytest.raises(RuntimeError), tool_action("x", effect="read", simulated=True):
        pass


def test_blocked_and_simulated_fields_are_persisted_by_ingest(api) -> None:
    c = client(api)
    with trace_run(c, "run", trace_id=TID, environment="sandbox"):
        with pytest.raises(PermissionError), tool_action("email", effect="irreversible", simulated=True) as a:
            a.blocked("not permitted")
            raise PermissionError("denied")
    assert c.flush().batches_failed == 0
    row = api.get(f"/api/v3/traces/{TID}/events").json()["tool_calls"][0]
    assert (row["status"], row["attempted"], row["applied_effect"], row["simulated"], row["enforcement"]) == (
        "blocked", True, False, True, "observed")


def test_oversized_arguments_are_truncated_but_still_persisted(api) -> None:
    c = client(api)
    with trace_run(c, "run", trace_id=TID), tool_action("upload", effect="write", simulated=True,
                                                         arguments={"blob": "x" * 10_000}) as a:
        a.succeeded(applied_effect=True)
    report = c.flush()
    assert report.batches_failed == 0 and report.errors == []  # nothing rejected by ingest
    row = api.get(f"/api/v3/traces/{TID}/events").json()["tool_calls"][0]
    assert (row["tool_name"], row["status"], row["applied_effect"], row["simulated"]) == ("upload", "ok", True, True)
    # the server applies its own size limit to stored arguments; the point is that the action was not rejected
    assert row["arguments"] == "[omitted: dict too large]" or "truncated" in row["arguments"]


def test_trace_run_preallocated_id_and_root_attributes(api) -> None:
    c = client(api)
    with trace_run(c, "run", trace_id=TID, attributes={"agenttrace.runner.repeat": 2}):
        pass
    root = spans(c)["run"]
    assert root["trace_id"] == TID and root["attributes"] == {"agenttrace.runner.repeat": 2}
    assert c.flush().batches_failed == 0
    t = api.get(f"/api/traces/{TID}").json()
    assert t["trace"]["status"] == "COMPLETED"
    assert next(s for s in t["spans"] if s["kind"] == "agent")["attributes"]["agenttrace.runner.repeat"] == 2
    with pytest.raises(ValueError), trace_run(client(), "run", trace_id="NOT-A-TRACE-ID"):
        pass


# ---- backward compatibility -------------------------------------------------------------------------------------


def test_root_span_shape_is_unchanged_without_attributes() -> None:
    c = client()
    with trace_run(c, "run"):
        pass
    root = spans(c)["run"]
    assert "attributes" not in root  # exactly the pre-0.4.0 event shape
    assert len(root["trace_id"]) == 32 and set(root) == {
        "type", "event_id", "trace_id", "span_id", "name", "kind", "actor", "status", "started_at", "ended_at",
        "input", "output", "error_category", "error_message"}


def test_trace_tool_events_are_unchanged() -> None:
    c = client()

    @trace_tool("legacy", effect="write", version="1")
    def legacy(x: int) -> int:
        return x + 1

    with trace_run(c, "run"):
        assert legacy(1) == 2
    ev = tool_events(c)[0]
    assert set(ev) == {"type", "event_id", "trace_id", "span_id", "agent_id", "tool_name", "tool_version", "effect",
                       "arguments", "result", "status", "idempotency_key", "attempted", "applied_effect",
                       "enforcement", "error_category", "started_at", "ended_at"}
    assert (ev["status"], ev["applied_effect"], ev["enforcement"]) == ("ok", None, "none")


def test_public_sdk_names_are_a_superset() -> None:
    before = {"AgentTraceClient", "DeliveryReport", "V3Client", "current_span", "instrument_langgraph",
              "record_evaluation", "record_handoff", "record_metric", "record_state_transition", "span", "start_span",
              "trace", "trace_run", "trace_tool", "traceparent"}
    assert before <= set(sdk_all) and "tool_action" in sdk_all


def test_delivery_report_complete_accounts_for_rejected_events(api) -> None:
    c = client(api)
    with trace_run(c, "run", trace_id=TID):
        c.emit({"type": "tool_call", "event_id": "bad-1", "trace_id": TID, "tool_name": "x", "arguments": [1]})
    report = c.flush()
    assert report.ok is True  # unchanged meaning: every batch was delivered
    assert report.rejected_events == 1 and report.complete is False  # but the telemetry is not complete
