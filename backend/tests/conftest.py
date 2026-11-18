"""Shared fixtures.

Test categories (see docs/EVALUATION.md "Test strategy"):
* unit            - pure functions / in-memory tracer, no DB
* db              - real PostgreSQL test database (agenttrace_test), migrated with Alembic
* mocked LLM      - real agent graph, tools, retrieval and persistence; the LLM is ScriptedProvider
* ml              - loads sentence-transformers models
* ollama          - real model calls against a local Ollama server (skipped if unavailable)
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_RESULTS = tempfile.mkdtemp(prefix="agenttrace-results-")
os.environ["AGENTTRACE_RESULTS_DIR"] = _RESULTS
os.environ.setdefault("AGENTTRACE_WORKER_ENABLED", "false")

from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.session import get_engine, get_session_factory, session_scope  # noqa: E402
from tests.fakes import ScriptedProvider  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def test_db_url() -> str:
    return get_settings().test_database_url


@pytest.fixture(scope="session")
def migrated(test_db_url: str) -> str:
    env = {**os.environ, "AGENTTRACE_MIGRATION_URL": test_db_url}
    try:
        subprocess.run([sys.executable, "-m", "alembic", "downgrade", "base"], cwd=BACKEND, env=env,
                       check=True, capture_output=True, timeout=60)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env,
                       check=True, capture_output=True, timeout=60)
    except subprocess.CalledProcessError as exc:  # pragma: no cover - environment problem
        err = exc.stderr.decode()
        if "Connection refused" in err or "could not connect" in err or "connection failed" in err:
            pytest.skip(f"test database unavailable: {err[-300:]}")
        # A broken migration must fail loudly, never be hidden as a skip.
        pytest.fail(f"database migration failed:\n{err[-1500:]}")
    return test_db_url


@pytest.fixture
def factory(migrated: str):
    engine = get_engine(migrated)
    from app.db.models import Base

    tables = [t.name for t in Base.metadata.sorted_tables]  # every table, so new ones can't leak state between tests
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
    f = get_session_factory(engine)
    from app.main import bootstrap_catalog

    bootstrap_catalog(f)
    return f


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> ScriptedProvider:
    """Replace the process-wide provider with a deterministic scripted one."""
    provider = ScriptedProvider()
    import app.autopilot.service as autopilot_service
    import app.diagnosis.service as diag_service
    import app.execution.agents as agents

    monkeypatch.setattr(agents, "get_provider", lambda: provider)
    monkeypatch.setattr(autopilot_service, "get_provider", lambda: provider)
    monkeypatch.setattr(diag_service, "get_provider", lambda: provider)
    return provider


@pytest.fixture
def session(factory):
    with session_scope(factory) as s:
        yield s


# ---- agenttrace-runner tests: a real HTTP API on loopback (case workers are separate OS processes) -----------------


@pytest.fixture
def live_api(factory, migrated):  # `factory` truncates the test database
    import socket
    import threading
    import time

    import httpx
    import uvicorn

    from app.main import create_app
    from external_react_agent import policies

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("test API did not start")
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}"
    with httpx.Client(timeout=30) as http:
        policies.register(http, url)
        yield url, http
    server.should_exit = True
    thread.join(timeout=10)
