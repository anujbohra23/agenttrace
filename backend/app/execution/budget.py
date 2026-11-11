"""Hard execution budgets. Exceeding any limit raises ``BudgetExhaustedError``."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from app.core.errors import BudgetExhaustedError


@dataclass
class RunBudget:
    max_steps: int = 12
    max_tool_calls: int = 12
    max_llm_calls: int = 6
    steps: int = 0
    tool_calls: int = 0
    llm_calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def charge(self, kind: str) -> None:
        with self._lock:
            if kind == "step":
                self.steps += 1
                used, limit = self.steps, self.max_steps
            elif kind == "tool":
                self.tool_calls += 1
                used, limit = self.tool_calls, self.max_tool_calls
            elif kind == "llm":
                self.llm_calls += 1
                used, limit = self.llm_calls, self.max_llm_calls
            else:
                raise ValueError(f"unknown budget kind {kind!r}")
        if used > limit:
            raise BudgetExhaustedError(
                f"{kind} budget exhausted ({used} > {limit})",
                details={"kind": kind, "used": used, "limit": limit},
            )

    def snapshot(self) -> dict[str, int]:
        return {
            "steps": self.steps, "max_steps": self.max_steps,
            "tool_calls": self.tool_calls, "max_tool_calls": self.max_tool_calls,
            "llm_calls": self.llm_calls, "max_llm_calls": self.max_llm_calls,
        }
