"""Trace/span records shared by the tracer, sinks and ingestion API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class SpanKind(StrEnum):
    AGENT = "agent"
    NODE = "node"
    LLM = "llm"
    TOOL = "tool"
    RETRIEVAL = "retrieval"
    RERANK = "rerank"
    VALIDATION = "validation"
    EVALUATION = "evaluation"
    CUSTOM = "custom"


class SpanStatus(StrEnum):
    RUNNING = "RUNNING"
    OK = "OK"
    ERROR = "ERROR"


class TraceStatus(StrEnum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"


@dataclass
class SpanRecord:
    span_id: str
    trace_id: str
    parent_span_id: str | None
    name: str
    kind: SpanKind
    sequence: int
    started_at: datetime
    status: SpanStatus = SpanStatus.RUNNING
    ended_at: datetime | None = None
    duration_ms: float | None = None
    input_preview: str | None = None
    output_preview: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    tool_name: str | None = None
    model_name: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    error_category: str | None = None
    error_message: str | None = None


@dataclass
class TraceRecord:
    trace_id: str
    agent_id: str
    agent_version: str
    name: str
    started_at: datetime
    execution_id: str | None = None
    experiment_id: str | None = None
    eval_run_id: str | None = None
    status: TraceStatus = TraceStatus.RUNNING
    ended_at: datetime | None = None
    duration_ms: float | None = None
    input_preview: str | None = None
    output_preview: str | None = None
    model_provider: str | None = None
    model_name: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    error_category: str | None = None
    error_message: str | None = None
    synthetic_fault: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
