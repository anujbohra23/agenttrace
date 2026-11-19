"""A response is sent only after its transaction committed (M1 PR 2 CI finding).

With FastAPI's default request scope, a ``yield`` dependency's teardown (``get_db``'s commit) runs after the response
is sent. A client could then read before the write was visible (``POST /api/v3/ingest`` returned 202 and the runner's
immediate read got 404), or be told a write succeeded although its commit failed. ``get_db`` is now always used with
``scope="function"``.
"""

from __future__ import annotations

import secrets
import time
from datetime import UTC, datetime

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.db.models import Trace
from app.db.session import session_scope
from app.main import create_app


def _batch(trace_id: str) -> dict:
    now = datetime.now(UTC).isoformat()
    return {"schema_version": "3.0", "source": "commit-order-test", "agent_id": "commit_order_agent",
            "events": [{"type": "run", "event_id": f"r-{trace_id[:8]}", "trace_id": trace_id,
                        "agent_id": "commit_order_agent", "status": "completed", "started_at": now, "ended_at": now}]}


def test_every_route_commits_before_its_response(migrated) -> None:
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    found = []

    def walk(dependant, route: str) -> None:
        for d in dependant.dependencies:
            if d.call is get_db:
                found.append((route, d.scope))
            walk(d, route)

    def routes(items):  # FastAPI nests included routers (``_IncludedRouter.original_router``)
        for r in items:
            if isinstance(r, APIRoute):
                yield r
            elif getattr(r, "original_router", None) is not None:
                yield from routes(r.original_router.routes)

    for r in routes(app.routes):
        walk(r.dependant, f"{sorted(r.methods)} {r.path}")
    assert len(found) >= 60  # the database-backed routes
    assert [f for f in found if f[1] != "function"] == []


def test_ingest_data_is_readable_as_soon_as_the_response_arrives(live_api, monkeypatch) -> None:
    url, http = live_api
    real_commit = Session.commit

    def slow_commit(self: Session) -> None:  # widen the race window: the response must still wait for it
        time.sleep(0.3)
        real_commit(self)

    monkeypatch.setattr(Session, "commit", slow_commit)
    for _ in range(3):
        tid = secrets.token_hex(16)
        r = http.post(f"{url}/api/v3/ingest", json=_batch(tid))
        assert r.status_code == 202, r.text
        assert http.get(f"{url}/api/traces/{tid}").status_code == 200  # immediately, no retry


def test_a_failed_commit_is_never_reported_as_success(factory, migrated, monkeypatch) -> None:
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    tid = secrets.token_hex(16)
    with TestClient(app, raise_server_exceptions=False) as c:
        real_factory = app.state.session_factory

        class FailingCommit(Session):
            def commit(self) -> None:
                raise RuntimeError("simulated commit failure")

        app.state.session_factory = lambda: FailingCommit(bind=real_factory.kw["bind"])
        r = c.post("/api/v3/ingest", json=_batch(tid))
        app.state.session_factory = real_factory
    assert r.status_code == 500  # previously 202 was sent before the (failing) commit
    with session_scope(factory) as s:
        assert s.scalar(select(func.count()).select_from(Trace).where(Trace.id == tid)) == 0

