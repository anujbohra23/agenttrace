"""LangGraph instrumentation.

``traced_node`` wraps a node function so that each node execution becomes a ``node`` span,
charges the step budget, and enforces the run deadline. The run context (tracer, budget,
provider, tools...) travels in ``config["configurable"]["ctx"]`` so compiled graphs can be
shared between concurrent executions.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

from langchain_core.runnables import RunnableConfig

from app.core.errors import AgentTraceError, ErrorCategory
from app.execution.budget import RunBudget
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind


class ExecutionDeadlineError(AgentTraceError):
    category = ErrorCategory.PROVIDER_TIMEOUT


class NodeContext(Protocol):
    tracer: Tracer
    budget: RunBudget
    deadline: float  # time.monotonic() deadline


def summarize_state(value: Any, max_items: int = 8) -> Any:
    """Compact preview of a state update: long lists are summarised by length."""
    if isinstance(value, dict):
        return {k: summarize_state(v, max_items) for k, v in value.items()}
    if isinstance(value, list) and len(value) > max_items:
        return [*value[:max_items], f"... (+{len(value) - max_items} more)"]
    return value


def get_ctx(config: RunnableConfig) -> Any:
    return (config.get("configurable") or {})["ctx"]


def traced_node(name: str, fn: Callable[[Any, Any], dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    def wrapper(state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
        ctx = get_ctx(config)
        with ctx.tracer.span(f"node.{name}", SpanKind.NODE, attributes={"langgraph_node": name}) as span:
            ctx.budget.charge("step")
            if time.monotonic() > ctx.deadline:
                raise ExecutionDeadlineError(
                    f"execution deadline exceeded before node {name!r}",
                    category=ErrorCategory.STEP_BUDGET_EXHAUSTED,
                    details={"node": name},
                )
            update = fn(state, ctx)
            span.set_output(summarize_state(update))
            span.set_attribute("budget", ctx.budget.snapshot())
            return update

    wrapper.__name__ = f"traced_{name}"
    return wrapper
