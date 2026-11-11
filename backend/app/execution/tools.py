"""Typed, traced, budgeted tool execution.

Agents never call tool functions directly; they go through ``ToolRegistry.call`` which:
* opens a ``tool`` span (tool name, validated args, result preview),
* charges the tool-call budget,
* validates arguments against the tool's Pydantic model (-> tool_argument_validation),
* detects identical repeated calls (-> repeated_loop after ``repeat_limit``),
* enforces a per-tool timeout (-> tool_timeout),
* validates the tool's output against its output model (-> tool_exception, malformed),
* lets a fault injector deliberately perturb calls (synthetic failures, always labelled).
"""

from __future__ import annotations

import contextvars
import json
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app.core.errors import ErrorCategory, RepeatedLoopError, ToolArgumentError, ToolError, ToolTimeoutError
from app.execution.budget import RunBudget
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind

_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agenttrace-tool")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    output_model: type[BaseModel]
    fn: Callable[[Any], dict[str, Any]]
    timeout_s: float = 10.0


class ToolFaultHook(Protocol):
    def before_tool(self, name: str, args: dict[str, Any]) -> None: ...
    def after_tool(self, name: str, output: dict[str, Any]) -> dict[str, Any]: ...


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec], tracer: Tracer, budget: RunBudget,
                 fault: ToolFaultHook | None = None, repeat_limit: int = 2) -> None:
        self.specs = {s.name: s for s in specs}
        self.tracer = tracer
        self.budget = budget
        self.fault = fault
        self.repeat_limit = repeat_limit
        self.call_counts: Counter[str] = Counter()
        self.history: list[dict[str, Any]] = []

    def describe(self) -> list[dict[str, Any]]:
        return [{"name": s.name, "description": s.description, "args_schema": s.args_model.model_json_schema()}
                for s in self.specs.values()]

    def call(self, name: str, args: dict[str, Any]) -> Any:
        spec = self.specs.get(name)
        with self.tracer.span(f"tool.{name}", SpanKind.TOOL, tool_name=name, input=args,
                              attributes={"timeout_s": spec.timeout_s if spec else None}) as span:
            if spec is None:
                raise ToolArgumentError(f"unknown tool {name!r}", details={"available": sorted(self.specs)})
            self.budget.charge("tool")
            try:
                parsed = spec.args_model.model_validate(args)
            except ValidationError as exc:
                raise ToolArgumentError(f"invalid arguments for {name}: {exc.error_count()} error(s)",
                                        details={"errors": json.loads(exc.json())[:5]}) from exc
            key = f"{name}:{json.dumps(parsed.model_dump(mode='json'), sort_keys=True)}"
            self.call_counts[key] += 1
            n = self.call_counts[key]
            span.set_attribute("identical_call_count", n)
            if n > 1:
                span.set_attribute("repeated_call", True)
            if n > self.repeat_limit:
                raise RepeatedLoopError(
                    f"{name} called {n} times with identical arguments",
                    details={"tool": name, "count": n, "limit": self.repeat_limit},
                )
            if self.fault is not None:
                self.fault.before_tool(name, parsed.model_dump())
            ctx = contextvars.copy_context()  # keep the current span as parent inside the worker thread
            future = _EXECUTOR.submit(ctx.run, spec.fn, parsed)
            try:
                raw = future.result(timeout=spec.timeout_s)
            except FutureTimeout as exc:
                future.cancel()
                raise ToolTimeoutError(f"{name} exceeded its {spec.timeout_s}s timeout",
                                       details={"timeout_s": spec.timeout_s}) from exc
            except (ToolError, ToolArgumentError):
                raise
            except Exception as exc:
                raise ToolError(f"{name} raised {type(exc).__name__}: {exc}") from exc
            if self.fault is not None:
                raw = self.fault.after_tool(name, raw)
            try:
                out = spec.output_model.model_validate(raw)
            except ValidationError as exc:
                raise ToolError(
                    f"{name} returned a malformed result ({exc.error_count()} schema error(s))",
                    category=ErrorCategory.TOOL_EXCEPTION,
                    details={"malformed_output": True, "errors": json.loads(exc.json())[:5]},
                ) from exc
            span.set_output(out.model_dump(mode="json"))
            self.history.append({"tool": name, "args": parsed.model_dump(mode="json")})
            return out
