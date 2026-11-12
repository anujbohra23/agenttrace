"""SDK v3: real ingestion through the API, context propagation, failure behaviour."""

from __future__ import annotations

import contextvars
import threading

import httpx
import pytest
from agenttrace_sdk import V3Client, record_handoff, start_span, trace_run, trace_tool, traceparent
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import AgentRegistration, Handoff, Span, StateTransition, ToolCall, Trace, TraceLink
from app.db.session import session_scope
from app.main import create_app
from inventory_agent.agent import Store, build

pytestmark = pytest.mark.db


@pytest.fixture
def api(factory, migrated):
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c


def test_external_agent_end_to_end(api, factory) -> None:
    client = V3Client(endpoint="http://testserver", agent_id="inventory_agent", http_client=api)
    reg = client.register(display_name="Inventory", capabilities=("OBSERVE", "REPLAY", "OPTIMIZE"))
    assert reg["effective_level"] == "OBSERVE"
    store = Store()
    plain = build(store, client)("gizmo", 60)
    risky = build(store, client, skip_approval_over_limit=True)("widget", 60)
    rep = client.flush()
    assert rep.ok and rep.spans_accepted > 0 and plain["placed"] and risky["placed"]
    with session_scope(factory) as s:
        planner = list(s.scalars(select(Trace).where(Trace.agent_id == "inventory_agent")))
        approver = list(s.scalars(select(Trace).where(Trace.agent_id == "inventory_approver")))
        assert len(planner) == 2 and len(approver) == 2
        assert all(t.status == "COMPLETED" and t.environment == "test" for t in planner)
        tc = list(s.scalars(select(ToolCall).where(ToolCall.tool_name == "place_purchase_order")))
        assert {t.effect for t in tc} == {"write"} and all(t.idempotency_key for t in tc)
        assert s.scalar(select(Handoff).where(Handoff.to_agent == "inventory_approver")).payload_schema == "purchase_request.v1"
        assert s.scalar(select(StateTransition).where(StateTransition.entity == "inventory:widget")).observation == "captured"
        links = list(s.scalars(select(TraceLink).where(TraceLink.link_type == "causes")))
        assert {link.to_trace_id for link in links} == {t.id for t in approver}  # traceparent correlation
        for t in planner:  # hierarchy intact: every parent exists
            ids = {x.id for x in s.scalars(select(Span).where(Span.trace_id == t.id))}
            assert all(x.parent_span_id in ids for x in s.scalars(select(Span).where(Span.trace_id == t.id))
                       if x.parent_span_id)


def test_context_propagates_to_threads_and_exceptions_pass_through(api, factory) -> None:
    client = V3Client(endpoint="http://testserver", agent_id="ctx_agent", http_client=api)

    @trace_tool("boom", effect="read")
    def boom() -> None:
        raise ValueError("tool exploded")

    seen: dict[str, str | None] = {}
    with pytest.raises(ValueError, match="tool exploded"):
        with trace_run(client, "ctx") as run:
            tp = traceparent()

            def worker() -> None:
                with start_span("in-thread", "node"):
                    seen["tp"] = traceparent()
                    record_handoff(to_agent="other", fields=[{"name": "x", "value": 1}])
            t = threading.Thread(target=contextvars.copy_context().run, args=(worker,))
            t.start()
            t.join()
            boom()
    client.flush()
    assert tp and seen["tp"] and seen["tp"].split("-")[1] == tp.split("-")[1]  # same trace id
    with session_scope(factory) as s:
        tr = s.get(Trace, run.trace_id)
        assert tr.status == "FAILED"
        sp = s.scalar(select(Span).where(Span.trace_id == run.trace_id, Span.name == "in-thread"))
        assert sp.parent_span_id == run.span_id


def test_server_down_never_breaks_the_agent(factory) -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")
    client = V3Client(endpoint="http://x", agent_id="a", backoff_s=0, max_retries=1,
                      http_client=httpx.Client(transport=httpx.MockTransport(down)))
    with trace_run(client, "offline") as run:
        run.set_output("fine")
    rep = client.flush()
    assert rep.batches_failed == 1 and not rep.ok and "ConnectError" in rep.errors[0]


def test_bounded_buffer_drops_and_counts() -> None:
    client = V3Client(endpoint="http://x", agent_id="a", max_batch=1000, max_buffer=3,
                      http_client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(202, json={}))))
    for _ in range(5):
        client.emit({"type": "metric"})
    assert client.dropped_events == 2


def test_legacy_v2_agents_appear_as_observe(api, factory) -> None:
    from app.v3.registry import sync_legacy
    from tests.test_sdk import capture_transport  # noqa: F401  (v2 SDK path)

    api.post("/api/ingest/traces", json={"trace_id": "a" * 32, "agent_id": "support_agent", "status": "COMPLETED",
                                         "started_at": "2026-11-11T00:00:00Z", "spans": []})
    with session_scope(factory) as s:
        assert sync_legacy(s) >= 1
        r = s.get(AgentRegistration, "support_agent")
        assert r.effective_level == "OBSERVE" and r.sdk_version.startswith("legacy")
