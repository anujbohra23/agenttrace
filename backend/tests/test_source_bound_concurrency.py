"""S1.2: two sources racing to create the same trace id, on real PostgreSQL (separate connections, real commits).

Invariant for every interleaving: exactly one source owns the trace, every row attached to it (spans, tool calls,
ledger entries, run metadata) comes from that source, the loser's events are all refused as `not_trace_owner`
(recorded under the loser's source), and the owner's telemetry is not degraded.
"""

from __future__ import annotations

import secrets
import threading
import time
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app import keys as key_admin
from app.core.config import get_settings
from app.db.models import IngestLedger, IngestRejection, Span, ToolCall, Trace
from app.db.session import session_scope
from app.main import create_app
from app.v3 import ingest as ingest_mod
from app.v3.ingest import KeyBinding, ingest_batch

pytestmark = pytest.mark.db
BIND = {"src-a": KeyBinding(key_id="key-a", sources=frozenset({"src-a"})),
        "src-b": KeyBinding(key_id="key-b", sources=frozenset({"src-b"}))}


def now() -> str:
    return datetime.now(UTC).isoformat()


def events(source: str, t: str) -> list[dict[str, Any]]:
    span_id = secrets.token_hex(8)
    return [
        {"type": "run", "event_id": f"run-{t}", "trace_id": t, "agent_id": "ag-shared", "name": f"run-{source}",
         "status": "running", "started_at": now()},
        {"type": "span", "event_id": f"span-{t}", "trace_id": t, "span_id": span_id, "name": f"from-{source}",
         "kind": "custom", "started_at": now(), "ended_at": now()},
        {"type": "tool_call", "event_id": f"tool-{t}", "trace_id": t, "span_id": span_id, "tool_name": f"tool-{source}",
         "effect": "read", "status": "ok", "started_at": now()},
        {"type": "run", "event_id": f"end-{t}", "trace_id": t, "agent_id": "ag-shared", "name": f"run-{source}",
         "status": "completed", "started_at": now(), "ended_at": now()},
    ]


def direct(factory, source: str, t: str, before_commit=None) -> dict[str, Any]:
    with factory() as s:
        out = ingest_batch(s, source=source, schema_version="3.0", agent_id="ag-shared", events=events(source, t),
                           trusted=False, binding=BIND[source])
        if before_commit:
            before_commit(s)
        s.commit()
    return out


def assert_single_owner(factory, t: str, results: dict[str, dict[str, Any]], *, n_events: int = 4) -> str:
    with session_scope(factory) as s:
        tr = s.get(Trace, t)
        assert tr is not None
        owner = tr.source
        assert owner in ("src-a", "src-b")
        loser = "src-b" if owner == "src-a" else "src-a"
        assert tr.name == f"run-{owner}" and tr.owner_key_id == BIND[owner].key_id  # metadata from the owner only
        assert set(s.scalars(select(Span.name).where(Span.trace_id == t))) == {f"from-{owner}"}
        assert set(s.scalars(select(ToolCall.tool_name).where(ToolCall.trace_id == t))) == {f"tool-{owner}"}
        assert set(s.scalars(select(IngestLedger.source).where(IngestLedger.trace_id == t))) == {owner}
        rej = set(s.scalars(select(IngestRejection.source).where(IngestRejection.trace_id == t)))
        assert rej <= {loser}
        assert tr.telemetry_status == "complete", tr.telemetry_issues  # the loser's refusals never degrade it
    assert results[owner]["accepted"] == n_events and not results[owner]["rejected"]
    assert results[loser]["accepted"] == 0 and len(results[loser]["rejected"]) == n_events
    assert all("not_trace_owner" in r["error"] for r in results[loser]["rejected"]), results[loser]["rejected"]
    return owner


def race(fn_a, fn_b) -> dict[str, Any]:
    barrier, out, errs = threading.Barrier(2), {}, []

    def go(name, fn):
        try:
            barrier.wait(timeout=10)
            out[name] = fn()
        except Exception as exc:  # pragma: no cover - surfaced below
            errs.append(exc)
    ts = [threading.Thread(target=go, args=("src-a", fn_a)), threading.Thread(target=go, args=("src-b", fn_b))]
    for th in ts:
        th.start()
    for th in ts:
        th.join(timeout=60)
    assert not errs, errs
    return out


def test_simultaneous_creates_of_one_trace_id_never_merge(factory) -> None:
    owners = []
    for _ in range(25):
        t = secrets.token_hex(16)
        res = race(lambda t=t: direct(factory, "src-a", t), lambda t=t: direct(factory, "src-b", t))
        owners.append(assert_single_owner(factory, t, res))
    assert len(owners) == 25


def test_check_then_act_window_is_closed(factory, monkeypatch) -> None:
    """Deterministic interleaving: B passes the ownership pre-check (no trace yet), then A creates and commits the
    trace before B touches it. B must not write into A's trace."""
    direct(factory, "src-a", secrets.token_hex(16))  # the agent row exists already (as it does in practice)
    t = secrets.token_hex(16)
    a_committed, b_checked = threading.Event(), threading.Event()
    real = ingest_mod._ensure_trace

    def gated(s, trace_id, *a, **kw):
        if threading.current_thread().name == "b" and not a_committed.is_set():
            b_checked.set()
            assert a_committed.wait(timeout=20)
        return real(s, trace_id, *a, **kw)
    monkeypatch.setattr(ingest_mod, "_ensure_trace", gated)
    out: dict[str, Any] = {}
    th = threading.Thread(target=lambda: out.__setitem__("src-b", direct(factory, "src-b", t)), name="b")
    th.start()
    assert b_checked.wait(timeout=20)
    out["src-a"] = direct(factory, "src-a", t)
    a_committed.set()
    th.join(timeout=30)
    assert assert_single_owner(factory, t, out) == "src-a"


def test_a_create_blocked_on_an_uncommitted_insert_loses_cleanly(factory) -> None:
    """A has inserted the trace but not committed; B's insert waits on the primary key, then fails when A commits."""
    t = secrets.token_hex(16)
    release, out = threading.Event(), {}

    def hold(_s) -> None:
        assert release.wait(timeout=30)
    th = threading.Thread(target=lambda: out.__setitem__("src-a", direct(factory, "src-a", t, before_commit=hold)))
    th.start()
    for _ in range(200):  # wait until A's rows exist (uncommitted) so B will block on them
        with factory() as s:
            if s.scalar(text("select count(*) from pg_locks l join pg_stat_activity a using (pid) "
                             "where a.datname = current_database() and l.mode = 'RowExclusiveLock' "
                             "and l.relation = 'traces'::regclass and a.pid <> pg_backend_pid()")):
                break
        time.sleep(0.05)
    tb = threading.Thread(target=lambda: out.__setitem__("src-b", direct(factory, "src-b", t)))
    tb.start()
    waited = False
    for _ in range(200):  # B is now waiting on A's lock (real contention, not a simulated one)
        with factory() as s:
            if s.scalar(text("select count(*) from pg_stat_activity where datname = current_database() "
                             "and wait_event_type = 'Lock'")):
                waited = True
                break
        time.sleep(0.05)
    assert waited, "B never blocked on A's uncommitted insert"
    release.set()
    th.join(timeout=30)
    tb.join(timeout=30)
    assert assert_single_owner(factory, t, out) == "src-a"


# ---- over HTTP, mixing the V2 and V3 ingestion paths ---------------------------------------------------------------

@pytest.fixture
def api(factory, migrated, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c


def v2_body(source: str, t: str) -> dict[str, Any]:
    return {"trace_id": t, "agent_id": "ag-shared", "name": f"run-{source}", "started_at": now(),
            "status": "COMPLETED", "ended_at": now(),
            "spans": [{"span_id": secrets.token_hex(8), "name": f"from-{source}", "kind": "custom",
                       "started_at": now(), "ended_at": now(), "status": "OK"}]}


@pytest.mark.parametrize("paths", [("v3", "v3"), ("v2", "v3"), ("v3", "v2"), ("v2", "v2")])
def test_http_races_across_v2_and_v3_never_merge(api, factory, paths) -> None:
    with session_scope(factory) as s:
        key = {src: key_admin.create_key(s, name=src, key_type="sdk", sources=[src]).secret for src in BIND}

    def send(src: str, path: str, t: str):
        h = {"Authorization": f"Bearer {key[src]}"}
        if path == "v3":
            return api.post("/api/v3/ingest", headers=h, json={"schema_version": "3.0", "source": src,
                                                               "agent_id": "ag-shared", "events": events(src, t)})
        return api.post("/api/ingest/traces", headers=h, json=v2_body(src, t))

    for _ in range(10):
        t = secrets.token_hex(16)
        r = race(lambda t=t: send("src-a", paths[0], t), lambda t=t: send("src-b", paths[1], t))
        with session_scope(factory) as s:
            tr = s.get(Trace, t)
            owner = tr.source  # type: ignore[union-attr]
            assert owner in BIND
            loser = "src-b" if owner == "src-a" else "src-a"
            assert set(s.scalars(select(Span.name).where(Span.trace_id == t))) == {f"from-{owner}"}
            assert set(s.scalars(select(IngestLedger.source).where(IngestLedger.trace_id == t))) <= {owner}
            assert s.scalar(select(func.count()).select_from(ToolCall).where(
                ToolCall.trace_id == t, ToolCall.tool_name == f"tool-{loser}")) == 0
            assert tr.telemetry_status in (None, "complete")  # type: ignore[union-attr]  # V2 traces carry none
        lr = r[loser]
        lpath = paths[0] if loser == "src-a" else paths[1]
        if lpath == "v2":
            assert lr.status_code == 409 and lr.json()["error"]["code"] == "not_trace_owner", lr.text
        else:
            assert lr.status_code == 202 and lr.json()["accepted"] == 0, lr.text
            assert all("not_trace_owner" in x["error"] for x in lr.json()["rejected"]), lr.text
        assert r[owner].status_code == 202, r[owner].text
