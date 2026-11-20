"""V3 integration contract (schema 3.x). Events are validated independently at the ingestion boundary.

Unknown fields are ignored and reported, never trusted. Missing optional data stays null (unknown).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_MAJOR = "3"
HEX16 = r"^[0-9a-f]{16}$"
HEX32 = r"^[0-9a-f]{32}$"
ID = r"^[A-Za-z0-9_.:\-]{1,64}$"
TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")

Effect = Literal["read", "write", "irreversible", "unknown"]
Capability = Literal["OBSERVE", "REPLAY", "OPTIMIZE"]


class _Event(BaseModel):
    model_config = ConfigDict(extra="ignore")
    event_id: str = Field(pattern=ID)
    trace_id: str = Field(pattern=HEX32)


class RunEvent(_Event):
    type: Literal["run"]
    agent_id: str = Field(pattern=ID)
    agent_version: str = Field(default="unknown", max_length=32)
    name: str = Field(default="run", max_length=200)
    workflow_id: str | None = Field(default=None, pattern=ID)
    environment: Literal["live", "test", "sandbox", "replay", "unknown"] = "unknown"
    # "timed_out" (AD-16): the run was stopped at a deadline (e.g. by an evaluation runner)
    status: Literal["running", "completed", "failed", "cancelled", "timed_out", "unknown"] = "running"
    started_at: datetime
    ended_at: datetime | None = None
    input: Any = None
    output: Any = None
    # AD-16: set when someone other than the agent ended the run (e.g. a runner after a timeout or crash). Such a run
    # has known telemetry gaps. A client can only *lower* trust with this field, never raise it.
    closed_by: Literal["runner"] | None = None
    config_version: str | None = Field(default=None, max_length=32)
    config_hash: str | None = Field(default=None, max_length=64)
    parent_traceparent: str | None = None  # W3C traceparent of the calling span in another trace
    # label of a deliberately injected test failure (never set for observed failures)
    synthetic_fault: str | None = Field(default=None, pattern=r"^[a-z0-9_.:\-]{1,64}$")

    @field_validator("parent_traceparent")
    @classmethod
    def _tp(cls, v: str | None) -> str | None:
        if v is not None and not TRACEPARENT.match(v):
            raise ValueError("invalid W3C traceparent")
        return v


class SpanEvent(_Event):
    type: Literal["span"]
    span_id: str = Field(pattern=HEX16)
    parent_span_id: str | None = Field(default=None, pattern=HEX16)
    name: str = Field(max_length=200)
    kind: Literal["agent", "node", "llm", "tool", "retrieval", "rerank", "validation", "evaluation", "custom"] = "custom"
    actor: str | None = Field(default=None, pattern=ID)
    status: Literal["running", "ok", "error", "cancelled", "unknown"] = "ok"
    started_at: datetime
    ended_at: datetime | None = None
    input: Any = None
    output: Any = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    model: str | None = Field(default=None, max_length=128)
    tool_name: str | None = Field(default=None, max_length=64)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    error_category: str | None = Field(default=None, max_length=48)
    error_message: str | None = Field(default=None, max_length=2000)


class ToolCallEvent(_Event):
    type: Literal["tool_call"]
    span_id: str | None = Field(default=None, pattern=HEX16)
    agent_id: str | None = Field(default=None, pattern=ID)
    tool_name: str = Field(pattern=ID)
    tool_version: str | None = Field(default=None, max_length=32)
    effect: Effect = "unknown"
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: Any = None
    status: Literal["ok", "error", "blocked", "cancelled", "unknown"] = "unknown"
    attempt: int = Field(default=1, ge=1, le=100)
    idempotency_key: str | None = Field(default=None, max_length=128)
    simulated: bool | None = None
    attempted: bool = True
    applied_effect: bool | None = None
    # AS CLAIMED by the reporter: stored verbatim, never treated as verified enforcement (AD-16).
    enforcement: Literal["enforced", "observed", "none"] | None = None
    # Reference to a server-side gateway decision. Honoured only on the trusted in-process path; from any other
    # source it is ignored and counted (AD-16).
    gateway_ref: str | None = Field(default=None, max_length=64)
    error_category: str | None = Field(default=None, max_length=48)
    started_at: datetime | None = None
    ended_at: datetime | None = None


class HandoffField(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(max_length=64)
    value: Any = None
    unit: str | None = Field(default=None, max_length=32)
    source_ref: str | None = Field(default=None, max_length=128)


class HandoffEvent(_Event):
    type: Literal["handoff"]
    workflow_id: str | None = Field(default=None, pattern=ID)
    from_agent: str = Field(pattern=ID)
    to_agent: str = Field(pattern=ID)
    from_span_id: str | None = Field(default=None, pattern=HEX16)
    to_span_id: str | None = Field(default=None, pattern=HEX16)
    payload_schema: str | None = Field(default=None, max_length=64)
    fields: list[HandoffField] = Field(default_factory=list, max_length=100)
    transformations: list[str] = Field(default_factory=list, max_length=20)
    delivery: Literal["delivered", "lost", "duplicated", "unknown"] = "delivered"
    sent_at: datetime | None = None
    received_at: datetime | None = None


class Change(BaseModel):
    model_config = ConfigDict(extra="ignore")
    field: str = Field(max_length=64)
    before: Any = None
    after: Any = None


class StateTransitionEvent(_Event):
    type: Literal["state_transition"]
    span_id: str | None = Field(default=None, pattern=HEX16)
    agent_id: str | None = Field(default=None, pattern=ID)
    entity: str = Field(max_length=128)
    changes: list[Change] = Field(default_factory=list, max_length=100)
    observation: Literal["captured", "inferred"] = "captured"
    at: datetime | None = None


class LinkEvent(_Event):
    type: Literal["link"]
    from_span_id: str = Field(pattern=HEX16)
    to_span_id: str = Field(pattern=HEX16)
    to_trace_id: str | None = Field(default=None, pattern=HEX32)
    link_type: Literal["handoff", "follows_from", "retry_of", "causes"] = "follows_from"
    attributes: dict[str, Any] = Field(default_factory=dict)


class MetricEvent(_Event):
    type: Literal["metric", "evaluation"]
    span_id: str | None = Field(default=None, pattern=HEX16)
    name: str = Field(pattern=ID)
    value: float | None = None
    unit: str | None = Field(default=None, max_length=16)
    passed: bool | None = None
    details: dict[str, Any] = Field(default_factory=dict)


V3Event = Annotated[RunEvent | SpanEvent | ToolCallEvent | HandoffEvent | StateTransitionEvent | LinkEvent | MetricEvent,
                    Field(discriminator="type")]


class ToolDecl(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(pattern=ID)
    version: str | None = Field(default=None, max_length=32)
    effect: Effect = "unknown"


class AgentRegistrationIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    agent_id: str = Field(pattern=ID)
    display_name: str = Field(max_length=200)
    agent_version: str = Field(default="unknown", max_length=32)
    framework: str | None = Field(default=None, max_length=64)
    sdk_version: str | None = Field(default=None, max_length=32)
    declared_capabilities: list[Capability] = Field(default_factory=lambda: ["OBSERVE"])  # type: ignore[arg-type]
    supported_event_types: list[str] = Field(default_factory=list, max_length=20)
    tools: list[ToolDecl] = Field(default_factory=list, max_length=100)
    knobs: list[str] = Field(default_factory=list, max_length=50)
    # S1.2 (optional, additive): the source registering this agent. Omitted: the key's only authorized source.
    source: str | None = Field(default=None, pattern=ID)
