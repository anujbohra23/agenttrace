"""Explicit, bounded search space for the research agent's tunable configuration.

Every parameter the optimizer may change is declared here with its type, allowed values, the
replay boundary it crosses (synthesis-only changes can reuse checkpointed evidence) and a cost/risk
note. Anything not declared here cannot be changed by Autopilot.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.core.ids import stable_hash

SAFETY_LIMITS = {"max_tool_calls": 20, "max_llm_calls": 8, "max_followups": 2, "top_k": 10, "candidate_k": 50,
                 "max_passages": 10}


@dataclass(frozen=True)
class Param:
    name: str
    dimension: str            # prompt | retrieval | context | tool_policy
    kind: str                 # discrete | int_range | set
    values: tuple[Any, ...] = ()
    low: int | None = None
    high: int | None = None
    synthesis_only: bool = False
    cost_note: str = ""
    risk: str = "low"


SEARCH_SPACE: dict[str, Param] = {p.name: p for p in [
    Param("synthesis_instructions", "prompt", "set",
          values=("complete_all_parts", "enumerate_specifics", "quote_figures", "citation_format", "strict_abstention",
                  "prefer_authoritative"),
          synthesis_only=True, cost_note="synthesis-only: stage replay from checkpoint (~1 LLM call)"),
    Param("prompt_variant", "prompt", "discrete", values=("v1", "v2"),
          cost_note="system prompt affects planning too: full replay", risk="medium"),
    Param("retrieval_strategy", "retrieval", "discrete", values=("bm25", "dense", "hybrid", "hybrid_rerank"),
          cost_note="full replay; rerank adds ~90 ms retrieval latency"),
    Param("top_k", "retrieval", "int_range", low=3, high=SAFETY_LIMITS["top_k"], cost_note="full replay"),
    Param("candidate_k", "retrieval", "int_range", low=10, high=SAFETY_LIMITS["candidate_k"],
          cost_note="full replay; larger pools cost more rerank time"),
    Param("max_passages", "context", "int_range", low=3, high=SAFETY_LIMITS["max_passages"],
          cost_note="full replay; more passages = more prompt tokens", risk="medium"),
    Param("max_followups", "tool_policy", "int_range", low=0, high=SAFETY_LIMITS["max_followups"],
          cost_note="full replay; each follow-up adds a search and an LLM call", risk="medium"),
    Param("max_tool_calls", "tool_policy", "int_range", low=4, high=SAFETY_LIMITS["max_tool_calls"]),
    Param("max_llm_calls", "tool_policy", "int_range", low=3, high=SAFETY_LIMITS["max_llm_calls"]),
]}
DIMENSIONS = ("prompt", "retrieval", "context", "tool_policy")


def validate_change(change: dict[str, Any], allowed_dimensions: list[str]) -> list[str]:
    """Return validation errors for a proposed parameter change (empty = valid)."""
    errors = []
    for k, v in change.items():
        p = SEARCH_SPACE.get(k)
        if p is None:
            errors.append(f"{k}: not a tunable parameter")
            continue
        if p.dimension not in allowed_dimensions:
            errors.append(f"{k}: dimension '{p.dimension}' not allowed for this job")
        if p.kind == "discrete" and v not in p.values:
            errors.append(f"{k}: {v!r} not in {list(p.values)}")
        elif p.kind == "int_range" and (not isinstance(v, int) or isinstance(v, bool) or not p.low <= v <= p.high):  # type: ignore[operator]
            errors.append(f"{k}: {v!r} outside [{p.low}, {p.high}]")
        elif p.kind == "set" and (not isinstance(v, list) or any(x not in p.values for x in v)):
            errors.append(f"{k}: values must be a subset of {list(p.values)}")
    return errors


def build_candidate(baseline: dict[str, Any], change: dict[str, Any], allowed: list[str]) -> tuple[dict[str, Any] | None, list[str]]:
    """Apply a change to the baseline and validate it against the search space AND the agent schema."""
    from research_agent.config import ResearchAgentConfig

    errors = validate_change(change, allowed)
    if errors:
        return None, errors
    try:
        cfg = ResearchAgentConfig.model_validate({**baseline, **change}).model_dump(mode="json")
    except ValidationError as exc:
        return None, [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
    if cfg["top_k"] > cfg["candidate_k"]:
        return None, ["top_k must not exceed candidate_k"]
    return cfg, []


def is_synthesis_only(baseline: dict[str, Any], candidate: dict[str, Any]) -> bool:
    changed = {k for k in set(baseline) | set(candidate) if baseline.get(k) != candidate.get(k)}
    return bool(changed) and all(SEARCH_SPACE.get(k) and SEARCH_SPACE[k].synthesis_only for k in changed)


RANKING_FIELDS = {"retrieval_strategy", "candidate_k"}


def retrieval_only(baseline: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """True when only ranking-affecting fields change: a retrieval-probe (no LLM) can measure it.
    (top_k is excluded: it changes what reaches the LLM, not the ranking.)"""
    changed = {k for k in set(baseline) | set(candidate) if baseline.get(k) != candidate.get(k)}
    return bool(changed) and changed <= RANKING_FIELDS


def estimate_case_cost(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Rough per-case cost of evaluating a candidate (local qwen2.5-7b on an M-series Mac)."""
    if is_synthesis_only(baseline, candidate):
        return {"mode": "stage_synthesis", "llm_calls": 1, "seconds": 12}
    if retrieval_only(baseline, candidate):
        return {"mode": "retrieval_probe", "llm_calls": 0, "seconds": 0.5}
    return {"mode": "full", "llm_calls": 3, "seconds": 26}


def config_hash(cfg: dict[str, Any]) -> str:
    return stable_hash(cfg)


def describe() -> list[dict[str, Any]]:
    return [{"name": p.name, "dimension": p.dimension, "kind": p.kind, "values": list(p.values), "low": p.low,
             "high": p.high, "synthesis_only": p.synthesis_only, "cost_note": p.cost_note, "risk": p.risk}
            for p in SEARCH_SPACE.values()]
