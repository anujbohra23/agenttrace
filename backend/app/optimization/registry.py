"""Registry of optimization adapters (installed from repository code only).

Every agent that can be optimized registers one ``OptimizationAdapter``. The adapter declares its strategy:

* ``grid``: the shared knob-search core (``app/v3/optimize.py``) drives candidate generation, sandbox
  evaluation, holdout pairing and release gates (refund agent, finance workflow);
* ``autopilot_v2``: the research agent's LangGraph Autopilot generates and evaluates candidates (LLM
  hypotheses, target-first replays, stage-scoped synthesis replay); the shared contracts still apply to job
  control, cancellation, events, release decisions and promotion.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.optimization.release import ReleasePolicy

Strategy = Literal["grid", "autopilot_v2"]


@dataclass(frozen=True)
class OptimizationAdapter:
    agent_id: str
    strategy: Strategy
    # None = not release-gated; promotion follows the strategy's own policy (V2 behaviour preserved)
    release_policy: ReleasePolicy | None
    queue_kind: str  # durable job-queue kind that executes this adapter's jobs
    auto_resume: bool  # resume after a worker crash without a human (only for side-effect-free sandbox runs)
    max_attempts: int = 3
    description: str = ""


_ADAPTERS: dict[str, OptimizationAdapter] = {}


def install(a: OptimizationAdapter) -> None:
    _ADAPTERS[a.agent_id] = a


def get(agent_id: str) -> OptimizationAdapter | None:
    _ensure()
    return _ADAPTERS.get(agent_id)


def all_adapters() -> list[OptimizationAdapter]:
    _ensure()
    return list(_ADAPTERS.values())


def release_policy(agent_id: str) -> ReleasePolicy | None:
    a = get(agent_id)
    return a.release_policy if a else None


def describe(agent_id: str) -> dict[str, Any] | None:
    a = get(agent_id)
    if a is None:
        return None
    return {"agent_id": a.agent_id, "strategy": a.strategy, "queue_kind": a.queue_kind, "auto_resume": a.auto_resume,
            "release_gated": a.release_policy is not None,
            "release_policy": a.release_policy.model_dump(mode="json") if a.release_policy else None,
            "release_policy_hash": a.release_policy.content_hash() if a.release_policy else None,
            "description": a.description}


def _ensure() -> None:
    from app.v3.adapters_install import install_all

    install_all()
