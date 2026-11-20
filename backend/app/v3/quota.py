"""S1.4 ingestion quotas: events per API key per minute and per day (fixed windows), checked before a batch is
applied. A batch that would exceed either window is refused whole (429 with Retry-After) and nothing of it is
counted; the SDK retries 429 with backoff and reports a failed batch in its DeliveryReport.

Quotas are off in development (unchanged) and on by default in a dedicated deployment
(``AGENTTRACE_INGEST_EVENTS_PER_MINUTE`` / ``_PER_DAY``). Counting happens in its own short transaction, atomically:
``UPDATE ... SET events = events + n WHERE events + n <= limit`` can never overshoot under concurrency.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert

from app.core.config import Settings, effective_ingest_quotas
from app.db.models import IngestQuotaUsage
from app.db.session import session_scope


@dataclass
class QuotaExceeded(Exception):
    window: str
    limit: int
    retry_after_s: int

    def __str__(self) -> str:
        return f"ingestion quota exceeded: at most {self.limit} events per {self.window} for this API key"


def consume(session_factory: Any, settings: Settings, key_id: str | None, events: int) -> None:
    per_min, per_day = effective_ingest_quotas(settings)
    if key_id is None or events <= 0 or (per_min is None and per_day is None):
        return
    now = datetime.now(UTC)
    windows = []
    if per_min is not None:
        windows.append(("minute", per_min, now.replace(second=0, microsecond=0), timedelta(minutes=1)))
    if per_day is not None:
        windows.append(("day", per_day, now.replace(hour=0, minute=0, second=0, microsecond=0), timedelta(days=1)))
    with session_scope(session_factory) as s:
        for name, limit, start, length in windows:
            s.execute(insert(IngestQuotaUsage).values(key_id=key_id, period=name, window_start=start, events=0)
                      .on_conflict_do_nothing())
            ok = s.scalar(update(IngestQuotaUsage)
                          .where(IngestQuotaUsage.key_id == key_id, IngestQuotaUsage.period == name,
                                 IngestQuotaUsage.window_start == start, IngestQuotaUsage.events + events <= limit)
                          .values(events=IngestQuotaUsage.events + events).returning(IngestQuotaUsage.events))
            if ok is None:
                s.rollback()  # neither window counts a refused batch
                raise QuotaExceeded(name, limit, max(1, int((start + length - now).total_seconds())))
        s.execute(delete(IngestQuotaUsage).where(IngestQuotaUsage.key_id == key_id,
                                                 IngestQuotaUsage.window_start < now - timedelta(days=2)))


def enforce(request: Any, events: int) -> None:
    """For an ingestion route: consume the authenticated key's quota or answer 429 with Retry-After."""
    from fastapi import HTTPException

    from app.core.config import get_settings

    auth = getattr(request.state, "auth", None) or {}
    try:
        consume(request.app.state.session_factory, get_settings(), auth.get("key_id"), events)
    except QuotaExceeded as exc:
        raise HTTPException(429, detail={"code": "quota_exceeded", "message": str(exc),
                                         "details": {"window": exc.window, "limit": exc.limit}},
                            headers={"Retry-After": str(exc.retry_after_s)}) from exc
