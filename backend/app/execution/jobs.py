"""Durable job queue on PostgreSQL (``FOR UPDATE SKIP LOCKED``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Job

INTERACTIVE_KINDS = ("execution", "diagnosis", "replay")
BATCH_KINDS = ("eval_run", "experiment", "autopilot", "v3_optimize")


@dataclass
class ClaimedJob:
    id: int
    kind: str
    ref_id: str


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
            RETURNING id, kind, ref_id
        """),
        {"w": worker_id, "lease": lease_s, "kinds": list(kinds)},
    ).first()
    return ClaimedJob(id=row.id, kind=row.kind, ref_id=row.ref_id) if row else None


def complete(session: Session, job_id: int, *, failed: bool = False, error: str | None = None) -> None:
    session.execute(update(Job).where(Job.id == job_id)
                    .values(status="FAILED" if failed else "DONE", error_message=error, lease_expires_at=None))


def heartbeat(session: Session, worker_id: str, lease_s: float) -> None:
    session.execute(update(Job).where(Job.worker_id == worker_id, Job.status == "RUNNING")
                    .values(lease_expires_at=datetime.now(UTC) + timedelta(seconds=lease_s)))


def expired_jobs(session: Session) -> list[Job]:
    return list(session.scalars(
        select(Job).where(Job.status == "RUNNING", Job.lease_expires_at < datetime.now(UTC))
        .with_for_update(skip_locked=True)
    ))
