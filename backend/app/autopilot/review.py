"""Human review of Autopilot recommendations: approve (register + promote) or reject.

M1 PR 4: ``job_promotability`` is the single, read-only answer to "can this recommendation be approved now?". The UI
shows it, and ``approve_job`` enforces the same checks, with the same messages, in the same order, under the agent's
registry lock, so a stale or concurrent approval is refused at promotion time. Release gates are evaluated by
``release_gate_status``, the function ``registry.promote`` enforces. Nothing here rewrites job or decision history:
a recommendation that can no longer be promoted is reported as not promotable (stale) on read.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AgentActiveConfig, AutopilotCandidate, AutopilotJob, ConfigAuditEvent
from app.execution.service import ExecutionRequestError
from app.optimization.release import release_gate_status
from app.registry import service as registry

MSG_NO_ACTIVE = "agent has no active configuration"
MSG_BASELINE = ("the active configuration differs from this job's baseline; the recommendation was measured against a "
                "different configuration. Re-run Autopilot against the active version.")
MSG_NO_CANDIDATE = "recommended candidate not found"
MSG_ALREADY_ACTIVE = "version is already active"
_UNREGISTERED = "(unregistered candidate)"  # a version approve_job would create now: it has no release decision yet
# Codes approve_job raises itself; release-gate codes are raised by registry.promote (which also audits them).
_REVIEW_CODES = {"not_awaiting_review", "no_active_configuration", "baseline_not_active", "candidate_missing"}


def _not_reviewable_message(job: AutopilotJob) -> str:
    return (f"job is not awaiting review (status {job.status}, decision {job.decision}); "
            "only RECOMMEND decisions can be promoted")


@dataclass(frozen=True)
class Promotability:
    promotable: bool
    code: str | None = None
    message: str | None = None
    release_decision_id: str | None = None
    candidate_version_id: str | None = None
    stale: bool = False  # awaiting review, but can no longer be promoted (derived on read; history unchanged)

    def json(self) -> dict[str, Any]:
        return asdict(self)


def _recommended(session: Session, job: AutopilotJob) -> AutopilotCandidate | None:
    return session.scalar(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job.id,
                                                           AutopilotCandidate.status == "recommended"))


def job_promotability(session: Session, job: AutopilotJob) -> Promotability:
    """Read-only. Mirrors ``approve_job``: reviewable state → active configuration → baseline is the active config →
    recommended candidate → release gates (``release_gate_status``) → not already active. Codes:
    not_awaiting_review, no_active_configuration, baseline_not_active, candidate_missing, candidate_invalid,
    release_gate_missing, release_gate_blocked, release_policy_changed, release_baseline_changed, already_active.
    Not covered (request-specific): the caller's ``expected_revision``, checked by ``registry.promote``."""
    if job.status != "AWAITING_REVIEW" or job.decision != "RECOMMEND":
        return Promotability(False, "not_awaiting_review", _not_reviewable_message(job))

    def stale(code: str, message: str, decision_id: str | None = None, vid: str | None = None) -> Promotability:
        return Promotability(False, code, message, decision_id, vid, stale=True)

    active = registry.get_active(session, job.agent_id)
    if active is None:
        return stale("no_active_configuration", MSG_NO_ACTIVE)
    _, current = active
    if current.config != job.baseline_config:
        return stale("baseline_not_active", MSG_BASELINE)
    fin = _recommended(session, job)
    if fin is None:
        return stale("candidate_missing", MSG_NO_CANDIDATE)
    try:  # the validation register_version applies: an invalid candidate fails approval with this same message
        version = registry.find_version(session, job.agent_id, fin.config)
    except ExecutionRequestError as exc:
        return stale("candidate_invalid", str(exc))
    vid = version.id if version is not None else None
    blocked = release_gate_status(session, job.agent_id, vid or _UNREGISTERED, active_version_id=current.id)
    if blocked is not None:
        return stale(blocked.code, blocked.message, blocked.decision_id, vid)
    if vid == current.id:
        return stale("already_active", MSG_ALREADY_ACTIVE, None, vid)
    return Promotability(True, candidate_version_id=vid)


def _reviewable(session: Session, job_id: str) -> AutopilotJob:
    job = session.scalar(select(AutopilotJob).where(AutopilotJob.id == job_id).with_for_update()
                         .execution_options(populate_existing=True))
    if job is None:
        raise ExecutionRequestError("unknown Autopilot job", status_code=404)
    if job.status != "AWAITING_REVIEW" or job.decision != "RECOMMEND":
        raise ExecutionRequestError(_not_reviewable_message(job), status_code=409)
    return job


def approve_job(session: Session, job_id: str, *, expected_revision: int, actor: str,
                reason: str | None = None) -> AgentActiveConfig:
    agent_id = session.scalar(select(AutopilotJob.agent_id).where(AutopilotJob.id == job_id))
    if agent_id is None:
        raise ExecutionRequestError("unknown Autopilot job", status_code=404)
    # Every check below runs under the agent's registry lock and the job's row lock, in this transaction: a
    # concurrent approval or promotion for this agent waits, then re-checks against the new state (M1 PR 4).
    registry.lock_agent(session, agent_id)
    job = _reviewable(session, job_id)
    p = job_promotability(session, job)
    if not p.promotable and p.code in _REVIEW_CODES:
        raise ExecutionRequestError(p.message or "not promotable", status_code=409)
    active = registry.get_active(session, job.agent_id)
    assert active is not None  # checked by job_promotability
    _, current = active
    fin = _recommended(session, job)
    assert fin is not None  # checked by job_promotability
    ev = (job.recommendation or {}).get("evidence") or {}
    v, _ = registry.register_version(
        session, job.agent_id, fin.config, source="optimization", actor=actor, parent_id=current.id, job_id=job.id,
        note=f"Autopilot: {fin.name}",
        evaluation_refs={"autopilot_job_id": job.id, "candidate_id": fin.id, "decision": job.decision,
                         "target_fixed": ev.get("target_fixed"),
                         "optimization_paired": ((ev.get("optimization") or {}).get("paired") or {}).get("mean_delta"),
                         "holdout": (ev.get("holdout") or {}).get("candidate")})
    # Release gates (with their promotion_blocked audit row), revision and already-active checks: unchanged.
    new_act = registry.promote(session, job.agent_id, v.id, expected_revision=expected_revision, actor=actor,
                               reason=reason or f"approved Autopilot job {job.id}", job_id=job.id)
    job.status = "COMPLETED"
    job.review = {"action": "approved", "actor": actor, "reason": reason, "at": datetime.now(UTC).isoformat(),
                  "promoted_version_id": v.id, "promoted_version": v.version, "previous_version_id": current.id}
    return new_act


def reject_job(session: Session, job_id: str, *, actor: str, reason: str | None = None) -> AutopilotJob:
    job = _reviewable(session, job_id)
    job.status = "COMPLETED"
    job.review = {"action": "rejected", "actor": actor, "reason": reason, "at": datetime.now(UTC).isoformat()}
    session.add(ConfigAuditEvent(agent_id=job.agent_id, event="rejected", actor=actor, reason=reason, job_id=job.id))
    return job
