"""Migration safety: V2 schema -> V3 head keeps records, backfills provenance as legacy_unknown,
and downgrade / re-upgrade round-trips without data loss."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from app.db.session import get_engine

pytestmark = pytest.mark.db
BACKEND = Path(__file__).resolve().parents[1]
V2_HEAD = "42c21bf25769"


def alembic(url: str, *args: str) -> None:
    env = {**os.environ, "AGENTTRACE_MIGRATION_URL": url}
    subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, check=True, capture_output=True,
                   timeout=120)


def test_v2_to_v3_preserves_and_backfills(migrated) -> None:
    eng = get_engine(migrated)
    try:
        alembic(migrated, "downgrade", V2_HEAD)
        with eng.begin() as c:
            c.execute(text("TRUNCATE traces, agents CASCADE"))
            c.execute(text("INSERT INTO agents (id, name, description, created_at) VALUES ('research_agent','R','d', now())"))
            for i, src in enumerate([None, "ingest_api"]):
                c.execute(text("""INSERT INTO traces (id, agent_id, agent_version, name, status, started_at, config,
                                   span_count, llm_call_count, tool_call_count, error_span_count, attributes)
                                  VALUES (:id,'research_agent','1.0.0','t','COMPLETED', now(), '{}', 0,0,0,0, :attrs)"""),
                          {"id": f"{i:032x}", "attrs": '{"source": "ingest_api"}' if src else "{}"})
        alembic(migrated, "upgrade", "head")
        with eng.begin() as c:
            rows = c.execute(text("SELECT id, environment, source FROM traces ORDER BY id")).all()
        assert rows == [(f"{0:032x}", "legacy_unknown", "in_process_v1v2"), (f"{1:032x}", "legacy_unknown", "sdk_v2")]
        alembic(migrated, "downgrade", V2_HEAD)   # rollback keeps the V2 rows
        with eng.begin() as c:
            assert c.execute(text("SELECT count(*) FROM traces")).scalar() == 2
        alembic(migrated, "upgrade", "head")      # and re-upgrade is reproducible
        with eng.begin() as c:
            assert c.execute(text("SELECT count(*) FROM traces WHERE environment='legacy_unknown'")).scalar() == 2
        alembic(migrated, "check")                # models and migrations agree (no drift)
    finally:
        alembic(migrated, "upgrade", "head")
        with eng.begin() as c:
            c.execute(text("TRUNCATE traces, agents CASCADE"))
