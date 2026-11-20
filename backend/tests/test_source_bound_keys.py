"""S1.2 source-bound API keys: adversarial tests between two SDK clients (A owns source `src-a`, B owns `src-b`).

Covers source impersonation, cross-client trace modification (every event type), telemetry degradation, forged and
colliding trace ids, unauthorized late events, ledger pre-claiming, agent registration ownership, read_own
boundaries, legacy V2 ingestion, key lifecycle, and legacy/oidc-mode behaviour. Source binding is *client
separation within one deployment*, not shared-SaaS tenant isolation (that is S2).
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app import keys as key_admin
from app.core.config import get_settings
from app.db.models import (
    AgentRegistration,
    ApiKey,
    Handoff,
    IngestLedger,
    IngestRejection,
    RunMetric,
    Span,
    StateTransition,
    ToolCall,
    Trace,
    TraceLink,
)
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import create_key as create_legacy_key


def tid() -> str:
    return secrets.token_hex(16)


def h16() -> str:
    return secrets.token_hex(8)


def now() -> str:
    return datetime.now(UTC).isoformat()


@pytest.fixture
def token_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "token")


@pytest.fixture
def api(factory, migrated, token_mode):
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c


@pytest.fixture
def keys(factory):
    with session_scope(factory) as s:
        out = {
            "a": key_admin.create_key(s, name="client-a", key_type="sdk", sources=["src-a"]).secret,
            "b": key_admin.create_key(s, name="client-b", key_type="sdk", sources=["src-b"]).secret,
            "runner_a": key_admin.create_key(s, name="runner-a", key_type="runner", sources=["src-a"]).secret,
            "multi": key_admin.create_key(s, name="multi", key_type="sdk", sources=["src-a", "src-c"]).secret,
            "agents": key_admin.create_key(s, name="agents-x", key_type="sdk", sources=["src-x"],
                                           agents=["ag-x"]).secret,
        }
    return out


def H(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def send(api, key, events, *, source, agent="ag-1"):
    return api.post("/api/v3/ingest", headers=H(key),
                    json={"schema_version": "3.0", "source": source, "agent_id": agent, "events": events})


def run(t, eid, status="running", agent="ag-1", **kw):
    ev = {"type": "run", "event_id": eid, "trace_id": t, "agent_id": agent, "status": status, "started_at": now()}
    if status != "running":
        ev["ended_at"] = now()
    return {**ev, **kw}


def span(t, eid, **kw):
    return {"type": "span", "event_id": eid, "trace_id": t, "span_id": h16(), "name": "work", "kind": "custom",
            "started_at": now(), "ended_at": now(), **kw}


def b_trace(api, keys, *, complete=True) -> str:
    t = tid()
    evs = [run(t, f"r1-{t}"), span(t, f"s1-{t}")]
    if complete:
        evs.append(run(t, f"r2-{t}", status="completed"))
    r = send(api, keys["b"], evs, source="src-b")
    assert r.status_code == 202 and r.json()["accepted"] == len(evs), r.text
    return t


def snapshot(factory, t):
    with session_scope(factory) as s:
        tr = s.get(Trace, t)
        counts = {m.__name__: s.scalar(select(func.count()).select_from(m).where(m.trace_id == t))
                  for m in (Span, ToolCall, Handoff, StateTransition, TraceLink, RunMetric)}
        return {"status": tr.status, "source": tr.source, "telemetry": tr.telemetry_status,  # type: ignore[union-attr]
                "issues": tr.telemetry_issues, "ended_at": tr.ended_at, **counts}  # type: ignore[union-attr]


# ---- 1. source impersonation -------------------------------------------------------------------------------------

def test_a_key_cannot_write_a_source_it_is_not_bound_to(api, keys, factory) -> None:
    t = tid()
    r = send(api, keys["a"], [run(t, "e1")], source="src-b")
    assert r.status_code == 403 and "may not write source 'src-b'" in r.json()["error"]["message"]
    with session_scope(factory) as s:  # nothing applied: no trace, no ledger entry, no rejection under src-b
        assert s.get(Trace, t) is None
        assert s.scalar(select(func.count()).select_from(IngestLedger).where(IngestLedger.source == "src-b")) == 0


# ---- 2. cross-client trace modification: every event type ------------------------------------------------------

def test_another_client_cannot_modify_a_trace_with_any_event_type(api, keys, factory) -> None:
    t = b_trace(api, keys, complete=False)
    before = snapshot(factory, t)
    sp = h16()
    attacks = [
        span(t, "x-span"),
        {"type": "tool_call", "event_id": "x-tool", "trace_id": t, "tool_name": "issue_refund", "effect": "write",
         "status": "ok", "started_at": now()},
        {"type": "handoff", "event_id": "x-hand", "trace_id": t, "from_agent": "ag-1", "to_agent": "ag-2"},
        {"type": "state_transition", "event_id": "x-state", "trace_id": t, "entity": "order:1"},
        {"type": "link", "event_id": "x-link", "trace_id": t, "from_span_id": sp, "to_span_id": h16()},
        {"type": "metric", "event_id": "x-metric", "trace_id": t, "name": "agenttrace.telemetry_gap", "value": 1.0},
        {"type": "evaluation", "event_id": "x-eval", "trace_id": t, "name": "task_passed", "value": 1.0, "passed": True},
        run(t, "x-end", status="completed"),
    ]
    r = send(api, keys["a"], attacks, source="src-a")
    assert r.status_code == 202
    body = r.json()
    assert body["accepted"] == 0 and len(body["rejected"]) == len(attacks)
    assert all("not_trace_owner" in x["error"] for x in body["rejected"])
    assert snapshot(factory, t) == before  # nothing changed: status, rows, telemetry, end time


# ---- 3. telemetry degradation -------------------------------------------------------------------------------------

def test_another_clients_rejected_events_never_mark_the_owner_incomplete(api, keys, factory) -> None:
    t = tid()
    # before B's trace exists: A sends invalid events naming it (the AD-16 "rejection before the trace exists" path)
    bad = {"type": "tool_call", "event_id": "bad-1", "trace_id": t, "arguments": ["not", "an", "object"]}
    assert send(api, keys["a"], [bad], source="src-a").json()["rejected"]
    r = send(api, keys["b"], [run(t, "r1"), span(t, "s1"), run(t, "r2", status="completed")], source="src-b")
    assert r.status_code == 202 and r.json()["accepted"] == 3
    assert snapshot(factory, t)["telemetry"] == "complete"
    # after: more invalid events and a gap report for B's trace
    send(api, keys["a"], [{**bad, "event_id": "bad-2"},
                          {"type": "metric", "event_id": "gap", "trace_id": t, "name": "agenttrace.telemetry_gap",
                           "value": 1.0}], source="src-a")
    snap = snapshot(factory, t)
    assert snap["telemetry"] == "complete" and not snap["issues"]
    with session_scope(factory) as s:  # A's refusals are kept for audit, under A's source
        srcs = set(s.scalars(select(IngestRejection.source).where(IngestRejection.trace_id == t)))
    assert srcs == {"src-a"}
    # the owner's own rejected event still marks its trace incomplete (AD-16 unchanged)
    send(api, keys["b"], [{**bad, "event_id": "bad-own"}], source="src-b")
    assert snapshot(factory, t)["telemetry"] == "incomplete"


# ---- 4. forged / colliding trace ids, placeholders --------------------------------------------------------------

def test_a_colliding_trace_id_never_merges_two_clients_data(api, keys, factory) -> None:
    t = tid()  # A creates the trace first (squatting B's intended id)
    assert send(api, keys["a"], [span(t, "a-span")], source="src-a").json()["accepted"] == 1  # placeholder owned by A
    r = send(api, keys["b"], [run(t, "b-run"), span(t, "b-span")], source="src-b")
    assert r.json()["accepted"] == 0 and all("not_trace_owner" in x["error"] for x in r.json()["rejected"])
    with session_scope(factory) as s:
        tr = s.get(Trace, t)
        assert tr.source == "src-a" and tr.owner_key_id is not None  # type: ignore[union-attr]
        assert s.scalar(select(func.count()).select_from(Span).where(Span.trace_id == t)) == 1  # only A's
        assert set(s.scalars(select(IngestRejection.source).where(IngestRejection.trace_id == t))) == {"src-b"}
    # ownership is kept when the owner later completes its placeholder
    assert send(api, keys["a"], [run(t, "a-run"), run(t, "a-end", status="completed")], source="src-a").json()["accepted"] == 2
    assert snapshot(factory, t)["source"] == "src-a"


def test_traces_without_a_recorded_owner_are_refused(api, keys, factory) -> None:
    t = tid()
    with session_scope(factory) as s:  # a legacy row (recorded before source ownership)
        s.add(Trace(id=t, agent_id="ag-1", agent_version="1", name="legacy", status="COMPLETED",
                    started_at=datetime.now(UTC), source=None, config={}))
    r = send(api, keys["a"], [span(t, "x")], source="src-a")
    assert r.json()["accepted"] == 0 and "has no recorded owner" in r.json()["rejected"][0]["error"]


def test_server_owned_traces_stay_protected_first(api, keys, factory) -> None:
    t = tid()
    with session_scope(factory) as s:
        s.add(Trace(id=t, agent_id="ag-1", agent_version="1", name="built-in", status="COMPLETED",
                    started_at=datetime.now(UTC), source="in_process", config={}))
    r = send(api, keys["a"], [span(t, "x")], source="src-a")
    assert r.json()["accepted"] == 0 and "recorded by AgentTrace itself" in r.json()["rejected"][0]["error"]


# ---- 5. late events -------------------------------------------------------------------------------------------------

def test_late_events_only_from_the_owner(api, keys, factory) -> None:
    t = b_trace(api, keys)  # completed
    r = send(api, keys["a"], [span(t, "late-a")], source="src-a")
    assert r.json()["accepted"] == 0
    r = send(api, keys["b"], [span(t, "late-b")], source="src-b")
    assert r.json()["accepted"] == 1 and r.json()["late"] == 1  # the owner's late evidence is accepted (AD-16)


# ---- 6. ledger pre-claiming -----------------------------------------------------------------------------------------

def test_another_client_cannot_pre_claim_the_owners_event_ids(api, keys, factory) -> None:
    t = tid()
    assert send(api, keys["a"], [run(t, "e-1")], source="src-b").status_code == 403  # cannot use B's ledger
    r = send(api, keys["b"], [run(t, "e-1")], source="src-b")
    assert r.json()["accepted"] == 1 and r.json()["duplicates"] == 0


# ---- 7. agent bindings and registration ownership -----------------------------------------------------------------

def register(api, key, agent, **kw):
    return api.post("/api/v3/agents/register", headers=H(key), json={"agent_id": agent, "display_name": agent, **kw})


def test_agent_registration_belongs_to_its_source(api, keys, factory) -> None:
    assert register(api, keys["b"], "ag-b").status_code == 200  # source derived from B's only source
    with session_scope(factory) as s:
        assert s.get(AgentRegistration, "ag-b").owner_source == "src-b"  # type: ignore[union-attr]
    r = register(api, keys["a"], "ag-b")
    assert r.status_code == 409 and r.json()["error"]["details"]["code"] == "not_registration_owner"
    assert register(api, keys["b"], "ag-b").status_code == 200  # the owner can re-register
    r = register(api, keys["multi"], "ag-m")  # several sources and none declared
    assert r.status_code == 422 and r.json()["error"]["code"] == "source_required"
    assert register(api, keys["multi"], "ag-m", source="src-c").status_code == 200
    assert register(api, keys["a"], "ag-z", source="src-b").status_code == 403


def test_allowed_agents_bind_ingest_and_registration(api, keys) -> None:
    t = tid()
    assert send(api, keys["agents"], [run(t, "r", agent="ag-x")], source="src-x", agent="ag-x").json()["accepted"] == 1
    r = send(api, keys["agents"], [run(tid(), "r")], source="src-x", agent="ag-y")
    assert r.status_code == 403 and "may not write agent 'ag-y'" in r.json()["error"]["message"]
    r = send(api, keys["agents"], [run(tid(), "r2", agent="ag-y")], source="src-x", agent="ag-x")  # per-event agent
    assert r.json()["accepted"] == 0 and "not authorized" in r.json()["rejected"][0]["error"]
    assert register(api, keys["agents"], "ag-y").status_code == 403


# ---- 8. read_own ----------------------------------------------------------------------------------------------------

def test_read_own_reads_only_owned_traces_and_does_not_disclose_others(api, keys) -> None:
    own = tid()
    assert send(api, keys["runner_a"], [run(own, "r"), run(own, "e", status="completed")], source="src-a").status_code == 202
    other = b_trace(api, keys)
    for path in ("/api/traces/{}", "/api/v3/traces/{}/events", "/api/v3/traces/{}/findings"):
        assert api.get(path.format(own), headers=H(keys["runner_a"])).status_code == 200, path
        theirs = api.get(path.format(other), headers=H(keys["runner_a"]))
        missing = api.get(path.format(tid()), headers=H(keys["runner_a"]))
        assert theirs.status_code == missing.status_code == 404, path
        assert theirs.json() == missing.json(), path  # indistinguishable from a trace that does not exist
    assert api.get("/api/traces", headers=H(keys["runner_a"])).status_code == 403  # no listing
    assert api.get("/api/v3/agents", headers=H(keys["runner_a"])).status_code == 403


# ---- 9. legacy V2 ingestion -----------------------------------------------------------------------------------------

def v2(api, key, t, *, source=None, agent="ag-1"):
    body = {"trace_id": t, "agent_id": agent, "started_at": now(), "status": "COMPLETED", "ended_at": now(),
            "spans": [{"span_id": h16(), "name": "s", "kind": "custom", "started_at": now(), "ended_at": now(),
                       "status": "OK"}]}
    if source:
        body["source"] = source
    return api.post("/api/ingest/traces", headers=H(key), json=body)


def test_v2_ingest_is_source_bound(api, keys, factory) -> None:
    t = tid()
    assert v2(api, keys["a"], t).status_code == 202  # source derived from A's only source
    with session_scope(factory) as s:
        tr = s.get(Trace, t)
        assert tr.source == "src-a" and tr.owner_key_id is not None  # type: ignore[union-attr]
    r = v2(api, keys["b"], t)  # into A's trace
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_trace_owner"
    other = b_trace(api, keys)  # a V3 trace owned by B
    assert v2(api, keys["a"], other).status_code == 409
    r = v2(api, keys["multi"], tid())
    assert r.status_code == 422 and r.json()["error"]["code"] == "source_required"
    assert v2(api, keys["multi"], tid(), source="src-c").status_code == 202
    assert v2(api, keys["a"], tid(), source="src-b").status_code == 403
    assert v2(api, keys["a"], tid(), source="in_process").status_code == 422


# ---- 10. key lifecycle ---------------------------------------------------------------------------------------------

def test_expired_revoked_and_rotated_keys(api, factory) -> None:
    with session_scope(factory) as s:
        ck = key_admin.create_key(s, name="ci", key_type="runner", sources=["src-ci"])
        kid, secret = ck.key.id, ck.secret
        assert ck.key.key_hash != secret and secret not in repr(ck.key.__dict__)  # only the hash is stored
        assert ck.key.expires_at is not None  # 90 days by default
    ok = lambda k: send(api, k, [run(tid(), secrets.token_hex(4))], source="src-ci").status_code  # noqa: E731
    assert ok(secret) == 202
    with session_scope(factory) as s:
        new = key_admin.rotate_key(s, kid, grace_hours=1)
        new_secret = new.secret
        assert new.key.rotated_from == kid and new.key.allowed_sources == ["src-ci"]
    assert ok(secret) == 202 and ok(new_secret) == 202  # both work during the grace period
    with session_scope(factory) as s:
        s.execute(update(ApiKey).where(ApiKey.id == kid).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    r = send(api, secret, [run(tid(), "x")], source="src-ci")
    assert r.status_code == 401 and "expired" in r.json()["error"]["message"]
    with session_scope(factory) as s:
        key_admin.revoke_key(s, new.key.id)
    assert ok(new_secret) == 401


@pytest.mark.parametrize("kw,match", [
    ({"key_type": "sdk", "sources": []}, "at least one source"),
    ({"key_type": "sdk", "sources": ["in_process"]}, "reserved"),
    ({"key_type": "sdk", "sources": ["bad source"]}, "invalid source"),
    ({"key_type": "sdk", "sources": ["a"], "scopes": ["approve"]}, "may only hold"),
    ({"key_type": "service", "sources": ["a"]}, "never ingests"),
    ({"key_type": "service", "sources": [], "scopes": ["ingest"]}, "may only hold"),
    ({"key_type": "sdk", "sources": ["a"], "no_expiry_reason": "  "}, "needs a reason"),
    ({"key_type": "admin", "sources": ["a"]}, "key type"),
])
def test_key_creation_validates_types_scopes_and_sources(factory, kw, match) -> None:
    with session_scope(factory) as s, pytest.raises(ValueError, match=match):
        key_admin.create_key(s, name="k", **kw)


def test_non_expiring_keys_are_explicit_and_visible(factory, capsys) -> None:
    with session_scope(factory) as s:
        ck = key_admin.create_key(s, name="ops", key_type="sdk", sources=["src-o"], no_expiry_reason="pilot ingest")
        assert ck.key.expires_at is None and ck.key.expiry_override == "pilot ingest"
        assert "NON-EXPIRING (pilot ingest)" in key_admin.describe(ck.key)
        assert ck.secret not in key_admin.describe(ck.key)


def test_a_stored_scope_beyond_its_type_is_never_honoured(api, factory) -> None:
    with session_scope(factory) as s:
        ck = key_admin.create_key(s, name="sneaky", key_type="sdk", sources=["src-s"])
        s.execute(update(ApiKey).where(ApiKey.id == ck.key.id).values(scopes=["ingest", "read", "operate"]))
    assert api.get("/api/traces", headers=H(ck.secret)).status_code == 403  # an sdk key never reads everything


# ---- 11. legacy keys and modes ------------------------------------------------------------------------------------

def test_legacy_unbound_keys_keep_their_behaviour_where_binding_is_off(api, keys, factory) -> None:
    with session_scope(factory) as s:
        legacy = create_legacy_key(s, "dev", ["ingest", "read"])
    t = b_trace(api, keys)
    r = send(api, legacy, [span(t, "legacy-span")], source="anything")  # token mode, binding not required
    assert r.status_code == 202 and r.json()["accepted"] == 1  # unchanged development behaviour


def test_binding_can_be_required_outside_oidc_mode(api, factory, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "require_source_binding", True)
    with session_scope(factory) as s:
        legacy = create_legacy_key(s, "dev", ["ingest", "read"])
    r = send(api, legacy, [run(tid(), "e")], source="src-a")
    assert r.status_code == 403 and "not bound to any source" in r.json()["error"]["message"]
    assert api.get("/api/traces", headers=H(legacy)).status_code == 200  # reads with `read` are unaffected


def test_local_mode_is_unchanged(factory, migrated) -> None:
    assert get_settings().auth_mode == "local"
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        t = tid()
        r = c.post("/api/v3/ingest", json={"schema_version": "3.0", "source": "dev-src", "agent_id": "ag-1",
                                           "events": [run(t, "e")]})
        assert r.status_code == 202 and r.json()["accepted"] == 1


# ---- 12. pre-push review additions ---------------------------------------------------------------------------------

def test_revocation_is_immediate_even_during_a_rotation_grace_period(api, factory) -> None:
    with session_scope(factory) as s:
        old = key_admin.create_key(s, name="ci2", key_type="runner", sources=["src-ci"])
        new = key_admin.rotate_key(s, old.key.id, grace_hours=24)
    code = lambda k: send(api, k, [run(tid(), secrets.token_hex(4))], source="src-ci").status_code  # noqa: E731
    assert code(old.secret) == 202 and code(new.secret) == 202  # grace: both valid
    with session_scope(factory) as s:
        key_admin.revoke_key(s, old.key.id)
    assert code(old.secret) == 401  # the very next request, although the grace period has ~24 h left
    assert code(new.secret) == 202
    with session_scope(factory) as s:
        key_admin.revoke_key(s, new.key.id)
    assert code(new.secret) == 401
    with session_scope(factory) as s, pytest.raises(ValueError, match="cannot rotate a revoked key"):
        key_admin.rotate_key(s, old.key.id)  # a revoked key can't be rotated back to life


def test_secrets_never_appear_in_responses_logs_or_listings(api, factory, monkeypatch, caplog, capsys) -> None:
    import logging

    import app.db.session as dbs

    monkeypatch.setattr(dbs, "get_session_factory", lambda *a, **k: factory)  # the CLI must use the test database
    caplog.set_level(logging.DEBUG)
    assert key_admin.main(["create", "--name", "cli-key", "--type", "sdk", "--sources", "src-cli"]) == 0
    created = capsys.readouterr().out
    secret = created.split("store it now): ")[1].strip()
    assert secret.startswith("atk_") and created.count(secret) == 1  # printed once, at creation
    assert key_admin.main(["create", "--name", "forever", "--type", "sdk", "--sources", "src-cli", "--no-expiry",
                           "--reason", "pilot"]) == 0
    forever = capsys.readouterr().out.split("store it now): ")[1].strip()
    with session_scope(factory) as s:
        hashes = [k.key_hash for k in s.scalars(select(ApiKey))]
    responses = [send(api, secret, [run(tid(), "e1")], source="src-cli"),
                 send(api, secret, [run(tid(), "e2")], source="src-other"),  # 403
                 send(api, secret + "x", [run(tid(), "e3")], source="src-cli"),  # 401
                 api.get("/api/traces", headers=H(secret))]  # 403
    with session_scope(factory) as s:
        s.execute(update(ApiKey).where(ApiKey.name == "cli-key").values(expires_at=datetime.now(UTC)))
    responses.append(send(api, secret, [run(tid(), "e4")], source="src-cli"))  # 401 expired
    assert [r.status_code for r in responses] == [202, 403, 401, 403, 401]
    assert key_admin.main(["rotate", "--key", "forever"]) == 0
    rotated = capsys.readouterr().out.split("store it now): ")[1].split("\n")[0].strip()
    assert key_admin.main(["list"]) == 0
    listing = capsys.readouterr().out
    assert "NON-EXPIRING (pilot)" in listing and "cli-key" in listing
    logs = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for value in [secret, forever, rotated, *hashes]:
        assert value not in listing, "listing leaks a secret or hash"
        assert value not in logs, "logs leak a secret or hash"
        assert all(value not in r.text for r in responses), "a response leaks a secret or hash"
    assert any("non-expiring API key created" in r.getMessage() for r in caplog.records)  # audited in logs


@pytest.mark.parametrize("key_type", ["sdk", "runner"])
def test_sdk_and_runner_keys_never_exceed_their_type(api, factory, key_type) -> None:
    with session_scope(factory) as s, pytest.raises(ValueError, match="may only hold"):
        key_admin.create_key(s, name="x", key_type=key_type, sources=["src-t"], scopes=["ingest", "read"])
    with session_scope(factory) as s:
        ck = key_admin.create_key(s, name="t", key_type=key_type, sources=["src-t"])
        # a tampered row (direct database edit) still gets no more than the type allows
        s.execute(update(ApiKey).where(ApiKey.id == ck.key.id)
                  .values(scopes=["ingest", "read_own", "read", "operate", "approve"]))
    h = H(ck.secret)
    assert api.get("/api/traces", headers=h).status_code == 403
    assert api.get("/api/v3/policies", headers=h).status_code == 403
    assert api.post("/api/v3/refund/run", headers=h, json={}).status_code == 403
    assert api.post("/api/agents/refund_agent/rollback", headers=h, json={}).status_code == 403
    with session_scope(factory) as s, pytest.raises(ValueError, match="may only hold"):
        key_admin.rotate_key(s, ck.key.id)  # rotation can't launder the tampered scopes into a new key
    assert send(api, ck.secret, [run(tid(), "ok")], source="src-t").status_code == 202  # its own scopes still work


def test_ad16_guarantees_hold_for_source_bound_keys(api, keys, factory) -> None:
    from app.db.models import PolicyFinding
    from refund_agent.config import RefundAgentConfig
    from refund_agent.policies import seed_policies
    from refund_agent.runner import case_by_key, run_case

    with session_scope(factory) as s:
        seed_policies(s)
    r = run_case(factory, case_by_key("rf-expired"), RefundAgentConfig(enforcement="preflight"))
    with session_scope(factory) as s:
        real_ref = s.scalar(select(PolicyFinding.tool_call_ref).where(PolicyFinding.trace_id == r["trace_id"],
                                                                      PolicyFinding.stage == "preflight"))
        before = snapshot(factory, r["trace_id"])
    assert real_ref
    # 1. the server-owned guard still runs first: a bound key can't add evidence to a built-in trace
    out = send(api, keys["a"], [span(r["trace_id"], "evil")], source="src-a").json()
    assert out["accepted"] == 0 and "recorded by AgentTrace itself" in out["rejected"][0]["error"]
    assert snapshot(factory, r["trace_id"]) == before
    # 2. reserved sources can't be sent (nor bound)
    assert send(api, keys["a"], [run(tid(), "r")], source="in_process").status_code == 422
    # 3. forged enforcement and a copied real gateway reference stay unverified on the owner's own trace
    t = tid()
    out = send(api, keys["a"], [run(t, "r1"), {"type": "tool_call", "event_id": "t1", "trace_id": t,
                                               "tool_name": "issue_refund", "effect": "write", "status": "blocked",
                                               "attempted": True, "applied_effect": False, "enforcement": "enforced",
                                               "gateway_ref": real_ref, "started_at": now()}], source="src-a").json()
    assert out["accepted"] == 2 and out["untrusted_gateway_refs_ignored"] == 1
    with session_scope(factory) as s:
        tc = s.scalar(select(ToolCall).where(ToolCall.trace_id == t))
        assert tc.gateway_ref is None and tc.enforcement_verified is False  # type: ignore[union-attr]
        assert tc.enforcement_basis == "unverified_claim"  # type: ignore[union-attr]
    # 4. the owner's own gap report still marks its trace incomplete
    send(api, keys["a"], [{"type": "metric", "event_id": "gap", "trace_id": t, "name": "agenttrace.telemetry_gap",
                           "value": 2.0}], source="src-a")
    assert snapshot(factory, t)["telemetry"] == "incomplete"
