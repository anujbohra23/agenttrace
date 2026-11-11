"""Human review of Autopilot recommendations: approve (register + promote) or reject."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AgentActiveConfig, AutopilotCandidate, AutopilotJob, ConfigAuditEvent
from app.execution.service import ExecutionRequestError
from app.registry import service as registry


def _reviewable(session: Session, job_id: str) -> AutopilotJob:
    job = session.scalar(select(AutopilotJob).where(AutopilotJob.id == job_id).with_for_update())
    if job is None:
        raise ExecutionRequestError("unknown Autopilot job", status_code=404)
    if job.status != "AWAITING_REVIEW" or job.decision != "RECOMMEND":
        raise ExecutionRequestError(f"job is not awaiting review (status {job.status}, decision {job.decision}); "
                                    "only RECOMMEND decisions can be promoted", status_code=409)
    return job


def approve_job(session: Session, job_id: str, *, expected_revision: int, actor: str,
                reason: str | None = None) -> AgentActiveConfig:
    job = _reviewable(session, job_id)
    active = registry.get_active(session, job.agent_id)
    if active is None:
        raise ExecutionRequestError("agent has no active configuration", status_code=409)
    _, current = active
    if current.config != job.baseline_config:
        raise ExecutionRequestError(
            "the active configuration differs from this job's baseline; the recommendation was measured against a "
            "different configuration. Re-run Autopilot against the active version.", status_code=409)
    fin = session.scalar(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job.id,
                                                          AutopilotCandidate.status == "recommended"))
    if fin is None:
        raise ExecutionRequestError("recommended candidate not found", status_code=409)
    ev = (job.recommendation or {}).get("evidence") or {}
    v, _ = registry.register_version(
        session, job.agent_id, fin.config, source="optimization", actor=actor, parent_id=current.id, job_id=job.id,
        note=f"Autopilot: {fin.name}",
        evaluation_refs={"autopilot_job_id": job.id, "candidate_id": fin.id, "decision": job.decision,
                         "target_fixed": ev.get("target_fixed"),
                         "optimization_paired": ((ev.get("optimization") or {}).get("paired") or {}).get("mean_delta"),
                         "holdout": (ev.get("holdout") or {}).get("candidate")})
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
