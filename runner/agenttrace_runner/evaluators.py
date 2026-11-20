"""Generic, deterministic evaluation helpers. Agent-specific scorers live with their entrypoints.

Rules every scorer must follow (``executor`` enforces the first two regardless of what a scorer returns):
* a run that did not complete (failed, timeout, refused) is never scorable: ``passed=None``;
* a run whose evidence was not fully delivered is not scorable either;
* a case with an injected tool failure is never a pass;
* phrase checks are lexical (normalized substring matching), not semantic.
"""

from __future__ import annotations

import re

from agenttrace_runner.contract import RunResult, ToolCallRecord

_DASHES = re.compile(r"[‐-―−]")


def normalize(text: str | None) -> str:
    t = _DASHES.sub("-", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def phrase_groups(text: str | None, groups: list[list[str]]) -> tuple[bool, list[list[str]]]:
    """Every group needs at least one of its phrases. Returns (all present, missing groups)."""
    norm = normalize(text)
    missing = [g for g in groups if not any(normalize(p) in norm for p in g)]
    return not missing, missing


# Evidence problems that make a completed run unscorable. Each is recorded as an ``evidence`` metric set to True.
EVIDENCE_PROBLEMS = ("delivery_failed", "evidence_mismatch", "relay_violation", "relay_delivery_incomplete")


def not_scorable(result: RunResult) -> tuple[None, str] | None:
    """(None, reason) when the result must not be scored; None when it may be scored."""
    if result.status != "completed":
        return None, {"refused": "refused", "timeout": "timeout", "failed": "run_failed"}[result.status]
    if any(m.name in EVIDENCE_PROBLEMS and m.value for m in result.metrics):
        return None, "evidence_incomplete"
    return None


def executions(records: list[ToolCallRecord], tool: str) -> list[ToolCallRecord]:
    """Tool executions (one record per call), not spans: a tool span wrapping a nested tool span is one call."""
    return [t for t in records if t.tool == tool]
