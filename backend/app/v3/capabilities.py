"""Trusted adapter registry and effective-capability computation.

An agent may *declare* any capability; the server grants only what trusted code installed in this
repository supports. REPLAY needs a registered replay adapter for that exact agent; OPTIMIZE also needs
an optimizer adapter with typed knobs. Nothing in an ingested payload can add an adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LEVELS = ("OBSERVE", "REPLAY", "OPTIMIZE")


@dataclass(frozen=True)
class TrustedAdapter:
    adapter_id: str
    agent_id: str
    kind: str  # replay | optimizer
    description: str
    environment: str  # e.g. "sandbox: SimulatedOrderService (disposable)"
    side_effects: str  # what the adapter can touch
    knobs: tuple[str, ...] = field(default_factory=tuple)


_ADAPTERS: dict[str, TrustedAdapter] = {}


def install(adapter: TrustedAdapter) -> None:
    """Called only from code in this repository at import time (never from request data)."""
    _ADAPTERS[adapter.adapter_id] = adapter


def get_adapter(adapter_id: str | None) -> TrustedAdapter | None:
    return _ADAPTERS.get(adapter_id) if adapter_id else None


def adapters_for(agent_id: str) -> list[TrustedAdapter]:
    return [a for a in _ADAPTERS.values() if a.agent_id == agent_id]


def effective_capability(agent_id: str, declared: list[str]) -> tuple[str, list[str]]:
    """Return (effective level, human-readable reasons). The level never exceeds what is declared."""
    notes: list[str] = []
    replay = next((a for a in adapters_for(agent_id) if a.kind == "replay"), None)
    optim = next((a for a in adapters_for(agent_id) if a.kind == "optimizer"), None)
    level = "OBSERVE"
    if "REPLAY" in declared or "OPTIMIZE" in declared:
        if replay is None:
            notes.append("REPLAY unavailable: no trusted replay adapter is installed for this agent "
                         "(needs a simulator/sandbox environment, a state snapshot contract and tool isolation)")
        else:
            level = "REPLAY"
    if "OPTIMIZE" in declared:
        if level != "REPLAY":
            notes.append("OPTIMIZE unavailable: optimization requires replay first")
        elif optim is None or not optim.knobs:
            notes.append("OPTIMIZE unavailable: no trusted optimizer adapter with typed configuration knobs")
        else:
            level = "OPTIMIZE"
    if level == "OBSERVE":
        notes.append("OBSERVE: traces, tool calls, handoffs, state changes and policy checks on recorded evidence")
    return level, notes


def describe(agent_id: str) -> list[dict[str, Any]]:
    return [{"adapter_id": a.adapter_id, "kind": a.kind, "description": a.description,
             "environment": a.environment, "side_effects": a.side_effects, "knobs": list(a.knobs)}
            for a in adapters_for(agent_id)]


# ---- adapters shipped with this repository ------------------------------------------------------------
install(TrustedAdapter(
    "research_replay", "research_agent", "replay",
    "Full and stage-scoped (synthesis) replay of the research agent over the frozen corpus",
    "local: frozen corpus + local Ollama model", "none (read-only corpus tools)"))
install(TrustedAdapter(
    "research_optimizer", "research_agent", "optimizer",
    "Prompt-instruction, retrieval and context knobs evaluated on kestrel-qa",
    "local: frozen corpus + local Ollama model", "none",
    knobs=("synthesis_instructions", "prompt_variant", "retrieval_strategy", "top_k", "candidate_k", "max_passages",
           "max_followups")))
