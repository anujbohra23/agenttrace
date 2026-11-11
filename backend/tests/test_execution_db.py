"""DB integration tests: persistence, idempotency, the research agent end to end (scripted LLM),
every synthetic fault, worker queue semantics and restart recovery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import Execution, Job, Span, Trace
from app.db.session import session_scope
from app.execution import jobs
from app.execution.service import ExecutionRequestError, create_execution, mark_interrupted, run_execution
from app.instrumentation.sinks import DbTraceSink
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind, SpanRecord, SpanStatus, TraceRecord, TraceStatus
from app.tracing import store

pytestmark = pytest.mark.db
BM25 = {"retrieval_strategy": "bm25", "max_followups": 0}
Q = "Why did the Gullhaven battery fail to restart the grid during the January 2025 blackout?"


def _run(factory, question: str = Q, **cfg):
    with session_scope(factory) as s:
        ex, _ = create_execution(s, "research_agent", {"question": question}, {**BM25, **cfg}, enqueue=False)
        ex_id = ex.id
    status = run_execution(factory, ex_id)
    with session_scope(factory) as s:
        ex = s.get(Execution, ex_id)
        spans = list(s.scalars(select(Span).where(Span.trace_id == ex.trace_id).order_by(Span.sequence)))
        tr = s.get(Trace, ex.trace_id)
        s.expunge_all()
    return status, ex, tr, spans


def test_db_sink_is_idempotent_and_aggregates(factory) -> None:
    rec = TraceRecord(trace_id="1" * 32, agent_id="research_agent", agent_version="1", name="t",
                      started_at=datetime.now(UTC))
    tracer = Tracer(rec, DbTraceSink(factory))
    with tracer.span("root", SpanKind.AGENT):
        with tracer.span("llm", SpanKind.LLM) as llm:
            llm.set_tokens(None, 5)
        with tracer.span("tool", SpanKind.TOOL):
            pass
        dangling = tracer.start_span("never-ended", SpanKind.CUSTOM)
    tracer.finish(TraceStatus.COMPLETED)
    with session_scope(factory) as s:
        tr = s.get(Trace, rec.trace_id)
        assert (tr.span_count, tr.llm_call_count, tr.tool_call_count) == (4, 1, 1)
        assert tr.input_tokens is None and tr.output_tokens == 5   # unknown != zero
        d = s.get(Span, dangling.span_id)
        assert d.status == "ERROR" and d.error_category == "interrupted"
        # a late duplicate completion of a finished span is ignored
        late = SpanRecord(span_id=llm.span_id, trace_id=rec.trace_id, parent_span_id=None, name="llm",
                          kind=SpanKind.LLM, sequence=99, started_at=datetime.now(UTC), status=SpanStatus.ERROR)
        assert store.upsert_span_end(s, late) is False
        assert s.get(Span, llm.span_id).status == "OK"


def test_research_agent_end_to_end(factory, scripted) -> None:
    status, ex, tr, spans = _run(factory)
    assert status == "COMPLETED" and ex.status == "COMPLETED"
    out = ex.output
    assert out["grounding"] == "verified" and out["citations"][0]["exists"]
    by_id = {s.id: s for s in spans}
    root = [s for s in spans if s.parent_span_id is None]
    assert len(root) == 1 and root[0].kind == "agent"
    nodes = [s.name for s in spans if s.kind == "node"]
    assert nodes == ["node.plan", "node.search", "node.inspect", "node.synthesize", "node.verify"]
    for s in spans:
        if s.kind == "node":
            assert by_id[s.parent_span_id].kind == "agent"
        if s.kind == "tool":
            assert by_id[s.parent_span_id].kind in ("node", "validation")
        if s.kind == "retrieval":
            assert by_id[s.parent_span_id].tool_name == "search_documents"
        if s.kind == "llm":
            assert s.input_tokens is not None and s.model_name
        assert s.status == "OK" and s.duration_ms is not None
        # children start no earlier than parents
        if s.parent_span_id:
            assert s.started_at >= by_id[s.parent_span_id].started_at
    assert tr.status == "COMPLETED" and tr.llm_call_count == 2 and tr.tool_call_count >= 3
    assert tr.cost_usd is None  # local model: never a fictional cost


@pytest.mark.parametrize("fault,status,category", [
    ("tool_timeout", "FAILED", "tool_timeout"),
    ("malformed_tool_response", "FAILED", "tool_exception"),
    ("repeated_tool_call", "FAILED", "repeated_loop"),
    ("budget_exhaustion", "FAILED", "step_budget_exhausted"),
    ("provider_timeout", "FAILED", "provider_timeout"),
    ("rate_limit", "FAILED", "rate_limited"),
    ("unsupported_citation", "COMPLETED", None),
    ("retrieval_miss", "COMPLETED", None),
])
def test_synthetic_faults_flow_through_real_mechanisms(factory, scripted, monkeypatch, fault, status, category) -> None:
    import research_agent.tools as rtools

    monkeypatch.setattr(rtools, "SEARCH_TIMEOUT_S", 0.2)
    extra = {"max_followups": 1} if fault == "repeated_tool_call" else {}
    st, ex, tr, spans = _run(factory, **{**extra, "fault": fault})
    assert st == status and ex.error_category == category
    assert tr.synthetic_fault == fault and ex.synthetic_fault == fault
    if status == "FAILED":
        assert any(s.status == "ERROR" and s.error_category == category for s in spans)
    if fault == "unsupported_citation":
        assert ex.output["grounding"] == "invalid_citations"
        check = next(s for s in spans if s.name == "grounding_check")
        assert check.status == "ERROR" and check.error_category == "invalid_citation"
    if fault == "retrieval_miss":
        assert ex.output["fault_activations"][0]["excluded_docs"]
        assert not any(p.startswith("outage-postmortem-2025") for p in ex.output["retrieved_passage_ids"])


def test_idempotent_creation_and_double_run(factory, scripted) -> None:
    with session_scope(factory) as s:
        a, created_a = create_execution(s, "research_agent", {"question": Q}, BM25, idempotency_key="k1")
        b, created_b = create_execution(s, "research_agent", {"question": Q}, BM25, idempotency_key="k1")
        assert a.id == b.id and created_a and not created_b
        with pytest.raises(ExecutionRequestError) as e:
            create_execution(s, "research_agent", {"question": "different question"}, BM25, idempotency_key="k1")
        assert e.value.status_code == 409
        with pytest.raises(ExecutionRequestError):
            create_execution(s, "research_agent", {"question": Q}, {"top_k": 999})
        assert s.scalar(select(Job).where(Job.ref_id == a.id)) is not None
        ex_id = a.id
    assert run_execution(factory, ex_id) == "COMPLETED"
    assert run_execution(factory, ex_id) == "COMPLETED"  # no-op
    with session_scope(factory) as s:
        assert len(list(s.scalars(select(Trace).where(Trace.execution_id == ex_id)))) == 1


def test_job_claim_is_exclusive_and_expired_leases_recover(factory) -> None:
    from app.main import build_worker

    with session_scope(factory) as s:
        ex, _ = create_execution(s, "research_agent", {"question": Q}, BM25)
        ex_id = ex.id
    with session_scope(factory) as s:
        job = jobs.claim_next(s, "worker-a", jobs.INTERACTIVE_KINDS, 30)
        assert job and job.ref_id == ex_id
    with session_scope(factory) as s:
        assert jobs.claim_next(s, "worker-b", jobs.INTERACTIVE_KINDS, 30) is None
        assert jobs.claim_next(s, "worker-b", jobs.BATCH_KINDS, 30) is None
    # simulate a crash mid-execution: a RUNNING execution with a partial trace and an expired lease
    trace = TraceRecord(trace_id="2" * 32, agent_id="research_agent", agent_version="1.0.0", name="x",
                        started_at=datetime.now(UTC), execution_id=ex_id)
    tracer = Tracer(trace, DbTraceSink(factory))
    tracer.start_span("agent.research_agent", SpanKind.AGENT)
    with session_scope(factory) as s:
        s.execute(update(Execution).where(Execution.id == ex_id).values(status="RUNNING", trace_id=trace.trace_id))
        s.execute(update(Job).values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    worker = build_worker(factory)  # a "restarted" process
    assert worker.recover_expired() == 1
    with session_scope(factory) as s:
        ex = s.get(Execution, ex_id)
        assert ex.status == "FAILED" and ex.error_category == "interrupted"
        tr = s.get(Trace, trace.trace_id)
        assert tr.status == "FAILED" and tr.error_category == "interrupted"
        assert all(sp.status == "ERROR" for sp in s.scalars(select(Span).where(Span.trace_id == tr.id)))
        assert s.scalar(select(Job.status).where(Job.ref_id == ex_id)) == "FAILED"


def test_worker_runs_queued_execution(factory, scripted) -> None:
    from app.main import build_worker

    with session_scope(factory) as s:
        ex, _ = create_execution(s, "research_agent", {"question": Q}, BM25)
        ex_id = ex.id
    worker = build_worker(factory)
    assert worker.run_once(jobs.INTERACTIVE_KINDS) is True
    assert worker.run_once(jobs.INTERACTIVE_KINDS) is False
    with session_scope(factory) as s:
        assert s.get(Execution, ex_id).status == "COMPLETED"
        assert s.scalar(select(Job.status).where(Job.ref_id == ex_id)) == "DONE"


def test_history_survives_new_engine(factory, scripted, migrated) -> None:
    """Simulated restart: a brand-new engine/session factory reads previously persisted traces."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    _, _ex, tr, spans = _run(factory)
    engine = create_engine(migrated)
    try:
        with sessionmaker(bind=engine)() as s:
            again = s.get(Trace, tr.id)
            assert again is not None and again.status == "COMPLETED"
            assert len(list(s.scalars(select(Span).where(Span.trace_id == tr.id)))) == len(spans)
    finally:
        engine.dispose()


def test_mark_interrupted_ignores_finished(factory, scripted) -> None:
    _, ex, _, _ = _run(factory)
    mark_interrupted(factory, ex.id)
    with session_scope(factory) as s:
        assert s.get(Execution, ex.id).status == "COMPLETED"


def test_idempotent_retry_matches_runs_recorded_before_new_config_fields(factory) -> None:
    """Regression: a v1 execution stored without `synthesis_instructions` must still match its retry."""
    with session_scope(factory) as s:
        ex, _ = create_execution(s, "research_agent", {"question": Q}, BM25, idempotency_key="old-key")
        legacy = dict(ex.config)
        legacy.pop("synthesis_instructions")
        s.execute(update(Execution).where(Execution.id == ex.id).values(config=legacy))
    with session_scope(factory) as s:
        again, created = create_execution(s, "research_agent", {"question": Q}, BM25, idempotency_key="old-key")
        assert again.id == ex.id and not created
        with pytest.raises(ExecutionRequestError):
            create_execution(s, "research_agent", {"question": Q}, {**BM25, "top_k": 3}, idempotency_key="old-key")
