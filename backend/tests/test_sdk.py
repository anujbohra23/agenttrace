"""agenttrace-sdk: external instrumentation (independent of the backend package)."""

from __future__ import annotations

import json

import httpx
import pytest
from agenttrace_sdk import AgentTraceClient, instrument_langgraph, span, trace
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Span, Trace
from app.db.session import session_scope
from app.main import create_app
from support_agent.agent import build


def capture_transport(responses: list[httpx.Response] | None = None, raise_exc: Exception | None = None):
    sent: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        if raise_exc is not None:
            raise raise_exc
        if responses:
            return responses.pop(0)
        return httpx.Response(202, json={"accepted": len(sent[-1]["spans"]), "ignored_duplicates": 0})
    return handler, sent


def client_with(handler, **kw) -> AgentTraceClient:
    return AgentTraceClient(endpoint="http://agenttrace.test", project="support_agent", backoff_s=0,
                            http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


def test_instrumentation_preserves_return_values_and_exceptions() -> None:
    plain = build().invoke({"text": "Where is my order A-1001?"})
    handler, sent = capture_transport()
    c = client_with(handler)
    app = instrument_langgraph(build(), client=c)
    assert app.invoke({"text": "Where is my order A-1001?"}) == plain
    with pytest.raises(KeyError, match="Z-9999"):
        app.invoke({"text": "status of order Z-9999?"})
    assert c.flush().ok and len(sent) == 2
    failed = sent[1]
    assert failed["status"] == "FAILED"
    tool = next(s for s in failed["spans"] if s["name"] == "tool.lookup_order")
    assert tool["status"] == "ERROR" and tool["error_category"] == "tool_exception"


def test_span_hierarchy_and_context_propagation() -> None:
    handler, sent = capture_transport()
    c = client_with(handler)
    with trace(c, "manual") as root:
        with span("step", "node") as a:
            with span("call", "tool", tool_name="t") as b:
                pass
    c.flush()
    spans = {s["name"]: s for s in sent[0]["spans"]}
    assert spans["call"]["parent_span_id"] == spans["step"]["span_id"] == a.span_id
    assert spans["step"]["parent_span_id"] == root.span_id and b.span_id == spans["call"]["span_id"]
    a.finish()  # duplicate completion is a no-op
    assert len(sent[0]["spans"]) == 3


def test_server_unavailable_never_breaks_the_agent_and_is_reported() -> None:
    handler, _ = capture_transport(raise_exc=httpx.ConnectError("refused"))
    c = client_with(handler, max_retries=2)
    out = instrument_langgraph(build(), client=c).invoke({"text": "Do you sell gift cards?"})
    assert out["reply"].startswith("Thanks")
    rep = c.flush()
    assert not rep.ok and rep.batches_failed == 1 and rep.batches_sent == 0 and "ConnectError" in rep.errors[0]


def test_retries_transient_errors_but_not_client_errors() -> None:
    handler, sent = capture_transport([httpx.Response(503), httpx.Response(202, json={"accepted": 3})])
    c = client_with(handler)
    with trace(c, "x"):
        pass
    assert c.flush().ok and len(sent) == 2
    handler2, sent2 = capture_transport([httpx.Response(422, json={"error": "bad"})] * 5)
    c2 = client_with(handler2)
    with trace(c2, "y"):
        pass
    assert c2.flush().batches_failed == 1 and len(sent2) == 1  # no retry on 4xx


def test_redaction_happens_client_side() -> None:
    handler, sent = capture_transport()
    c = client_with(handler)
    with trace(c, "r", input={"text": "mail me at jane@example.com", "api_key": "sk-abcdefghijklmnopqrstu"}):
        pass
    c.flush()
    body = json.dumps(sent[0])
    assert "jane@example.com" not in body and "sk-abcdefghijklmnopqrstu" not in body


@pytest.mark.db
def test_end_to_end_ingestion_into_agenttrace(factory, migrated) -> None:
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as api:
        c = AgentTraceClient(endpoint="http://testserver", project="support_agent", agent_version="0.1.0", http_client=api)
        app = instrument_langgraph(build(), client=c)
        app.invoke({"text": "Where is my order A-1001?"})
        with pytest.raises(KeyError):
            app.invoke({"text": "order Z-9999 please"})
        rep = c.flush()
        assert rep.ok and rep.spans_accepted > 0
        # re-delivering the same spans is idempotent
        tid = None
        with session_scope(factory) as s:
            traces = list(s.scalars(select(Trace).where(Trace.agent_id == "support_agent").order_by(Trace.started_at)))
            assert [t.status for t in traces] == ["COMPLETED", "FAILED"]
            ok, failed = traces
            spans = list(s.scalars(select(Span).where(Span.trace_id == ok.id)))
            ids = {x.id for x in spans}
            assert all(x.parent_span_id in ids for x in spans if x.parent_span_id)
            assert {x.name for x in spans} >= {"node.classify", "node.fetch_order", "tool.lookup_order", "node.draft_reply"}
            assert failed.error_span_count >= 2 and ok.tool_call_count == 1
            tid = ok.id
            first = {"trace_id": ok.id, "name": ok.name, "started_at": ok.started_at.isoformat(), "status": "COMPLETED",
                     "agent_id": "support_agent", "spans": [{"span_id": spans[0].id, "name": spans[0].name,
                                                             "kind": spans[0].kind, "status": "OK",
                                                             "started_at": spans[0].started_at.isoformat()}]}
        r = api.post("/api/ingest/traces", json=first).json()
        assert r["ignored_duplicates"] == 1 and r["accepted"] == 0
        assert api.get(f"/api/traces/{tid}").json()["trace"]["span_count"] == len(spans)
