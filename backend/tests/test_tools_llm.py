"""Unit tests: tool registry guards, structured LLM calls, provider error classification."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import BaseModel

from app.core.errors import (
    BudgetExhaustedError,
    ContextExhaustedError,
    ErrorCategory,
    InvalidModelOutputError,
    ProviderConnectionError,
    ProviderResponseError,
    ProviderTimeoutError,
    RateLimitedError,
    RepeatedLoopError,
    ToolArgumentError,
    ToolError,
    ToolTimeoutError,
)
from app.execution.budget import RunBudget
from app.execution.tools import ToolRegistry, ToolSpec
from app.instrumentation.tracer import MemorySink, Tracer
from app.instrumentation.types import SpanStatus, TraceRecord
from app.llm.provider import OllamaProvider
from app.llm.structured import LLMSettings, call_structured, provider_schema
from tests.fakes import ScriptedProvider


class Args(BaseModel):
    q: str


class Out(BaseModel):
    value: int


def tracer() -> Tracer:
    return Tracer(TraceRecord(trace_id="f" * 32, agent_id="t", agent_version="1", name="t",
                              started_at=datetime.now(UTC)), MemorySink())


def registry(fn, timeout_s: float = 1.0, budget: RunBudget | None = None, repeat_limit: int = 2):
    tr = tracer()
    spec = ToolSpec("t", "test tool", Args, Out, fn, timeout_s=timeout_s)
    return ToolRegistry([spec], tr, budget or RunBudget(max_tool_calls=10), repeat_limit=repeat_limit), tr


def tool_spans(tr: Tracer):
    return [s for s in tr.sink.spans.values() if s.kind == "tool"]  # type: ignore[attr-defined]


def test_tool_success_records_span() -> None:
    reg, tr = registry(lambda a: {"value": len(a.q)})
    assert reg.call("t", {"q": "abc"}).value == 3
    (span,) = tool_spans(tr)
    assert span.status == SpanStatus.OK and span.tool_name == "t" and '"value": 3' in span.output_preview


def test_invalid_arguments() -> None:
    reg, tr = registry(lambda a: {"value": 1})
    with pytest.raises(ToolArgumentError):
        reg.call("t", {"q": 5, "extra": True})
    assert tool_spans(tr)[0].error_category == ErrorCategory.TOOL_ARGUMENT_VALIDATION
    with pytest.raises(ToolArgumentError):
        reg.call("nope", {})


def test_malformed_output_and_exception() -> None:
    reg, _tr = registry(lambda a: {"wrong": 1})
    with pytest.raises(ToolError) as e:
        reg.call("t", {"q": "a"})
    assert e.value.details["malformed_output"] is True
    reg2, _ = registry(lambda a: 1 / 0)
    with pytest.raises(ToolError, match="ZeroDivisionError"):
        reg2.call("t", {"q": "a"})


def test_timeout() -> None:
    reg, tr = registry(lambda a: (time.sleep(0.5), {"value": 1})[1], timeout_s=0.05)
    t0 = time.perf_counter()
    with pytest.raises(ToolTimeoutError):
        reg.call("t", {"q": "a"})
    assert time.perf_counter() - t0 < 0.4
    assert tool_spans(tr)[0].error_category == ErrorCategory.TOOL_TIMEOUT


def test_repeated_identical_calls_trip_loop_guard() -> None:
    reg, tr = registry(lambda a: {"value": 1}, repeat_limit=2)
    reg.call("t", {"q": "same"})
    reg.call("t", {"q": "same"})
    reg.call("t", {"q": "different"})
    with pytest.raises(RepeatedLoopError):
        reg.call("t", {"q": "same"})
    flagged = [s for s in tool_spans(tr) if s.attributes.get("repeated_call")]
    assert len(flagged) == 2


def test_tool_budget() -> None:
    reg, _ = registry(lambda a: {"value": 1}, budget=RunBudget(max_tool_calls=2))
    reg.call("t", {"q": "1"})
    reg.call("t", {"q": "2"})
    with pytest.raises(BudgetExhaustedError):
        reg.call("t", {"q": "3"})


class Plan(BaseModel):
    steps: list[str]


def test_structured_call_retries_once_then_succeeds() -> None:
    p = ScriptedProvider()
    p.queue("Plan", "not json", json.dumps({"steps": ["a"]}))
    tr = tracer()
    budget = RunBudget(max_llm_calls=5)
    out = call_structured(tracer=tr, provider=p, budget=budget, name="plan",
                          messages=[{"role": "user", "content": "hi"}], schema=Plan, settings=LLMSettings(model="m"))
    assert out.steps == ["a"]
    spans = sorted(tr.sink.spans.values(), key=lambda s: s.sequence)  # type: ignore[attr-defined]
    assert [s.kind for s in spans] == ["llm", "validation", "llm", "validation"]
    assert spans[1].status == SpanStatus.ERROR and spans[1].error_category == ErrorCategory.INVALID_MODEL_OUTPUT
    assert spans[0].input_tokens is not None and budget.llm_calls == 2


def test_structured_call_fails_after_bounded_attempts() -> None:
    p = ScriptedProvider()
    p.queue("Plan", json.dumps({"steps": "x"}), json.dumps({"nope": 1}))
    with pytest.raises(InvalidModelOutputError) as e:
        call_structured(tracer=tracer(), provider=p, budget=RunBudget(), name="plan",
                        messages=[{"role": "user", "content": "hi"}], schema=Plan, settings=LLMSettings(model="m"))
    assert e.value.category == ErrorCategory.SCHEMA_VALIDATION
    assert len(p.calls) == 2


def test_context_exhaustion_detected_before_call() -> None:
    p = ScriptedProvider()
    with pytest.raises(ContextExhaustedError):
        call_structured(tracer=tracer(), provider=p, budget=RunBudget(), name="plan",
                        messages=[{"role": "user", "content": "x" * 50000}], schema=Plan,
                        settings=LLMSettings(model="m", num_ctx=2048))
    assert p.calls == []


def test_provider_schema_strips_grammar_unsafe_constraints() -> None:
    from research_agent.schemas import DraftAnswer

    s = json.dumps(provider_schema(DraftAnswer.model_json_schema()))
    assert "maxLength" not in s and "maxItems" not in s and '"required"' in s


def _provider(handler) -> OllamaProvider:
    return OllamaProvider("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def test_provider_parses_tokens_and_unknown_counts() -> None:
    ok = _provider(lambda r: httpx.Response(200, json={"model": "m", "message": {"content": "{}"},
                                                       "prompt_eval_count": 12, "eval_count": 3}))
    res = ok.chat([{"role": "user", "content": "x"}], model="m")
    assert (res.input_tokens, res.output_tokens) == (12, 3)
    unknown = _provider(lambda r: httpx.Response(200, json={"model": "m", "message": {"content": "{}"}}))
    res2 = unknown.chat([{"role": "user", "content": "x"}], model="m")
    assert res2.input_tokens is None and res2.output_tokens is None


@pytest.mark.parametrize("handler,exc", [
    (lambda r: httpx.Response(429, headers={"retry-after": "3"}), RateLimitedError),
    (lambda r: httpx.Response(500, text="runner crashed"), ProviderResponseError),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), ProviderTimeoutError),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused")), ProviderConnectionError),
    # regression: Ollama dropping the connection mid-request was misclassified as "unknown"
    (lambda r: (_ for _ in ()).throw(httpx.RemoteProtocolError("Server disconnected without sending a response.")),
     ProviderConnectionError),
    (lambda r: (_ for _ in ()).throw(httpx.ReadError("connection reset")), ProviderConnectionError),
])
def test_provider_errors_are_classified(handler, exc) -> None:
    with pytest.raises(exc):
        _provider(handler).chat([{"role": "user", "content": "x"}], model="m")


def test_provider_url_allow_list() -> None:
    from app.core.config import Settings

    with pytest.raises(ValueError):
        Settings(ollama_base_url="http://evil.example.com:11434")
    with pytest.raises(ValueError):
        Settings(ollama_base_url="file:///etc/passwd")
    assert Settings(ollama_base_url="http://localhost:11434/").ollama_base_url == "http://localhost:11434"


def test_classify_raw_transport_errors() -> None:
    from app.core.errors import classify_exception

    assert classify_exception(httpx.RemoteProtocolError("disconnected")) == ErrorCategory.PROVIDER_CONNECTION
    assert classify_exception(httpx.ReadTimeout("slow")) == ErrorCategory.PROVIDER_TIMEOUT


def _untyped(schema, defs, path="") -> list[str]:
    bad = []
    if isinstance(schema, dict):
        props = schema.get("properties") or {}
        for k, v in props.items():
            v2 = defs.get(v["$ref"].split("/")[-1], {}) if "$ref" in v else v
            if not any(key in v2 for key in ("type", "anyOf", "enum", "allOf", "properties")):
                bad.append(f"{path}.{k}")
            bad += _untyped(v2, defs, f"{path}.{k}")
        if "items" in schema:
            it = schema["items"]
            bad += _untyped(defs.get(it["$ref"].split("/")[-1], {}) if "$ref" in it else it, defs, f"{path}[]")
    return bad


def test_every_llm_output_schema_is_fully_typed() -> None:
    """Regression: Ollama rejects schemas with untyped properties ("invalid JSON schema in format")."""
    from app.autopilot.optimizer import LLMProposals
    from app.diagnosis.schemas import LLMDiagnosis
    from research_agent.schemas import DraftAnswer, EvidenceAssessment, TaskPlan

    for model in (LLMProposals, LLMDiagnosis, DraftAnswer, EvidenceAssessment, TaskPlan):
        sch = provider_schema(model.model_json_schema())
        assert _untyped(sch, sch.get("$defs", {})) == [], model.__name__
