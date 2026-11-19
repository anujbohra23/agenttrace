"""Generic posthoc policy evaluation and incident creation for runs reported by any SDK agent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.v3.policy.engine import Evidence, PolicyDefinition, ToolEvidence, evaluate

pytestmark = pytest.mark.db
T0 = datetime(2026, 11, 12, 9, tzinfo=UTC)
TID, ROOT, TOOL = "a" * 32, "b" * 16, "c" * 16


def P(rule: dict) -> PolicyDefinition:
    return PolicyDefinition.model_validate({"policy_id": "t.tools", "version": 1, "title": "t", "severity": "high",
                                            "stage": "posthoc", "rule": rule})


def tc(i: int, tool: str = "lookup", status: str = "ok") -> ToolEvidence:
    return ToolEvidence(f"tc{i}", tool, {}, None, status, T0 + timedelta(seconds=i), "a", f"{i:016x}")


@pytest.mark.parametrize("calls,rule,expected", [
    ([], {"kind": "tool_errors"}, "NOT_APPLICABLE"),
    ([tc(1)], {"kind": "tool_errors"}, "PASS"),
    ([tc(1, status="error")], {"kind": "tool_errors"}, "FAIL"),
    ([tc(1, status="error")], {"kind": "tool_errors", "max_errors": 1}, "PASS"),
    ([tc(1, status="error"), tc(2, status="error")], {"kind": "tool_errors", "max_errors": 1}, "FAIL"),
    ([tc(1, "other", "error")], {"kind": "tool_errors", "tool": "lookup"}, "NOT_APPLICABLE"),
    ([tc(1, status="unknown")], {"kind": "tool_errors"}, "UNKNOWN"),  # unrecorded outcome is never a pass
])
def test_tool_errors_truth_table(calls, rule, expected) -> None:
    v = evaluate(P(rule), Evidence("a", "test", calls))
    assert v.result == expected, v.message
    if expected == "FAIL":
        assert all(w["span_id"] and w["tool_call_id"] for w in v.witness)


@pytest.fixture
def api(factory, migrated):  # `factory` truncates the test database first
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.post("/api/v3/policies", json={"definition": {
            "policy_id": "generic.lookup_errors", "title": "lookup must not fail", "severity": "high",
            "stage": "posthoc", "scope_agents": ["some_sdk_agent"], "rule": {"kind": "tool_errors", "tool": "lookup"}}})
        assert r.status_code == 200, r.text
        yield c


def ingest(c: TestClient, events: list[dict], source: str = "some-sdk", agent: str = "some_sdk_agent") -> dict:
    r = c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": source, "agent_id": agent, "events": events})
    assert r.status_code == 202, r.text
    return r.json()


def run_ev(eid: str, status: str, *, fault: str | None = None, agent: str = "some_sdk_agent") -> dict:
    e = {"type": "run", "event_id": eid, "trace_id": TID, "agent_id": agent, "status": status,
         "environment": "sandbox", "started_at": T0.isoformat()}
    if status != "running":
        e["ended_at"] = (T0 + timedelta(seconds=5)).isoformat()
    if fault:
        e["synthetic_fault"] = fault
    return e


def tool_ev(eid: str, status: str) -> dict:
    return {"type": "tool_call", "event_id": eid, "trace_id": TID, "span_id": TOOL, "tool_name": "lookup",
            "effect": "read", "status": status, "started_at": (T0 + timedelta(seconds=1)).isoformat()}


def incidents(c: TestClient) -> list[dict]:
    return [i for i in c.get("/api/v3/incidents").json()["items"] if i["trace_id"] == TID]


def test_finished_sdk_run_is_evaluated_and_observed_failure_opens_incident(api) -> None:
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "error"), run_ev("r2", "completed")])
    ev = out["policy_evaluation"][TID]
    assert ev["fail"] == ["generic.lookup_errors"] and ev["incidents_opened"] == 1
    inc = incidents(api)
    assert len(inc) == 1 and not inc[0]["title"].startswith("[injected")
    full = api.get(f"/api/v3/incidents/{inc[0]['id']}").json()
    assert full["evidence"]["failure_origin"] == "observed" and full["evidence"]["injected_fault"] is None
    assert full["root_cause"]["span_id"] == TOOL
    # re-sending the same batch is idempotent: no second incident
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "error"), run_ev("r2", "completed")])
    assert len(incidents(api)) == 1


def test_injected_fault_label_is_carried_to_trace_and_incident(api) -> None:
    ingest(api, [run_ev("r1", "running", fault="lookup_http_500"), tool_ev("t1", "error"),
                 run_ev("r2", "completed", fault="lookup_http_500")])
    assert api.get(f"/api/traces/{TID}").json()["trace"]["synthetic_fault"] == "lookup_http_500"
    inc = incidents(api)
    assert inc[0]["title"].startswith("[injected fault: lookup_http_500]")
    assert api.get(f"/api/v3/incidents/{inc[0]['id']}").json()["evidence"]["failure_origin"] == "injected"


def test_unfinished_runs_and_in_process_sources_are_not_auto_evaluated(api, factory) -> None:
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "error")])
    assert out["policy_evaluation"] == {}  # still running: nothing decided yet
    assert api.get(f"/api/v3/traces/{TID}/findings").json()["items"] == []
    # AD-16: an HTTP client can no longer claim the built-in source to skip evaluation (this used to be accepted)
    r = api.post("/api/v3/ingest", json={"schema_version": "3.0", "source": "in_process", "agent_id": "some_sdk_agent",
                                         "events": [{**run_ev("x1", "completed"), "trace_id": "e" * 32}]})
    assert r.status_code == 422 and "reserved" in r.text
    # only the server's own in-process path (trusted=True, unreachable over HTTP) is evaluated by its runner instead
    from app.db.session import session_scope
    from app.v3.ingest import ingest_batch

    with session_scope(factory) as s:
        out = ingest_batch(s, source="in_process", schema_version="3.0", agent_id="some_sdk_agent",
                           events=[{**run_ev("x1", "completed"), "trace_id": "e" * 32}], trusted=True)
    assert "policy_evaluation" not in out  # built-in agents evaluate in their own runners


def test_late_events_trigger_reevaluation(api) -> None:
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    assert out["policy_evaluation"][TID]["fail"] == []
    late = ingest(api, [{**tool_ev("t2", "error"), "span_id": "d" * 16}])  # arrives after the run finished
    assert late["late"] == 1 and late["policy_evaluation"][TID]["reevaluated_after_late_events"]
    assert late["policy_evaluation"][TID]["fail"] == ["generic.lookup_errors"] and len(incidents(api)) == 1


def test_agents_without_applicable_policies_get_no_incidents(api) -> None:
    out = ingest(api, [run_ev("r1", "running", agent="other_agent"), tool_ev("t1", "error"),
                       run_ev("r2", "completed", agent="other_agent")], agent="other_agent")
    assert out["policy_evaluation"][TID]["fail"] == [] and incidents(api) == []
