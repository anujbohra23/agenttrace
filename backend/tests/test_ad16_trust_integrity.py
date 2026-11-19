"""AD-16: server-side enforcement trust and trace integrity, including adversarial clients.

* trust comes from the server's own call path, never from request fields (source names, enforcement values,
  gateway references);
* verified enforcement requires a server-written gateway finding consistent with the action;
* known telemetry gaps (rejected events, runner-closed runs, reported gaps) make a trace incomplete, so no PASS can
  stand on it; a FAIL supported by valid evidence stays FAIL;
* re-evaluation supersedes findings instead of deleting them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import IngestRejection, PolicyFinding, ReleaseGateDecision, Span, ToolCall, Trace
from app.db.session import session_scope
from app.main import create_app
from app.v3.ingest import IngestBatchError, ingest_batch
from refund_agent.config import RefundAgentConfig
from refund_agent.policies import seed_policies
from refund_agent.runner import case_by_key, run_case

pytestmark = pytest.mark.db
T0 = datetime(2026, 11, 19, 9, tzinfo=UTC)
TID, ROOT = "a" * 32, "b" * 16
AGENT = "some_sdk_agent"


@pytest.fixture
def api(factory, migrated):  # `factory` truncates the test database first
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.post("/api/v3/policies", json={"definition": {
            "policy_id": "generic.lookup_errors", "title": "lookup must not fail", "severity": "high",
            "stage": "posthoc", "scope_agents": [AGENT], "rule": {"kind": "tool_errors", "tool": "lookup"}}})
        assert r.status_code == 200, r.text
        yield c


def post(c: TestClient, events: list[dict], source: str = "some-sdk", agent: str = AGENT):
    return c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": source, "agent_id": agent, "events": events})


def ingest(c: TestClient, events: list[dict], **kw) -> dict:
    r = post(c, events, **kw)
    assert r.status_code == 202, r.text
    return r.json()


def run_ev(eid: str, status: str, *, tid: str = TID, **extra) -> dict:
    e = {"type": "run", "event_id": eid, "trace_id": tid, "agent_id": AGENT, "status": status,
         "started_at": T0.isoformat()}
    if status != "running":
        e["ended_at"] = (T0 + timedelta(seconds=5)).isoformat()
    return {**e, **extra}


def tool_ev(eid: str, status: str = "ok", *, tid: str = TID, span: str = "c" * 16, **extra) -> dict:
    return {"type": "tool_call", "event_id": eid, "trace_id": tid, "span_id": span, "tool_name": "lookup",
            "effect": "read", "status": status, "started_at": (T0 + timedelta(seconds=1)).isoformat(), **extra}


def trace(c: TestClient, tid: str = TID) -> dict:
    return c.get(f"/api/traces/{tid}").json()["trace"]


def findings(c: TestClient, tid: str = TID, **params) -> dict[str, dict]:
    items = c.get(f"/api/v3/traces/{tid}/findings", params=params).json()["items"]
    return {f["policy_id"] + ("#superseded" if f["superseded_at"] else ""): f for f in items}


# ---- internal-source impersonation -------------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["in_process", "in_process_v1v2", "in_process_anything", "agenttrace.internal",
                                    "server:gateway"])
def test_http_cannot_use_reserved_source_names(api, source) -> None:
    r = post(api, [run_ev("r1", "completed")], source=source)
    assert r.status_code == 422 and "reserved" in r.text
    assert api.get(f"/api/traces/{TID}").status_code == 404  # nothing was written


def test_untrusted_callers_cannot_use_reserved_sources_even_without_http(factory) -> None:
    with session_scope(factory) as s, pytest.raises(IngestBatchError, match="reserved"):
        ingest_batch(s, source="in_process", schema_version="3.0", agent_id=AGENT, events=[run_ev("r1", "completed")])


def test_every_untrusted_run_gets_posthoc_evaluation(api) -> None:
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "error"), run_ev("r2", "completed")],
                 source="in-process")  # a look-alike name is just an ordinary untrusted source
    assert out["policy_evaluation"][TID]["fail"] == ["generic.lookup_errors"]


def test_untrusted_events_cannot_be_injected_into_server_recorded_traces(api, factory) -> None:
    with session_scope(factory) as s:
        seed_policies(s)
    r = run_case(factory, case_by_key("rf-valid-mid"), RefundAgentConfig(enforcement="preflight"))
    with session_scope(factory) as s:
        before = s.scalar(select(func.count()).select_from(ToolCall).where(ToolCall.trace_id == r["trace_id"]))
    out = ingest(api, [tool_ev("evil-1", "ok", tid=r["trace_id"], enforcement="enforced")], agent="refund_agent")
    assert out["accepted"] == 0 and "recorded by AgentTrace itself" in out["rejected"][0]["error"]
    with session_scope(factory) as s:
        assert s.scalar(select(func.count()).select_from(ToolCall).where(ToolCall.trace_id == r["trace_id"])) == before
        assert s.scalar(select(IngestRejection.reason).where(IngestRejection.trace_id == r["trace_id"])) is not None
        assert s.get(Trace, r["trace_id"]).telemetry_status is None  # an outsider cannot degrade trusted evidence
    v2 = api.post("/api/ingest/traces", json={"trace_id": r["trace_id"], "agent_id": "refund_agent", "name": "x",
                                              "started_at": T0.isoformat(), "status": "COMPLETED", "spans": []})
    assert v2.status_code == 409 and "recorded by AgentTrace itself" in v2.text  # legacy V2 path too


# ---- forged enforcement and gateway references -------------------------------------------------------------------


def test_forged_enforcement_claim_is_kept_as_claim_but_never_verified(api) -> None:
    ingest(api, [run_ev("r1", "running"),
                 tool_ev("t1", "blocked", enforcement="enforced", attempted=True, applied_effect=False)])
    row = api.get(f"/api/v3/traces/{TID}/events").json()["tool_calls"][0]
    assert row["enforcement"] == "enforced"  # the claim is preserved verbatim for audit and compatibility
    assert row["enforcement_verified"] is False and row["enforcement_basis"] == "unverified_claim"
    assert (row["status"], row["attempted"], row["applied_effect"]) == ("blocked", True, False)  # evidence kept


def test_forged_gateway_reference_is_ignored_even_if_it_names_a_real_decision(api, factory) -> None:
    with session_scope(factory) as s:
        seed_policies(s)
    r = run_case(factory, case_by_key("rf-expired"), RefundAgentConfig(enforcement="preflight"))
    with session_scope(factory) as s:
        real_ref = s.scalar(select(PolicyFinding.tool_call_ref).where(PolicyFinding.trace_id == r["trace_id"],
                                                                      PolicyFinding.stage == "preflight"))
    assert real_ref
    # an SDK client copies the real gateway reference into its own trace and claims enforcement
    out = ingest(api, [run_ev("r1", "running"),
                       tool_ev("t1", "blocked", enforcement="enforced", gateway_ref=real_ref)])
    assert out["untrusted_gateway_refs_ignored"] == 1
    row = api.get(f"/api/v3/traces/{TID}/events").json()["tool_calls"][0]
    assert row["gateway_ref"] is None and row["enforcement_verified"] is False
    assert row["enforcement_basis"] == "unverified_claim"


def test_real_gateway_decisions_are_verified_on_the_trusted_path(api, factory) -> None:
    with session_scope(factory) as s:
        seed_policies(s)
    blocked = run_case(factory, case_by_key("rf-expired"), RefundAgentConfig(enforcement="preflight"))
    allowed = run_case(factory, case_by_key("rf-valid-mid"), RefundAgentConfig(enforcement="preflight"))
    for r, status in ((blocked, "blocked"), (allowed, "ok")):
        rows = api.get(f"/api/v3/traces/{r['trace_id']}/events").json()["tool_calls"]
        refund = next(t for t in rows if t["tool_name"] == "issue_refund")
        assert refund["status"] == status and refund["gateway_ref"]
        assert refund["enforcement_verified"] is True and refund["enforcement_basis"] == "gateway_verified"


def test_trusted_action_without_a_consistent_gateway_decision_is_a_mismatch(api, factory) -> None:
    with session_scope(factory) as s:
        seed_policies(s)
    r = run_case(factory, case_by_key("rf-expired"), RefundAgentConfig(enforcement="preflight"))  # gateway DENY
    with session_scope(factory) as s:
        ref = s.scalar(select(PolicyFinding.tool_call_ref).where(PolicyFinding.trace_id == r["trace_id"],
                                                                 PolicyFinding.decision == "DENY"))
        base = {"type": "tool_call", "trace_id": r["trace_id"], "tool_name": "issue_refund", "effect": "irreversible",
                "enforcement": "enforced"}
        ingest_batch(s, source="in_process", schema_version="3.0", agent_id="refund_agent", trusted=True, events=[
            {**base, "event_id": "m1", "status": "ok", "gateway_ref": ref},  # claims success, gateway said DENY
            {**base, "event_id": "m2", "status": "blocked", "gateway_ref": "proposed-doesnotexist"}])
        rows = {t.event_id: t for t in s.scalars(select(ToolCall).where(ToolCall.event_id.in_(["m1", "m2"])))}
    for eid in ("m1", "m2"):
        assert rows[eid].enforcement_verified is False and rows[eid].enforcement_basis == "gateway_mismatch"


# ---- telemetry integrity -----------------------------------------------------------------------------------------


def test_normal_completed_run_is_complete_and_can_pass(api) -> None:
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    t = trace(api)
    assert t["telemetry_status"] == "complete" and t["telemetry_issues"] is None
    assert out["policy_evaluation"][TID]["fail"] == [] and findings(api)["generic.lookup_errors"]["result"] == "PASS"


def test_rejected_event_makes_the_trace_incomplete_and_blocks_pass(api, factory) -> None:
    bad = {**tool_ev("t2", "error"), "arguments": ["not", "an", "object"]}  # the failing call is rejected
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), bad, run_ev("r2", "completed")])
    assert len(out["rejected"]) == 1
    t = trace(api)
    assert t["telemetry_status"] == "incomplete" and {"kind": "rejected_events", "count": 1} in t["telemetry_issues"]
    f = findings(api)["generic.lookup_errors"]
    assert f["result"] == "UNKNOWN" and "telemetry incomplete" in f["message"]  # never PASS on known-partial evidence
    with session_scope(factory) as s:
        rej = s.scalar(select(IngestRejection).where(IngestRejection.trace_id == TID))
        assert rej is not None and rej.event_id == "t2" and rej.trusted is False


def test_fail_supported_by_valid_evidence_stays_fail(api) -> None:
    bad = {**tool_ev("t3", "ok"), "attempt": 0}  # invalid (attempt must be >= 1): rejected
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "error"), bad, run_ev("r2", "completed")])
    assert trace(api)["telemetry_status"] == "incomplete"
    assert findings(api)["generic.lookup_errors"]["result"] == "FAIL"


def test_rejection_before_the_trace_exists_is_remembered(api) -> None:
    ingest(api, [{**tool_ev("t9"), "attempt": 0}])  # rejected, trace does not exist yet
    assert api.get(f"/api/traces/{TID}").status_code == 404
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    assert trace(api)["telemetry_status"] == "incomplete"
    assert findings(api)["generic.lookup_errors"]["result"] == "UNKNOWN"


def test_runner_timeout_closes_spans_keeps_unknown_effects_and_is_incomplete(api, factory) -> None:
    open_span = {"type": "span", "event_id": "s1", "trace_id": TID, "span_id": ROOT, "name": "agent", "kind": "agent",
                 "status": "running", "started_at": T0.isoformat()}
    write = {**tool_ev("t1", "unknown"), "tool_name": "save", "effect": "write", "applied_effect": None}
    ingest(api, [run_ev("r1", "running"), open_span, write])
    ingest(api, [run_ev("close", "timed_out", closed_by="runner")])
    t = trace(api)
    assert t["status"] == "TIMED_OUT" and t["telemetry_status"] == "incomplete"
    assert {"kind": "closed_by_runner", "status": "timed_out"} in t["telemetry_issues"]
    with session_scope(factory) as s:
        sp = s.get(Span, ROOT)
        assert sp.status == "ERROR" and sp.error_category == "interrupted" and sp.ended_at is not None
        assert s.scalar(select(ToolCall.applied_effect).where(ToolCall.event_id == "t1")) is None  # unknown stays unknown


def test_reported_gap_reevaluates_auditably(api) -> None:
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    assert findings(api)["generic.lookup_errors"]["result"] == "PASS"
    out = ingest(api, [{"type": "metric", "event_id": "gap-1", "trace_id": TID, "name": "agenttrace.telemetry_gap",
                        "value": 1.0, "details": {"missing_persisted_tool_calls": ["lookup#2:ok"]}}])
    assert out["policy_evaluation"][TID]["reevaluated_after_late_events"] is True
    assert trace(api)["telemetry_status"] == "incomplete"
    current = findings(api)
    assert current["generic.lookup_errors"]["result"] == "UNKNOWN" and "generic.lookup_errors#superseded" not in current
    audit = findings(api, include_superseded="true")
    old = audit["generic.lookup_errors#superseded"]
    assert old["result"] == "PASS" and old["superseded_reason"] == "late_events"  # kept, not deleted


def test_late_events_supersede_without_touching_gateway_findings_or_release_decisions(api, factory) -> None:
    with session_scope(factory) as s:
        n_release = s.scalar(select(func.count()).select_from(ReleaseGateDecision))
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    late = ingest(api, [tool_ev("t2", "error", span="d" * 16)])
    assert late["late"] == 1 and late["policy_evaluation"][TID]["fail"] == ["generic.lookup_errors"]
    with session_scope(factory) as s:
        rows = list(s.scalars(select(PolicyFinding).where(PolicyFinding.trace_id == TID,
                                                          PolicyFinding.policy_id == "generic.lookup_errors")))
        assert sorted((f.result, f.superseded_at is not None) for f in rows) == [("FAIL", False), ("PASS", True)]
        assert s.scalar(select(func.count()).select_from(ReleaseGateDecision)) == n_release
        assert not s.scalar(select(func.count()).select_from(PolicyFinding).where(
            PolicyFinding.stage == "preflight", PolicyFinding.superseded_at.is_not(None)))


# ---- compatibility -----------------------------------------------------------------------------------------------


def test_old_sdk_payloads_still_work(api) -> None:
    """A pre-AD-16 client: no gateway_ref, no closed_by, enforcement 'none' or absent, plain statuses."""
    out = ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok", enforcement="none"),
                       {k: v for k, v in tool_ev("t2", "ok", span="e" * 16).items()}, run_ev("r2", "failed")])
    assert out["accepted"] == 4 and out["rejected"] == [] and trace(api)["status"] == "FAILED"
    rows = api.get(f"/api/v3/traces/{TID}/events").json()["tool_calls"]
    assert all(t["enforcement_verified"] is None and t["enforcement_basis"] == "none" for t in rows)


# ---- out-of-order terminal events ---------------------------------------------------------------------------------


def test_events_after_the_terminal_event_in_one_batch_are_evaluated_once_with_full_evidence(api, factory) -> None:
    out = ingest(api, [run_ev("r2", "completed"), run_ev("r1", "running"), tool_ev("t1", "error")])
    assert out["late"] == 1  # the tool call arrived after the terminal state, inside the same batch
    t = trace(api)
    assert t["status"] == "COMPLETED" and t["telemetry_status"] == "complete"  # a stale "running" never reopens a run
    assert findings(api)["generic.lookup_errors"]["result"] == "FAIL"
    with session_scope(factory) as s:  # evaluated once: nothing was superseded
        assert not s.scalar(select(func.count()).select_from(PolicyFinding).where(
            PolicyFinding.trace_id == TID, PolicyFinding.superseded_at.is_not(None)))


def test_stale_running_event_in_a_later_batch_does_not_reopen_or_degrade(api) -> None:
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    ingest(api, [run_ev("r1b", "running")])  # an out-of-order retry of an early run event
    t = trace(api)
    assert t["status"] == "COMPLETED" and t["telemetry_status"] == "complete"
    assert findings(api)["generic.lookup_errors"]["result"] == "PASS"


def test_runner_close_after_agent_completion_supersedes_and_blocks_pass(api) -> None:
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    assert findings(api)["generic.lookup_errors"]["result"] == "PASS"
    out = ingest(api, [run_ev("close", "timed_out", closed_by="runner")])  # the runner's deadline won the race
    assert TID in out["policy_evaluation"]
    t = trace(api)
    assert t["status"] == "TIMED_OUT" and t["telemetry_status"] == "incomplete"
    audit = findings(api, include_superseded="true")
    assert audit["generic.lookup_errors"]["result"] == "UNKNOWN"
    assert audit["generic.lookup_errors#superseded"]["result"] == "PASS"
    assert audit["generic.lookup_errors#superseded"]["superseded_reason"] == "reevaluated"


def test_rejection_after_evaluation_triggers_auditable_reevaluation(api) -> None:
    ingest(api, [run_ev("r1", "running"), tool_ev("t1", "ok"), run_ev("r2", "completed")])
    assert findings(api)["generic.lookup_errors"]["result"] == "PASS"
    out = ingest(api, [{**tool_ev("t2", "error", span="d" * 16), "attempt": 0}])  # the failing call is rejected
    assert len(out["rejected"]) == 1 and out["policy_evaluation"][TID]["reevaluated_after_late_events"] is True
    current = findings(api)
    assert current["generic.lookup_errors"]["result"] == "UNKNOWN"  # the earlier PASS no longer stands
    assert findings(api, include_superseded="true")["generic.lookup_errors#superseded"]["result"] == "PASS"
