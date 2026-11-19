"""Configuration registry: immutable versions, an active pointer and an audit trail.

* Versions are insert-only. The same config (by hash) is registered once and reused.
* Activation changes only the ``agent_active_configs`` pointer, guarded by optimistic concurrency
  (``expected_revision``) and a row lock, so two concurrent promotions cannot silently overwrite each other.
* Rollback may only target a version that was previously active (approved).
* Existing executions keep their own config snapshot; only future executions are affected.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import AgentActiveConfig, AgentConfigVersion, ConfigAuditEvent
from app.execution.agents import get_agent
from app.execution.service import ExecutionRequestError

ACTIVATING_EVENTS = ("baseline_activated", "promoted", "rolled_back")

log = logging.getLogger(__name__)


class ConcurrencyConflict(ExecutionRequestError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=409)


def _spec(agent_id: str) -> tuple[Any, str, Any] | None:
    """(config model, agent version, provenance fn | None) from the execution catalog or V3 config specs."""
    agent = get_agent(agent_id)
    if agent is not None:
        return agent.config_model, agent.version, agent.provenance
    from app.v3 import configs

    spec = configs.get(agent_id)
    return (spec.model, spec.version, None) if spec else None


def _validate(agent_id: str, config: dict[str, Any]) -> dict[str, Any]:
    spec = _spec(agent_id)
    if spec is None:
        raise ExecutionRequestError(f"unknown agent {agent_id!r}", status_code=404)
    try:
        return spec[0].model_validate(config).model_dump(mode="json")
    except ValidationError as exc:
        raise ExecutionRequestError("invalid configuration", details=exc.errors(include_url=False)) from exc


def _prompt_hashes(agent_id: str, config: dict[str, Any]) -> dict[str, Any]:
    spec = _spec(agent_id)
    assert spec is not None
    model, _, provenance = spec
    if provenance is None:
        return {}
    return dict(provenance(model.model_validate(config)).get("prompt_hashes", {}))


def _lock(session: Session, agent_id: str) -> None:
    """Serialize registry writes per agent (transaction-scoped, re-entrant): version numbering and first-boot
    baseline creation are read-then-write and would otherwise race."""
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"agenttrace-registry:{agent_id}"})


def lock_agent(session: Session, agent_id: str) -> None:
    """Public form of ``_lock``: serialize a read-check-write sequence (e.g. approving a recommendation) with every
    other registry write for this agent, until the transaction ends."""
    _lock(session, agent_id)


def validate_config(agent_id: str, config: dict[str, Any]) -> dict[str, Any]:
    """Public form of ``_validate``: the same validation (and error) ``register_version`` applies."""
    return _validate(agent_id, config)


def find_version(session: Session, agent_id: str, config: dict[str, Any]) -> AgentConfigVersion | None:
    """Read-only: the existing version whose (validated) content equals ``config``, as ``register_version`` would
    find it, or None. Never inserts. Raises ``ExecutionRequestError`` for an invalid config, as registration would."""
    cfg = _validate(agent_id, config)
    return session.scalar(select(AgentConfigVersion).where(AgentConfigVersion.agent_id == agent_id,
                                                           AgentConfigVersion.config_hash == stable_hash(cfg)))


def register_version(session: Session, agent_id: str, config: dict[str, Any], *, source: str, actor: str,
                     parent_id: str | None = None, job_id: str | None = None, note: str | None = None,
                     evaluation_refs: dict[str, Any] | None = None) -> tuple[AgentConfigVersion, bool]:
    cfg = _validate(agent_id, config)
    _lock(session, agent_id)
    h = stable_hash(cfg)
    existing = session.scalar(select(AgentConfigVersion).where(AgentConfigVersion.agent_id == agent_id,
                                                               AgentConfigVersion.config_hash == h))
    if existing is not None:
        return existing, False
    spec = _spec(agent_id)
    assert spec is not None
    nxt = (session.scalar(select(func.max(AgentConfigVersion.version))
                          .where(AgentConfigVersion.agent_id == agent_id)) or 0) + 1
    v = AgentConfigVersion(id=new_id(), agent_id=agent_id, version=nxt, parent_id=parent_id, config=cfg,
                           config_hash=h, prompt_hashes=_prompt_hashes(agent_id, cfg), agent_version=spec[1],
                           source=source, source_job_id=job_id, evaluation_refs=evaluation_refs or {}, note=note,
                           created_by=actor)
    session.add(v)
    session.flush()
    session.add(ConfigAuditEvent(agent_id=agent_id, event="registered", to_version_id=v.id, actor=actor,
                                 reason=note, job_id=job_id))
    return v, True


def ensure_baseline(session: Session, agent_id: str) -> None:
    """First boot: register the agent's default config as version 1 and activate it."""
    spec = _spec(agent_id)
    if spec is None:
        return
    _lock(session, agent_id)
    if session.get(AgentActiveConfig, agent_id, populate_existing=True) is not None:
        return
    v, _ = register_version(session, agent_id, spec[0]().model_dump(mode="json"), source="baseline",
                            actor="system", note="default configuration at registry creation")
    session.add(AgentActiveConfig(agent_id=agent_id, version_id=v.id, revision=1))
    session.add(ConfigAuditEvent(agent_id=agent_id, event="baseline_activated", to_version_id=v.id, actor="system",
                                 reason="initial active configuration"))
    session.flush()


def get_active(session: Session, agent_id: str) -> tuple[AgentActiveConfig, AgentConfigVersion] | None:
    act = session.get(AgentActiveConfig, agent_id)
    if act is None:
        return None
    v = session.get(AgentConfigVersion, act.version_id)
    assert v is not None
    return act, v


def _activate(session: Session, agent_id: str, version_id: str, expected_revision: int, *, event: str, actor: str,
              reason: str | None, job_id: str | None) -> AgentActiveConfig:
    act = session.scalar(select(AgentActiveConfig).where(AgentActiveConfig.agent_id == agent_id).with_for_update())
    if act is None:
        raise ExecutionRequestError("agent has no active configuration", status_code=404)
    if act.revision != expected_revision:
        raise ConcurrencyConflict(
            f"active configuration changed (revision {act.revision}, expected {expected_revision}); reload and retry")
    target = session.get(AgentConfigVersion, version_id)
    if target is None or target.agent_id != agent_id:
        raise ExecutionRequestError("unknown configuration version", status_code=404)
    if act.version_id == version_id:
        raise ExecutionRequestError("version is already active", status_code=409)
    previous = act.version_id
    act.version_id, act.revision, act.updated_at = version_id, act.revision + 1, datetime.now(UTC)
    session.add(ConfigAuditEvent(agent_id=agent_id, event=event, from_version_id=previous, to_version_id=version_id,
                                 actor=actor, reason=reason, job_id=job_id))
    session.flush()
    return act


def promote(session: Session, agent_id: str, version_id: str, *, expected_revision: int, actor: str,
            reason: str | None = None, job_id: str | None = None) -> AgentActiveConfig:
    """Activate a version. Release-gated agents additionally need an ELIGIBLE release-gate decision for
    exactly this version, measured against the currently active version, under the current release policy.
    Rollback (to a previously approved version) does not go through this gate."""
    from app.optimization.release import PromotionBlocked, guard_promotion

    current = get_active(session, agent_id)
    try:
        guard_promotion(session, agent_id, version_id, active_version_id=current[1].id if current else None)
    except PromotionBlocked as exc:
        # the caller's transaction is rolled back on this error: record the refusal in its own transaction.
        # Bounded wait: if a row it references is still uncommitted in the caller's transaction, give up on the
        # audit row rather than deadlock; the refusal itself is returned either way.
        try:
            with Session(bind=session.get_bind()) as audit:
                audit.execute(text("SET LOCAL lock_timeout = '2s'"))
                audit.add(ConfigAuditEvent(agent_id=agent_id, event="promotion_blocked", to_version_id=version_id,
                                           actor=actor, reason=f"{exc.code}: {exc.message}"[:2000], job_id=job_id))
                audit.commit()
        except Exception:  # never let audit failure turn a refusal into an error or a hang
            log.exception("could not record promotion_blocked audit event", extra={"agent_id": agent_id})
        raise ExecutionRequestError(exc.message, status_code=409,
                                    details={"code": exc.code, "release_decision_id": exc.decision_id}) from exc
    return _activate(session, agent_id, version_id, expected_revision, event="promoted", actor=actor,
                     reason=reason, job_id=job_id)


def rollback(session: Session, agent_id: str, to_version_id: str, *, expected_revision: int, actor: str,
             reason: str | None = None) -> AgentActiveConfig:
    was_active = session.scalar(select(func.count()).select_from(ConfigAuditEvent).where(
        ConfigAuditEvent.agent_id == agent_id, ConfigAuditEvent.to_version_id == to_version_id,
        ConfigAuditEvent.event.in_(ACTIVATING_EVENTS)))
    if not was_active:
        raise ExecutionRequestError("rollback target must be a previously active (approved) version", status_code=422)
    return _activate(session, agent_id, to_version_id, expected_revision, event="rolled_back", actor=actor,
                     reason=reason, job_id=None)


def resolve_run_config(session: Session, agent_id: str, overrides: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Config for an ordinary run: the active version plus explicit overrides.
    Returns (config, config_version_id); the version id is None when overrides change the config."""
    active = get_active(session, agent_id)
    if active is None:
        return overrides, None
    _, v = active
    merged = {**v.config, **overrides}
    return merged, (v.id if _validate(agent_id, merged) == v.config else None)


def history(session: Session, agent_id: str) -> dict[str, Any]:
    versions = list(session.scalars(select(AgentConfigVersion).where(AgentConfigVersion.agent_id == agent_id)
                                    .order_by(AgentConfigVersion.version.desc())))
    events = list(session.scalars(select(ConfigAuditEvent).where(ConfigAuditEvent.agent_id == agent_id)
                                  .order_by(ConfigAuditEvent.id.desc()).limit(200)))
    active = session.get(AgentActiveConfig, agent_id)
    ever_active = {e.to_version_id for e in events if e.event in ACTIVATING_EVENTS and e.to_version_id}
    return {"active": None if active is None else {"version_id": active.version_id, "revision": active.revision,
                                                   "updated_at": active.updated_at},
            "versions": [version_json(v, active_id=active.version_id if active else None, ever_active=ever_active)
                         for v in versions],
            "events": [{"id": e.id, "event": e.event, "from_version_id": e.from_version_id,
                        "to_version_id": e.to_version_id, "actor": e.actor, "reason": e.reason, "job_id": e.job_id,
                        "created_at": e.created_at} for e in events]}


def version_json(v: AgentConfigVersion, *, active_id: str | None = None, ever_active: set[str] | None = None,
                 parent_config: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"version_id": v.id, "agent_id": v.agent_id, "version": v.version, "parent_id": v.parent_id,
            "config": v.config, "config_hash": v.config_hash, "prompt_hashes": v.prompt_hashes,
            "agent_version": v.agent_version, "source": v.source, "source_job_id": v.source_job_id,
            "evaluation_refs": v.evaluation_refs, "note": v.note, "created_by": v.created_by,
            "created_at": v.created_at, "is_active": v.id == active_id,
            "was_approved": bool(ever_active and v.id in ever_active)}


def config_diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k: {"from": a.get(k), "to": b.get(k)} for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}
