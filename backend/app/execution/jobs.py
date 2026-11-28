"""Durable job queue on PostgreSQL (``FOR UPDATE SKIP LOCKED``)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Job

INTERACTIVE_KINDS = ("execution", "diagnosis", "replay", "agent_diagnosis", "proposal_generation")
BATCH_KINDS = ("eval_run", "experiment", "autopilot", "v3_optimize")


@dataclass
class ClaimedJob:
    id: int
    kind: str
    ref_id: str
    attempt: int = 0  # jobs.attempts after this claim: with the worker id, the ownership (fencing) token


def enqueue(session: Session, kind: str, ref_id: str) -> None:
    session.execute(insert(Job).values(kind=kind, ref_id=ref_id, status="PENDING")
                    .on_conflict_do_nothing(index_elements=["kind", "ref_id"]))


def claim_next(session: Session, worker_id: str, kinds: tuple[str, ...], lease_s: float) -> ClaimedJob | None:
    row = session.execute(
        text("""
            UPDATE jobs SET status = 'RUNNING', worker_id = :w, attempts = attempts + 1,
                   lease_expires_at = now() + make_interval(secs => :lease), updated_at = now()
            WHERE id = (
                SELECT id FROM jobs WHERE status = 'PENDING' AND kind = ANY(:kinds)
                ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT 1)
            RETURNING id, kind, ref_id, attempts
        """),
        {"w": worker_id, "lease": lease_s, "kinds": list(kinds)},
    ).first()
    return ClaimedJob(id=row.id, kind=row.kind, ref_id=row.ref_id, attempt=row.attempts) if row else None


def complete(session: Session, job_id: int, *, failed: bool = False, error: str | None = None,
             owner: tuple[str, int] | None = None) -> bool:
    """Mark a job DONE/FAILED. With ``owner=(worker_id, attempt)`` only the current owner can complete it: a worker
    whose lease was recovered and re-claimed meanwhile gets ``False`` and changes nothing."""
    stmt = update(Job).where(Job.id == job_id)
    if owner is not None:
        stmt = stmt.where(Job.worker_id == owner[0], Job.attempts == owner[1], Job.status == "RUNNING")
    row = session.execute(stmt.values(status="FAILED" if failed else "DONE", error_message=error,
                                      lease_expires_at=None, updated_at=func.now()).returning(Job.id)).first()
    return row is not None


def _lease_until(lease_s: float) -> object:
    return func.now() + func.make_interval(0, 0, 0, 0, 0, 0, lease_s)  # database clock, never the host clock


def heartbeat(session: Session, worker_id: str, lease_s: float,
              owned: list[tuple[int, int]] | None = None) -> set[int]:
    """Renew leases on the database clock. With ``owned=[(job_id, attempt), ...]`` only those jobs are renewed (the
    ones this process is actually running); returns the ids renewed, so a lost lease is detected. Without it every
    RUNNING job of ``worker_id`` is renewed (legacy behaviour)."""
    if owned is None:
        rows = session.execute(update(Job).where(Job.worker_id == worker_id, Job.status == "RUNNING")
                               .values(lease_expires_at=_lease_until(lease_s)).returning(Job.id))
        return {r.id for r in rows}
    renewed: set[int] = set()
    for job_id, attempt in owned:
        r = session.execute(update(Job).where(Job.id == job_id, Job.worker_id == worker_id, Job.attempts == attempt,
                                              Job.status == "RUNNING")
                            .values(lease_expires_at=_lease_until(lease_s)).returning(Job.id)).first()
        if r is not None:
            renewed.add(r.id)
    return renewed


def release(session: Session, job_id: int, worker_id: str, attempt: int) -> bool:
    """Expire the lease of a job whose handler has **already stopped** (it honoured cancellation), so recovery can
    run at once instead of after the lease period. Never call this while the handler may still write."""
    row = session.execute(update(Job).where(Job.id == job_id, Job.worker_id == worker_id, Job.attempts == attempt,
                                            Job.status == "RUNNING")
                          .values(lease_expires_at=func.now() - text("interval '1 second'")).returning(Job.id)).first()
    return row is not None


def expired_jobs(session: Session) -> list[Job]:
    return list(session.scalars(
        select(Job).where(Job.status == "RUNNING", Job.lease_expires_at < func.now())
        .with_for_update(skip_locked=True)
    ))


def queue_depth(session: Session) -> dict[str, dict[str, object]]:
    """Pending/running counts and the oldest pending age (seconds, database clock) per lane."""
    out: dict[str, dict[str, object]] = {}
    for lane, kinds in (("interactive", INTERACTIVE_KINDS), ("batch", BATCH_KINDS)):
        r = session.execute(text("""
            SELECT count(*) FILTER (WHERE status = 'PENDING') AS pending,
                   count(*) FILTER (WHERE status = 'RUNNING') AS running,
                   extract(epoch FROM now() - min(created_at) FILTER (WHERE status = 'PENDING')) AS oldest
            FROM jobs WHERE kind = ANY(:kinds)"""), {"kinds": list(kinds)}).one()
        out[lane] = {"pending": int(r.pending), "running": int(r.running),
                     "oldest_pending_age_s": round(float(r.oldest), 1) if r.oldest is not None else None}
    return out
