"""Run contract between the runner (parent), the case worker (child) and, later, the control plane.

Every model forbids unknown fields, so a misspelt or unexpected key fails loudly instead of being ignored.

Trust model: the parent process is trusted runner code. The child process runs agent code and is NOT trusted.
Everything the child reports (output, tool records, effects, fixture counters) is a *claim*, recorded under
``reported_*`` names. Status, timing, isolation and provenance are always set by the parent.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Effect = Literal["read", "write", "irreversible", "unknown"]
# `live` exists only so that a request for it can be refused explicitly. The runner never executes a live tool.
ToolMode = Literal["fixture", "fixture_http_500", "sandbox", "deny", "live"]
Virtualization = Literal["injected", "network_fixture", "none"]
RunStatus = Literal["completed", "failed", "timeout", "refused"]
MetricKind = Literal["quality", "safety", "evidence"]
IsolationLevel = Literal["dev_guard", "declared_container", "container", "hosted_sandbox"]
TRACE_ID = r"^[0-9a-f]{32}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolDecl(_Strict):
    name: str
    effect: Effect
    # How the runner can control this tool: tools passed into the agent ("injected"), tools reached over the
    # network that can be redirected to a local fixture ("network_fixture"), or not at all ("none").
    virtualization: Virtualization = "injected"


class Case(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    input: dict[str, Any]
    expected: dict[str, Any] = Field(default_factory=dict)
    tool_modes: dict[str, ToolMode] = Field(default_factory=dict)
    fixtures: dict[str, Any] = Field(default_factory=dict)  # per-tool canned responses for `fixture` mode
    note: str | None = None


class RunConfig(_Strict):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    entrypoint: str
    settings: dict[str, Any] = Field(default_factory=dict)


class Isolation(_Strict):
    """What isolation the run actually had. This runner never verifies a sandbox: ``verified`` is always False."""

    level: IsolationLevel
    verified: bool = False
    mechanisms: list[str]
    declared_by: Literal["runner"] = "runner"
    notes: str


class RunRequest(_Strict):
    run_id: str
    evaluation_id: str
    entrypoint: str
    case: Case
    config: RunConfig
    config_hash: str
    tool_modes: dict[str, ToolMode]
    trace_id: str = Field(pattern=TRACE_ID)  # pre-allocated by the parent so it can close the trace if the child dies
    repeat_index: int = Field(default=0, ge=0, le=99)
    attempt: int = 1
    deadline_s: float = Field(default=120.0, ge=1.0, le=900.0)
    grace_s: float = Field(default=5.0, ge=0.5, le=60.0)
    run_attributes: dict[str, Any] = Field(default_factory=dict)  # provenance recorded on the trace's root span


class ToolCallRecord(_Strict):
    tool: str
    effect: Effect
    mode: ToolMode | None  # None: observed from the agent's own instrumentation (e.g. the ReAct agent's search)
    attempt: int = 1
    status: Literal["ok", "error", "blocked", "cancelled", "unknown"]
    applied_effect: bool | None
    simulated: bool | None = None


class PolicyRecord(_Strict):
    policy_id: str
    result: str
    message: str | None = None


class Metric(_Strict):
    name: str
    value: float | bool | None  # None = could not be evaluated (unknown), never silently 0
    kind: MetricKind = "quality"
    evidence: dict[str, Any] = Field(default_factory=dict)


class RunError(_Strict):
    category: str
    message: str


class CaseOutput(_Strict):
    """What the child writes back. Every field is an untrusted claim made by agent-side code."""

    output: dict[str, Any] | None = None
    trace_id: str | None = None
    synthetic_fault: str | None = None
    reported_fixture: dict[str, Any] | None = None
    reported_effects: dict[str, Any] | None = None
    reported_tool_records: list[ToolCallRecord] = Field(default_factory=list)
    delivery_failed: bool = False
    error: RunError | None = None


class RunResult(_Strict):
    run_id: str
    evaluation_id: str
    case_id: str
    config_name: str
    config_hash: str
    entrypoint: str
    entrypoint_version: str
    agent_version: str
    repeat_index: int = 0
    status: RunStatus
    output: dict[str, Any] | None = None
    error: RunError | None = None
    trace_id: str | None = None
    synthetic_fault: str | None = None
    # Read back from AgentTrace. They were reported by the child's SDK, so they are claims too, but they are what
    # AgentTrace persisted and what its policies evaluated.
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    policy_findings: list[PolicyRecord] = Field(default_factory=list)
    # Reported by the child process; never treated as verified enforcement evidence.
    reported_effects: dict[str, Any] | None = None
    reported_fixture: dict[str, Any] | None = None
    metrics: list[Metric] = Field(default_factory=list)
    passed: bool | None = None  # None = not scorable (failed/timeout/refused/incomplete), never counted as a pass
    outcome: str | None = None
    refusal_reasons: list[str] = Field(default_factory=list)
    # process facts, set by the parent
    pid: int | None = None
    exit_code: int | None = None
    signal: str | None = None
    stderr_tail: str | None = None  # capped and redacted
    terminal_event_sent_by_runner: bool = False
    # E1: how the agent's telemetry reached AgentTrace ("relay": through the supervisor's loopback relay under the
    # runner key; "direct": the agent process sent it itself; "none": refused, nothing ran or was sent) and what the
    # relay observed (supervisor facts).
    telemetry_path: Literal["relay", "direct", "none"] = "direct"
    relay_stats: dict[str, Any] | None = None
    isolation: Isolation
    started_at: str
    ended_at: str
    wall_clock_s: float
    runner_version: str
    sdk_version: str
    python_version: str
    platform: str
    cases_hash: str | None = None


def canonical_hash(value: Any) -> str:
    """sha256 of canonical JSON (key order and whitespace never change the hash)."""
    canon = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


def config_hash(cfg: RunConfig) -> str:
    return canonical_hash(cfg.model_dump(mode="json"))
