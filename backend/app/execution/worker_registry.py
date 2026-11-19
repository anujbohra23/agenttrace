"""Worker registry: which worker processes are alive, on the database clock (M1 PR 2)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import WorkerInstance

PRUNE_STOPPED_AFTER = "7 days"


def register(session: Session, *, worker_id: str, hostname: str, pid: int, mode: str, lanes: list[str],
             concurrency: int, app_version: str, schema_revision: str | None) -> None:
    session.execute(text(f"DELETE FROM worker_instances WHERE stopped_at < now() - interval '{PRUNE_STOPPED_AFTER}'"))
    session.execute(insert(WorkerInstance).values(
        id=worker_id, hostname=hostname[:255], pid=pid, mode=mode, lanes=lanes, concurrency=concurrency,
        app_version=app_version[:32], schema_revision=schema_revision, started_at=func.now(),
        last_heartbeat_at=func.now(), details={},
    ).on_conflict_do_update(index_elements=["id"], set_={"last_heartbeat_at": func.now(), "stopping_at": None,
                                                          "stopped_at": None}))


def heartbeat(session: Session, worker_id: str, details: dict[str, Any]) -> None:
    session.execute(update(WorkerInstance).where(WorkerInstance.id == worker_id)
                    .values(last_heartbeat_at=func.now(), details=details))


def mark_stopping(session: Session, worker_id: str) -> None:
    session.execute(update(WorkerInstance).where(WorkerInstance.id == worker_id, WorkerInstance.stopping_at.is_(None))
                    .values(stopping_at=func.now()))


def mark_stopped(session: Session, worker_id: str, details: dict[str, Any]) -> None:
    session.execute(update(WorkerInstance).where(WorkerInstance.id == worker_id)
                    .values(stopped_at=func.now(), details=details))


def workers(session: Session, stale_after_s: float) -> list[dict[str, Any]]:
    """Recently seen workers. ``alive`` = heartbeat within ``stale_after_s`` and not stopped; ``accepting`` = alive
    and not shutting down."""
    fresh = WorkerInstance.last_heartbeat_at >= func.now() - func.make_interval(0, 0, 0, 0, 0, 0, stale_after_s)
    rows = session.execute(select(WorkerInstance, fresh.label("fresh"),
                                  func.extract("epoch", func.now() - WorkerInstance.last_heartbeat_at).label("age"))
                           .where(WorkerInstance.stopped_at.is_(None))
                           .order_by(WorkerInstance.started_at.desc()).limit(50)).all()
    out = []
    for w, is_fresh, age in rows:
        alive = bool(is_fresh)
        out.append({"worker_id": w.id, "mode": w.mode, "hostname": w.hostname, "pid": w.pid, "lanes": list(w.lanes),
                    "concurrency": w.concurrency, "app_version": w.app_version, "schema_revision": w.schema_revision,
                    "alive": alive, "accepting": alive and w.stopping_at is None,
                    "heartbeat_age_s": round(float(age), 1), "in_flight": (w.details or {}).get("in_flight", []),
                    "hung": (w.details or {}).get("hung", [])})
    return out
