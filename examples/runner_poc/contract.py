"""Run contract between a runner and the control plane (POC subset of RFC §4.3).

Every model forbids unknown fields, so a misspelt or unexpected key fails loudly instead of being ignored.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Effect = Literal["read", "write", "irreversible", "unknown"]
# `live` exists only so that a request for it can be refused explicitly. The POC never executes a live tool.
ToolMode = Literal["fixture", "fixture_http_500", "sandbox", "deny", "live"]
RunStatus = Literal["completed", "failed", "refused"]
RUNNER_VERSION = "runner-poc/0.1"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolDecl(_Strict):
    name: str
    effect: Effect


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


class RunRequest(_Strict):
    run_id: str
    entrypoint: str
    case: Case
    config: RunConfig
    config_hash: str
    tool_modes: dict[str, ToolMode]
    attempt: int = 1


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
    evidence: dict[str, Any] = Field(default_factory=dict)


class RunError(_Strict):
    category: str
    message: str


class RunResult(_Strict):
    run_id: str
    case_id: str
    config_name: str
    config_hash: str
    entrypoint: str
    status: RunStatus
    output: dict[str, Any] | None = None
    error: RunError | None = None
    trace_id: str | None = None
    synthetic_fault: str | None = None
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    policy_findings: list[PolicyRecord] = Field(default_factory=list)
    effects: dict[str, Any] | None = None  # sandbox ground truth (generic adapter only)
    fixture: dict[str, Any] | None = None  # what the local search fixture actually served (ReAct only)
    metrics: list[Metric] = Field(default_factory=list)
    passed: bool | None = None  # None = not scorable (failed or refused run), never counted as a pass
    outcome: str | None = None  # short reason for the score, e.g. "tool_failure", "refused"
    refusal_reasons: list[str] = Field(default_factory=list)
    started_at: str
    ended_at: str
    wall_clock_s: float
    runner_version: str = RUNNER_VERSION


def config_hash(cfg: RunConfig) -> str:
    """sha256 of the canonical JSON of the config (key order and whitespace never change the hash)."""
    canon = json.dumps(cfg.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()
