"""Traced, budgeted, schema-validated LLM calls.

``call_structured`` is the only way agents in AgentTrace talk to a model:
1. charges the LLM-call budget,
2. opens an ``llm`` span with model, prompt preview and (provider-reported) token counts,
3. requests JSON constrained by the Pydantic schema,
4. validates the output in a ``validation`` span, retrying once with the validation error,
5. raises a typed error (never returns an unvalidated result).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.errors import ContextExhaustedError, ErrorCategory, InvalidModelOutputError
from app.execution.budget import RunBudget
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind
from app.llm.provider import LLMProvider

T = TypeVar("T", bound=BaseModel)

CONTEXT_FULL_RATIO = 0.98

# Constraint keywords that llama.cpp's JSON-schema -> grammar conversion handles poorly
# (large bounded repetitions such as char{0,3000} crash the Ollama runner). They are removed
# from the schema sent to the provider and enforced locally by Pydantic instead.
_PROVIDER_UNSAFE_KEYS = {"maxLength", "minLength", "pattern", "maxItems", "minItems", "format"}


def provider_schema(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {k: provider_schema(v) for k, v in schema.items() if k not in _PROVIDER_UNSAFE_KEYS}
    if isinstance(schema, list):
        return [provider_schema(v) for v in schema]
    return schema


@dataclass
class LLMSettings:
    model: str
    timeout_s: float = 90.0
    temperature: float = 0.0
    num_ctx: int = 8192
    max_tokens: int = 700


def _estimate_tokens(messages: list[dict[str, str]]) -> int:
    return sum(len(m["content"]) for m in messages) // 4 + 8 * len(messages)


def call_structured(
    *,
    tracer: Tracer,
    provider: LLMProvider,
    budget: RunBudget,
    name: str,
    messages: list[dict[str, str]],
    schema: type[T],
    settings: LLMSettings,
    max_attempts: int = 2,
    timeout_override_s: float | None = None,
) -> T:
    json_schema = provider_schema(schema.model_json_schema())
    attempt_messages = list(messages)
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        budget.charge("llm")
        est = _estimate_tokens(attempt_messages)
        if est > settings.num_ctx:
            raise ContextExhaustedError(
                f"Prompt (~{est} tokens) exceeds context window {settings.num_ctx}",
                details={"estimated_tokens": est, "num_ctx": settings.num_ctx},
            )
        timeout_s = timeout_override_s if timeout_override_s is not None else settings.timeout_s
        with tracer.span(
            f"llm.{name}", SpanKind.LLM, model_name=settings.model,
            input=attempt_messages[-1]["content"],
            attributes={"provider": provider.name, "attempt": attempt, "temperature": settings.temperature,
                        "timeout_s": timeout_s, "num_ctx": settings.num_ctx, "schema": schema.__name__,
                        "estimated_prompt_tokens": est},
        ) as span:
            result = provider.chat(
                attempt_messages, model=settings.model, json_schema=json_schema,
                temperature=settings.temperature, timeout_s=timeout_s,
                max_tokens=settings.max_tokens, num_ctx=settings.num_ctx,
            )
            span.set_tokens(result.input_tokens, result.output_tokens)
            span.set_output(result.content)
            span.set_attributes({"latency_ms": round(result.latency_ms, 1), "done_reason": result.done_reason,
                                 "cost_usd": None, "cost_note": "local model: no pricing metadata",
                                 **result.provider_meta})
            if result.input_tokens is not None:
                util = result.input_tokens / settings.num_ctx
                span.set_attribute("context_utilization", round(util, 3))
                if util >= CONTEXT_FULL_RATIO:
                    raise ContextExhaustedError(
                        "Prompt filled the model context window; input was likely truncated",
                        details={"prompt_tokens": result.input_tokens, "num_ctx": settings.num_ctx},
                    )
        with tracer.span(f"validate.{name}", SpanKind.VALIDATION,
                         attributes={"schema": schema.__name__, "attempt": attempt}) as vspan:
            try:
                parsed = schema.model_validate_json(result.content)
            except ValidationError as exc:
                last_error = exc
                is_json = _is_json(result.content)
                cat = ErrorCategory.SCHEMA_VALIDATION if is_json else ErrorCategory.INVALID_MODEL_OUTPUT
                vspan.record_error(exc, category=cat, message=f"{cat.value}: {exc.error_count()} error(s)")
                vspan.set_attribute("truncated_output", result.done_reason == "length")
                attempt_messages = [
                    *messages,
                    {"role": "assistant", "content": result.content[:2000]},
                    {"role": "user", "content": "Your previous reply did not match the required JSON schema: "
                     f"{str(exc)[:500]}. Reply again with ONLY valid JSON matching the schema."},
                ]
                continue
            vspan.set_output({"valid": True})
            return parsed
    cat = ErrorCategory.SCHEMA_VALIDATION
    raise InvalidModelOutputError(
        f"Model output for {name!r} failed schema validation after {max_attempts} attempts",
        category=cat, details={"last_error": str(last_error)[:500]},
    )


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except ValueError:
        return False
