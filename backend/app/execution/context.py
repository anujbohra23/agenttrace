"""Per-execution context visible to agent runners (checkpoint sink, replay plan)."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ExecutionContext:
    execution_id: str
    trace_id: str
    # Called by agents with a named stage snapshot; persisted as a ReplayCheckpoint.
    save_checkpoint: Callable[[str, dict[str, Any], str], None] | None = None
    # Stage-scoped replay: resume from this checkpoint state instead of running upstream stages.
    resume_state: dict[str, Any] | None = None
    provenance: dict[str, Any] = field(default_factory=dict)


current_execution: ContextVar[ExecutionContext | None] = ContextVar("agenttrace_execution", default=None)
