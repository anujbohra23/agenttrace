"""Generalized, side-effect-isolated replay.

A trusted ReplaySpec (installed by code) declares an agent's ordered stages, which stage each knob affects,
and how to execute a replay in a sandbox. Replays never touch live services: every replay runs in a fresh
disposable environment (``environment="replay"``) and is linked to its source trace (``replay_of``).

Checkpoint invalidation: a replay starts at the earliest stage affected by either the requested start
stage or any changed knob; every stage from there on is re-executed (fan-out: all downstream checkpoints
are invalid), earlier stages reuse the recorded handoffs of the source trace.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from app.core.ids import new_id
from app.db.models import Span, Trace, TraceLink
from app.db.session import session_scope
from app.v3 import configs
from app.v3.capabilities import effective_capability


class ReplayUnavailable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ReplayRequestError(Exception):
    pass


@dataclass(frozen=True)
class ReplaySpec:
    agent_id: str
    stages: tuple[str, ...]
    knob_stage: dict[str, str]
    # stage -> payload schema of the handoff that checkpoints that stage's output
    checkpoints: dict[str, str] = field(default_factory=dict)
    execute: Callable[..., dict[str, Any]] | None = None  # (factory, source, config, plan) -> {"trace_id", "outcome"}


_SPECS: dict[str, ReplaySpec] = {}


def install(spec: ReplaySpec) -> None:
    _SPECS[spec.agent_id] = spec


def get_spec(agent_id: str) -> ReplaySpec | None:
    return _SPECS.get(agent_id)


def make_plan(spec: ReplaySpec, original: dict[str, Any], overrides: dict[str, Any], from_stage: str | None,
              available_checkpoints: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if from_stage is not None and from_stage not in spec.stages:
        raise ReplayRequestError(f"unknown stage {from_stage!r}; stages are {list(spec.stages)}")
    changed = {k: v for k, v in overrides.items() if original.get(k) != v}
    reasons = []
    if from_stage:
        start = spec.stages.index(from_stage)
        reasons.append(f"requested start at {from_stage}")
    elif changed:  # start at the earliest stage a changed knob affects
        start = len(spec.stages) - 1
    else:
        start = 0
        reasons.append("no knob changes and no start stage: full replay")
    for k in changed:
        st = spec.knob_stage.get(k)
        if st is None:  # knob not mapped to a stage: conservatively replay everything
            start = 0
            reasons.append(f"{k} is not stage-scoped: full replay")
        elif spec.stages.index(st) <= start:
            start = spec.stages.index(st)
            reasons.append(f"{k} changed and affects {st}: its checkpoint and everything downstream are invalid")
    # reused stages need a recorded checkpoint; otherwise fall back to the earliest missing one
    for i in range(start):
        st = spec.stages[i]
        if spec.checkpoints.get(st) not in available_checkpoints:
            reasons.append(f"no recorded checkpoint for {st}: re-executing from there")
            start = i
            break
    return {"start_stage": spec.stages[start], "reused": list(spec.stages[:start]),
            "invalidated": list(spec.stages[start:]), "changed_knobs": changed, "reasons": reasons,
            "checkpoints": {spec.checkpoints[s]: available_checkpoints[spec.checkpoints[s]]
                            for s in spec.stages[:start]}}


def replay(factory: Any, trace_id: str, *, overrides: dict[str, Any] | None = None, from_stage: str | None = None,
           actor: str = "local-user") -> dict[str, Any]:
    from app.v3.adapters_install import install_all

    install_all()
    overrides = dict(overrides or {})
    with session_scope(factory) as s:
        tr = s.get(Trace, trace_id)
        if tr is None:
            raise LookupError("trace not found")
        agent_id, config, attrs = tr.agent_id, dict(tr.config or {}), dict(tr.attributes or {})
        from app.db.models import Handoff

        hs: dict[str, dict[str, Any]] = {
            h.payload_schema: {"id": h.id, "fields": list(h.fields or [])}
            for h in s.scalars(select(Handoff).where(Handoff.trace_id == trace_id).order_by(Handoff.sent_at))
            if h.payload_schema}
        src_root = s.scalar(select(Span.id).where(Span.trace_id == trace_id, Span.parent_span_id.is_(None)))
    spec = get_spec(agent_id)
    cspec = configs.get(agent_id)
    if spec is None or spec.execute is None or cspec is None:
        _level, notes = effective_capability(agent_id, ["REPLAY"])
        raise ReplayUnavailable(next((n for n in notes if n.startswith("REPLAY")), f"no replay adapter for {agent_id}"))
    try:
        cfg = cspec.model.model_validate({**config, **overrides}).model_dump(mode="json")
    except ValidationError as exc:
        raise ReplayRequestError(f"invalid overrides: {exc.errors(include_url=False)[:3]}") from exc
    if not attrs.get("case_key"):
        raise ReplayUnavailable("source trace has no frozen case reference; cannot reconstruct its environment")
    plan = make_plan(spec, config, overrides, from_stage, hs)
    source = {"trace_id": trace_id, "attributes": attrs, "config": config}
    res = spec.execute(factory, source, cfg, plan)
    with session_scope(factory) as s:
        new_root = s.scalar(select(Span.id).where(Span.trace_id == res["trace_id"], Span.parent_span_id.is_(None)))
        if new_root and src_root:
            s.add(TraceLink(id=new_id(), trace_id=res["trace_id"], from_span_id=new_root, to_span_id=src_root,
                            to_trace_id=trace_id, link_type="replay_of", source="replay",
                            event_id=f"replay-{res['trace_id']}", schema_version="3.0",
                            attributes={"actor": actor, "plan": {k: v for k, v in plan.items() if k != "checkpoints"}}))
    return {"replay_trace_id": res["trace_id"], "source_trace_id": trace_id, "agent_id": agent_id,
            "environment": "replay", "plan": {k: v for k, v in plan.items() if k != "checkpoints"},
            "config": cfg, "original_outcome": attrs.get("outcome"), "replay_outcome": res.get("outcome"),
            "notes": res.get("notes", [])}
