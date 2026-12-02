from __future__ import annotations

from collections.abc import Iterator

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.db.session import get_session_factory


def ensure_trace_readable(request: Request, db: Session, trace_id: str) -> None:
    """S1.2 ``read_own``: a key with only that scope reads a trace only if it is owned by one of the key's sources.
    Anything else is answered exactly like a trace that does not exist (no disclosure of other sources' traces)."""
    auth = getattr(request.state, "auth", None) or {}
    from app.auth.scope import member_sources

    scoped = member_sources(auth)  # P4-C: a source-scoped member, the same rule over the member's sources
    if not auth.get("read_own_only") and scoped is None:
        return
    from app.db.models import Trace

    allowed = scoped if scoped is not None else (auth.get("allowed_sources") or [])
    tr = db.get(Trace, trace_id)
    if tr is None or tr.source is None or tr.source not in allowed:
        raise not_found("trace")


def get_db(request: Request) -> Iterator[Session]:
    """One transaction per request. Use it as ``Depends(get_db, scope="function")``: the commit then runs when the
    endpoint returns and **before the response is sent**, so a client never sees a success for a write that has not
    committed (or that failed to commit). With the default request scope FastAPI runs this teardown after the
    response, which let a 202 from ingest race the client's next read (M1 PR 2 CI finding)."""
    factory = getattr(request.app.state, "session_factory", None) or get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def not_found(what: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"code": "not_found", "message": f"{what} not found"})
