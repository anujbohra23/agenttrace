"""Database schema status against the migrations shipped with this code (M1 PR 2).

Used by readiness (``/api/ready``) and by the worker entrypoint, which refuses to start on an outdated schema.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

ALEMBIC_DIR = Path(__file__).resolve().parents[2] / "alembic"


@lru_cache
def _script() -> Any:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    return ScriptDirectory.from_config(cfg)


def head_revisions() -> tuple[str, ...]:
    return tuple(_script().get_heads())


def known_revision(rev: str) -> bool:
    try:
        return _script().get_revision(rev) is not None
    except Exception:
        return False


def current_revision(engine: Engine) -> str | None:
    """The database's revision, or None if it is not managed by Alembic (no ``alembic_version`` table)."""
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('alembic_version')")).scalar()
        if exists is None:
            return None
        return conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()


def schema_status(engine: Engine) -> dict[str, Any]:
    """``state``: current | behind | unknown_revision (the database is ahead of this code, or foreign) |
    unversioned | multiple_heads | error. Only ``current`` is ``ok``."""
    try:
        heads = head_revisions()
        cur = current_revision(engine)
    except Exception as exc:
        return {"ok": False, "state": "error", "error": str(exc)[:200]}
    head = heads[0] if len(heads) == 1 else None
    if head is None:
        state = "multiple_heads"
    elif cur is None:
        state = "unversioned"
    elif cur == head:
        state = "current"
    elif known_revision(cur):
        state = "behind"
    else:
        state = "unknown_revision"
    out: dict[str, Any] = {"ok": state == "current", "state": state, "current": cur, "head": head}
    if state == "behind":
        out["action"] = "run `alembic upgrade head` (scripts/run_backend.sh does this)"
    return out
