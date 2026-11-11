"""Unit tests: tracer lifecycle, hierarchy, errors, idempotent completion, redaction."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

import pytest

from app.core.errors import ErrorCategory, ToolTimeoutError
from app.instrumentation.redaction import redact_text, to_preview
from app.instrumentation.tracer import MemorySink, Tracer, current_span
from app.instrumentation.types import SpanKind, SpanStatus, TraceRecord, TraceStatus


def make_tracer(preview_limit: int = 2000) -> tuple[Tracer, MemorySink]:
    sink = MemorySink()
    rec = TraceRecord(trace_id="a" * 32, agent_id="t", agent_version="1", name="t", started_at=datetime.now(UTC))
    return Tracer(rec, sink, preview_limit=preview_limit), sink


def test_nested_spans_have_correct_parents_and_timing() -> None:
    tracer, sink = make_tracer()
    with tracer.span("root", SpanKind.AGENT) as root:
        with tracer.span("node", SpanKind.NODE) as node:
            assert current_span() is node
            with tracer.span("tool", SpanKind.TOOL) as tool:
                time.sleep(0.01)
        with tracer.span("sibling", SpanKind.NODE) as sib:
            pass
    tracer.finish(TraceStatus.COMPLETED)
    spans = sink.spans
    assert spans[root.span_id].parent_span_id is None
    assert spans[node.span_id].parent_span_id == root.span_id
    assert spans[tool.span_id].parent_span_id == node.span_id
    assert spans[sib.span_id].parent_span_id == root.span_id
    assert spans[tool.span_id].duration_ms >= 10
    # parent duration covers child duration
    assert spans[node.span_id].duration_ms >= spans[tool.span_id].duration_ms
    assert spans[root.span_id].duration_ms >= spans[node.span_id].duration_ms
    assert all(s.status == SpanStatus.OK for s in spans.values())
    assert sink.events[0] == ("trace_start", tracer.trace.trace_id)
    assert sink.events[-1] == ("trace_end", tracer.trace.trace_id)
    assert [s.sequence for s in sorted(spans.values(), key=lambda s: s.sequence)] == [1, 2, 3, 4]


def test_exceptions_mark_error_with_category_and_are_reraised() -> None:
    tracer, sink = make_tracer()
    with pytest.raises(ToolTimeoutError), tracer.span("root", SpanKind.AGENT) as root:
        with tracer.span("tool", SpanKind.TOOL) as tool:
            raise ToolTimeoutError("too slow", details={"timeout_s": 1})
    assert sink.spans[tool.span_id].status == SpanStatus.ERROR
    assert sink.spans[tool.span_id].error_category == ErrorCategory.TOOL_TIMEOUT
    assert sink.spans[tool.span_id].attributes["error_details"] == {"timeout_s": 1}
    # the error propagates to (and is recorded on) the parent as well
    assert sink.spans[root.span_id].status == SpanStatus.ERROR


def test_duplicate_end_is_ignored() -> None:
    tracer, sink = make_tracer()
    span = tracer.start_span("x", SpanKind.CUSTOM)
    assert span.end() is True
    first_duration = sink.spans[span.span_id].duration_ms
    time.sleep(0.005)
    assert span.end(SpanStatus.ERROR) is False
    assert sink.spans[span.span_id].status == SpanStatus.OK
    assert sink.spans[span.span_id].duration_ms == first_duration
    assert tracer.duplicate_end_count == 1
    assert sum(1 for e in sink.events if e == ("span_end", span.span_id)) == 1


def test_unknown_tokens_stay_none_and_known_tokens_sum() -> None:
    tracer, _ = make_tracer()
    with tracer.span("llm1", SpanKind.LLM) as a:
        a.set_tokens(None, None)
    assert tracer.tokens_in is None
    with tracer.span("llm2", SpanKind.LLM) as b:
        b.set_tokens(10, 0)
    assert tracer.tokens_in == 10 and tracer.tokens_out == 0


def test_trace_finish_records_failure_once() -> None:
    tracer, sink = make_tracer()
    tracer.start()
    tracer.finish(TraceStatus.FAILED, error=ToolTimeoutError("t"))
    tracer.finish(TraceStatus.COMPLETED)
    assert sink.traces[tracer.trace.trace_id].status == TraceStatus.FAILED
    assert sink.traces[tracer.trace.trace_id].error_category == "tool_timeout"
    assert sum(1 for e in sink.events if e[0] == "trace_end") == 1


def test_concurrent_tracers_do_not_mix_spans() -> None:
    results: dict[str, Tracer] = {}

    def run(name: str) -> None:
        sink = MemorySink()
        tr = Tracer(TraceRecord(trace_id=name * 32, agent_id="t", agent_version="1", name=name,
                                started_at=datetime.now(UTC)), sink)
        with tr.span("root", SpanKind.AGENT):
            for _ in range(20):
                with tr.span("child", SpanKind.NODE):
                    time.sleep(0.001)
        results[name] = tr

    threads = [threading.Thread(target=run, args=(n,)) for n in "bcd"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for _name, tr in results.items():
        spans = tr.sink.spans.values()  # type: ignore[attr-defined]
        root = next(s for s in spans if s.parent_span_id is None)
        assert all(s.trace_id == tr.trace.trace_id for s in spans)
        assert all(s.parent_span_id == root.span_id for s in spans if s.span_id != root.span_id)


def test_previews_are_redacted_and_truncated() -> None:
    tracer, sink = make_tracer(preview_limit=100)
    with tracer.span("x", SpanKind.CUSTOM, input={"api_key": "abc123secret", "q": "x" * 500}) as s:
        s.set_output("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123")
    rec = sink.spans[s.span_id]
    assert "abc123secret" not in rec.input_preview
    assert "[truncated" in rec.input_preview and len(rec.input_preview) < 140
    assert "abcdefghijklmnopqrstuvwxyz0123" not in rec.output_preview


@pytest.mark.parametrize("raw,leak", [
    ("key sk-abcdefghijklmnopqrstuvwxyz123456", "sk-abcdefghijklmnopqrstuvwxyz123456"),
    ("postgresql+psycopg://user:hunter2@db:5432/x", "hunter2"),
    ("password=hunter22", "hunter22"),
    ("AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
])
def test_redaction_patterns(raw: str, leak: str) -> None:
    assert leak not in redact_text(raw)


def test_preview_none_stays_none() -> None:
    assert to_preview(None, 100) is None


def test_spans_after_trace_finished_are_dropped_not_persisted() -> None:
    """Regression: a timed-out tool thread kept running and wrote spans into a finished trace."""
    tracer, sink = make_tracer()
    with tracer.span("root", SpanKind.AGENT):
        pass
    tracer.finish(TraceStatus.FAILED)
    n_events = len(sink.events)
    with tracer.span("late.retrieval", SpanKind.RETRIEVAL) as late:
        late.set_output("x")
    assert len(sink.events) == n_events and late.span_id not in sink.spans
    assert tracer.late_span_count == 1 and tracer.duplicate_end_count == 0
