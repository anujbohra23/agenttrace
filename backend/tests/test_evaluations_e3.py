"""E3 durable evaluations: identity and idempotency, ownership (runner keys, sources, traces), append-only run records,
server-side evidence verification (AD-16 completeness), lifecycle (completed / incomplete / abandoned), concurrency,
and that no score or verdict is produced."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from agenttrace_runner.contract import RunConfig
from agenttrace_runner.contract import config_hash as runner_config_hash
from app import keys as key_admin
from app.core.config import get_settings
from app.db.models import AdminAuditEvent, AgentEvalRun, AgentEvaluation, ApiKey
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import create_key as legacy_key

pytestmark = pytest.mark.db
AGENT, SRC = "agent-x", "src-a"
T0 = datetime(2026, 11, 25, 9, tzinfo=UTC)
CASES = [{"id": "c1", "input": {"q": "one"}}, {"id": "c2", "input": {"q": "two"}}]
CFG = RunConfig(name="baseline", entrypoint="sample", settings={"temperature": 0})


def bearer(k: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {k}"}


@pytest.fixture
def env(factory, migrated, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        with session_scope(factory) as s:
            keys = {
                "op": legacy_key(s, "ops", ["read", "operate"]),
                "runner": key_admin.create_key(s, name="runner-a", key_type="runner", sources=[SRC]).secret,
                "runner_b": key_admin.create_key(s, name="runner-b", key_type="runner", sources=[SRC]).secret,
                "runner_other": key_admin.create_key(s, name="runner-o", key_type="runner", sources=["src-b"]).secret,
                "sdk": key_admin.create_key(s, name="sdk-a", key_type="sdk", sources=[SRC]).secret,
                "reader": key_admin.create_key(s, name="svc", key_type="service", sources=[], scopes=["read"]).secret,
            }
        d = c.post("/api/v3/datasets", json={"name": "ds", "agent_id": AGENT, "source": SRC},
                   headers=bearer(keys["op"])).json()
        v = c.post(f"/api/v3/datasets/{d['id']}/versions", json={"cases": CASES}, headers=bearer(keys["op"])).json()
        yield {"c": c, "keys": keys, "dataset": d, "version": v, "factory": factory}


def body(e: dict[str, Any], key: str = "eval-key-0001", **over: Any) -> dict[str, Any]:
    b = {"idempotency_key": key, "dataset_id": e["dataset"]["id"], "dataset_version": 1,
         "dataset_hash": e["version"]["content_hash"],
         "configs": [{**CFG.model_dump(mode="json"), "config_hash": runner_config_hash(CFG)}], "repeats": 1,
         "runner": {"version": "0.3.0", "python_version": "3.12"},
         "git": {"repository": "org/repo", "sha": "a" * 40, "pull_request": 7}}
    return {**b, **over}


def create(e: dict[str, Any], who: str = "runner", **over: Any):
    return e["c"].post("/api/v3/evaluations", json=body(e, **over), headers=bearer(e["keys"][who]))


def trace(e: dict[str, Any], who: str = "runner", *, status: str = "completed", agent: str = AGENT, src: str = SRC,
          gap: bool = False) -> str:
    """A real trace, created through ingest under ``who``'s key (so the server records that key as its owner)."""
    tid = uuid.uuid4().hex
    ev: dict[str, Any] = {"type": "run", "event_id": f"run-{tid}", "trace_id": tid, "agent_id": agent,
                          "status": status, "started_at": T0.isoformat()}
    if status != "running":
        ev["ended_at"] = (T0 + timedelta(seconds=3)).isoformat()
    events = [ev]
    if gap:
        events.append({"type": "metric", "event_id": f"gap-{tid}", "trace_id": tid, "name": "agenttrace.telemetry_gap",
                       "value": 1.0, "details": {"missing": ["x"]}})
    r = e["c"].post("/api/v3/ingest", json={"schema_version": "3.0", "source": src, "agent_id": agent, "events": events},
                    headers=bearer(e["keys"][who]))
    assert r.status_code == 202, r.text
    return tid


def run(ev_id: str, case: str = "c1", repeat: int = 0, *, status: str = "completed", trace_id: str | None = None,
        **extra: Any) -> dict[str, Any]:
    return {"evaluation_id": ev_id, "config_name": "baseline", "config_hash": runner_config_hash(CFG), "case_id": case,
            "repeat_index": repeat, "status": status, "trace_id": trace_id, "metrics": [], "passed": True, **extra}


def put(e: dict[str, Any], ev_id: str, payload: dict[str, Any], who: str = "runner"):
    return e["c"].put(f"/api/v3/evaluations/{ev_id}/runs/{payload['config_name']}/{payload['case_id']}/"
                      f"{payload['repeat_index']}", json=payload, headers=bearer(e["keys"][who]))


def finalize(e: dict[str, Any], ev_id: str, status: str = "completed", who: str = "runner"):
    return e["c"].post(f"/api/v3/evaluations/{ev_id}/finalize", json={"runner_status": status},
                       headers=bearer(e["keys"][who]))


def refusals(e: dict[str, Any]) -> list[str]:
    with session_scope(e["factory"]) as s:
        return [r.details["code"] for r in s.scalars(select(AdminAuditEvent).where(
            AdminAuditEvent.action == "evaluation.upload_refused").order_by(AdminAuditEvent.at))]


# ---- happy path, identity and idempotency ----------------------------------------------------------------------

def test_a_complete_evaluation_with_verified_evidence_and_no_verdict(env) -> None:
    r = create(env)
    assert r.status_code == 201, r.text
    ev = r.json()
    assert ev["status"] == "running" and ev["expected_runs"] == 2 and ev["runner"]["key_id"]
    assert ev["dataset"] == {"id": env["dataset"]["id"], "version": 1, "content_hash": env["version"]["content_hash"],
                             "version_id": env["version"]["id"]}
    assert ev["git"] == {"repository": "org/repo", "sha": "a" * 40, "pull_request": 7}
    assert "git" in ev["provenance"]["runner_reported"] and "trace ownership" in ev["provenance"]["server_verified"]
    again = create(env)  # a restarted runner resumes the same evaluation
    assert again.status_code == 200 and again.json()["id"] == ev["id"] and again.json()["created"] is False
    for case in ("c1", "c2"):
        p = run(ev["id"], case, trace_id=trace(env))
        first = put(env, ev["id"], p)
        assert first.status_code == 201 and first.json()["verification"] == "verified_complete", first.text
        assert put(env, ev["id"], p).status_code == 200  # identical retry: nothing changes
    done = finalize(env, ev["id"])
    assert done.status_code == 200 and done.json()["status"] == "completed", done.text
    assert done.json()["summary"]["verification"] == {"verified_complete": 2} and done.json()["summary"]["missing"] == 0
    assert done.json()["summary"]["evidence"]["status"] == "all_verified"
    assert done.json()["summary"]["evidence"]["scorable_runs"] == 2
    assert finalize(env, ev["id"], "aborted").json()["status"] == "completed"  # finalizing again changes nothing
    text_ = json.dumps(done.json())
    assert '"score"' not in text_ and '"verdict"' not in text_ and '"passed"' not in text_  # no E4/E5 judgement
    runs = env["c"].get(f"/api/v3/evaluations/{ev['id']}/runs", headers=bearer(env["keys"]["reader"])).json()["items"]
    assert [r["case_id"] for r in runs] == ["c1", "c2"] and runs[0]["reported"]["passed"] is True  # kept as a claim
    with session_scope(env["factory"]) as s:
        actions = [a.action for a in s.scalars(select(AdminAuditEvent).where(AdminAuditEvent.target_id == ev["id"]))]
    assert sorted(actions) == ["evaluation.created", "evaluation.finalized"]


def test_reusing_an_idempotency_key_for_different_content_is_a_conflict(env) -> None:
    ev = create(env).json()
    r = create(env, repeats=3)
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_conflict"
    assert "idempotency_conflict" in refusals(env)
    other = create(env, who="runner_b")  # the same key name under another runner key is a separate evaluation
    assert other.status_code == 201 and other.json()["id"] != ev["id"]


def test_concurrent_creation_and_uploads_are_transactional(env) -> None:
    out: list[Any] = []

    def go(fn: Any) -> None:
        out.append(fn())

    def parallel(fn: Any, n: int = 8) -> list[Any]:
        out.clear()
        ts = [threading.Thread(target=go, args=(fn,)) for _ in range(n)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        return list(out)

    created = parallel(lambda: create(env, key="parallel-0001"))
    assert sorted(r.status_code for r in created) == [200] * 7 + [201] and len({r.json()["id"] for r in created}) == 1
    ev_id = created[0].json()["id"]
    tid = trace(env)
    same = parallel(lambda: put(env, ev_id, run(ev_id, trace_id=tid)))
    assert sorted(r.status_code for r in same) == [200] * 7 + [201]
    tids = [trace(env) for _ in range(8)]
    it = iter(range(8))
    lock = threading.Lock()

    def different() -> Any:
        with lock:
            i = next(it)
        return put(env, ev_id, run(ev_id, "c2", trace_id=tids[i]))
    rs = parallel(different)
    assert sorted(r.status_code for r in rs) == [201] + [409] * 7
    winner = next(r.json()["trace_id"] for r in rs if r.status_code == 201)
    with session_scope(env["factory"]) as s:
        stored = s.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev_id)).all()
    assert len(stored) == 2 and {r.trace_id for r in stored if r.case_id == "c2"} == {winner}


# ---- authorization ----------------------------------------------------------------------------------------------

def test_who_may_create_an_evaluation(env) -> None:
    c = env["c"]
    for who in ("op", "sdk", "reader"):  # people, SDK and read keys never create evaluations
        assert create(env, who=who).status_code == 403, who
    r = create(env, who="runner_other")  # a runner bound to another source cannot even see the dataset
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert create(env, dataset_hash="0" * 64).json()["error"]["code"] == "dataset_hash_mismatch"
    assert create(env, dataset_version=9).status_code == 404
    bad = body(env)
    bad["configs"][0]["settings"] = {"temperature": 1}  # content no longer matches the declared hash
    assert c.post("/api/v3/evaluations", json=bad, headers=bearer(env["keys"]["runner"])).json()["error"]["code"] == \
        "config_hash_mismatch"
    with session_scope(env["factory"]) as s:
        s.execute(update(ApiKey).where(ApiKey.name == "runner-a").values(revoked_at=text("now()")))
    assert create(env).status_code == 401


def test_local_mode_cannot_create_evaluations(factory, migrated) -> None:
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        r = c.post("/api/v3/evaluations", json={"idempotency_key": "x" * 8, "dataset_id": "0" * 32, "dataset_version": 1,
                                                "dataset_hash": "0" * 64, "configs": [{"name": "a", "entrypoint": "e",
                                                "config_hash": "0" * 64}], "repeats": 1, "runner": {"version": "1"}})
    assert r.status_code == 403 and r.json()["error"]["code"] == "runner_key_required"


def test_a_runner_can_never_touch_another_runners_evaluation(env) -> None:
    ev = create(env).json()
    c, kb = env["c"], bearer(env["keys"]["runner_b"])
    tid_b = trace(env, who="runner_b")
    assert put(env, ev["id"], run(ev["id"], trace_id=tid_b), who="runner_b").status_code == 404
    assert c.post(f"/api/v3/evaluations/{ev['id']}/heartbeat", headers=kb).status_code == 404
    assert finalize(env, ev["id"], who="runner_b").status_code == 404
    assert c.get(f"/api/v3/evaluations/{ev['id']}", headers=kb).status_code == 404
    assert c.get(f"/api/v3/evaluations/{ev['id']}/runs", headers=kb).status_code == 404
    assert c.get("/api/v3/evaluations", headers=kb).json()["items"] == []
    assert [x["id"] for x in c.get("/api/v3/evaluations", headers=bearer(env["keys"]["runner"])).json()["items"]] == \
        [ev["id"]]
    assert c.get(f"/api/v3/evaluations/{ev['id']}", headers=bearer(env["keys"]["reader"])).status_code == 200
    assert c.get("/api/v3/evaluations", headers=bearer(env["keys"]["sdk"])).status_code == 403
    assert refusals(env).count("foreign_evaluation") == 3
    assert create(env).json()["status"] == "running"  # untouched


def test_uploads_must_reference_the_runners_own_traces(env) -> None:
    ev_id = create(env).json()["id"]
    cases = {"another key's trace (same source)": trace(env, who="sdk"),
             "a trace of another agent": trace(env, agent="agent-y"),
             "a trace that does not exist": uuid.uuid4().hex}
    for why, tid in cases.items():
        r = put(env, ev_id, run(ev_id, trace_id=tid))
        assert r.status_code == 409 and r.json()["error"]["code"] == "foreign_trace", why
    assert refusals(env).count("foreign_trace") == 3
    tid = trace(env)
    assert put(env, ev_id, run(ev_id, "c1", trace_id=tid)).status_code == 201
    reused = put(env, ev_id, run(ev_id, "c2", trace_id=tid))  # one trace is evidence for one run only
    assert reused.status_code == 409 and reused.json()["error"]["code"] == "trace_already_recorded"
    other_ev = create(env, key="second-eval-01").json()["id"]
    assert put(env, other_ev, run(other_ev, trace_id=tid)).json()["error"]["code"] == "trace_already_recorded"
    assert put(env, ev_id, run(ev_id, "c2", status="refused", trace_id=trace(env))).json()["error"]["code"] == \
        "refused_with_trace"
    # an executed run whose telemetry never arrived (e.g. throttled) is recorded as evidence, never refused or verified
    lost = put(env, ev_id, run(ev_id, "c2", status="failed"))
    assert lost.status_code == 201 and lost.json()["verification"] == "evidence_incomplete"
    assert lost.json()["verification_reasons"] == ["runner reported failed", "no trace"]


@pytest.mark.parametrize("mutate,code", [
    (lambda p: {**p, "case_id": "c2"}, "path_mismatch"),
    (lambda p: {**p, "config_hash": "0" * 64}, "config_hash_mismatch"),
    (lambda p: {**p, "status": "passed"}, "invalid_run"),
])
def test_run_records_are_validated(env, mutate, code) -> None:
    ev_id = create(env).json()["id"]
    p = mutate(run(ev_id, trace_id=trace(env)))
    r = env["c"].put(f"/api/v3/evaluations/{ev_id}/runs/baseline/c1/0", json=p, headers=bearer(env["keys"]["runner"]))
    assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text


def test_slots_outside_the_evaluation_are_refused(env) -> None:
    ev_id = create(env).json()["id"]
    for p, code in ((run(ev_id, "c9", trace_id=trace(env)), "unknown_case"),
                    (run(ev_id, repeat=1, trace_id=trace(env)), "unknown_repeat"),
                    ({**run(ev_id, trace_id=trace(env)), "config_name": "other"}, "unknown_config")):
        assert put(env, ev_id, p).json()["error"]["code"] == code


def test_nul_characters_in_agent_output_never_lose_the_record(env) -> None:
    """Agent output is untrusted and may hold U+0000 (e.g. a process command line), which PostgreSQL JSON cannot
    store: the record is kept with U+FFFD and a server note, and an identical retry is still idempotent."""
    ev_id = create(env).json()["id"]
    p = run(ev_id, trace_id=trace(env), output={"cmdline": "python\x00-m\x00agent", "k\x00ey": ["a\x00"]})
    first = put(env, ev_id, p)
    assert first.status_code == 201, first.text
    rep = first.json()["reported"]
    assert rep["output"] == {"cmdline": "python\ufffd-m\ufffdagent", "k\ufffdey": ["a\ufffd"]}
    assert rep["_server"]["nul_characters_replaced"] == 4
    assert put(env, ev_id, p).status_code == 200  # same sanitized content: no conflict, no second row
    forged = put(env, ev_id, {**run(ev_id, "c2", trace_id=trace(env)), "_server": {"nul_characters_replaced": 0}})
    assert forged.status_code == 422 and forged.json()["error"]["code"] == "reserved_field"


# ---- append-only results ----------------------------------------------------------------------------------------

def test_accepted_results_are_never_overwritten(env) -> None:
    ev_id = create(env).json()["id"]
    tid = trace(env)
    assert put(env, ev_id, run(ev_id, trace_id=tid, output={"answer": "A"})).status_code == 201
    r = put(env, ev_id, run(ev_id, trace_id=tid, output={"answer": "B"}))
    assert r.status_code == 409 and r.json()["error"]["code"] == "run_conflict"
    assert "run_conflict" in refusals(env)
    stored = env["c"].get(f"/api/v3/evaluations/{ev_id}/runs", headers=bearer(env["keys"]["runner"])).json()["items"]
    assert stored[0]["reported"]["output"] == {"answer": "A"}
    for sql in ("UPDATE agent_eval_runs SET reported = '{}'::jsonb", "UPDATE agent_eval_runs SET trace_id = NULL",
                "DELETE FROM agent_eval_runs", "DELETE FROM agent_evaluations",
                "UPDATE agent_evaluations SET runner_key_id = 'x'", "UPDATE agent_evaluations SET dataset_hash = 'x'"):
        with env["factory"]() as s, pytest.raises(DBAPIError, match=r"immutable|never"):
            s.execute(text(sql))
            s.commit()
    finalize(env, ev_id, "completed")
    with env["factory"]() as s, pytest.raises(DBAPIError, match="closed evaluation never changes"):
        s.execute(text("UPDATE agent_evaluations SET status = 'running'"))
        s.commit()
    with env["factory"]() as s, pytest.raises(DBAPIError, match="closed evaluation never change"):
        s.execute(text("UPDATE agent_eval_runs SET verification = 'verified_complete'"))
        s.commit()


# ---- evidence verification and lifecycle ------------------------------------------------------------------------

def test_missing_or_incomplete_telemetry_is_never_verified(env) -> None:
    ev = create(env, repeats=3).json()
    ev_id = ev["id"]
    cases = [
        (run(ev_id, "c1", 0, trace_id=trace(env, gap=True)), "telemetry is incomplete"),
        (run(ev_id, "c1", 1, status="timeout", trace_id=trace(env, status="failed")), "runner reported timeout"),
        (run(ev_id, "c1", 2, trace_id=trace(env), metrics=[{"name": "relay_delivery_incomplete", "value": True}]),
         "runner flagged relay_delivery_incomplete"),
    ]
    for p, reason in cases:
        r = put(env, ev_id, p)
        assert r.status_code == 201 and r.json()["verification"] == "evidence_incomplete", r.text
        assert reason in r.json()["verification_reasons"], r.json()
    refused = put(env, ev_id, run(ev_id, "c2", 0, status="refused"))
    assert refused.json()["verification"] == "not_executed"
    done = finalize(env, ev_id).json()  # c2 r1 and r2 never arrived
    assert done["status"] == "incomplete" and done["status_reason"] == "2 of 6 runs not recorded"
    assert done["summary"]["verification"] == {"evidence_incomplete": 3, "not_executed": 1}
    assert done["summary"]["evidence"] == {"status": "none_verified", "scorable_runs": 0, "unverified_runs": 3,
                                           "not_executed_runs": 1, "missing_runs": 2}


def test_completion_means_every_run_is_accounted_for_not_that_evidence_is_verified(env) -> None:
    """Every slot has a record (one verified, one throttled with no trace, two failed or with a telemetry gap): the
    execution is complete, but only the verified run is scorable, and nothing counts the others as successes."""
    ev_id = create(env, repeats=2).json()["id"]
    put(env, ev_id, run(ev_id, "c1", 0, trace_id=trace(env)))
    lost = put(env, ev_id, run(ev_id, "c1", 1, status="failed", error={"category": "terminal_event_missing",
                                                                         "message": "HTTP 429 from ingest"}))
    assert lost.status_code == 201 and lost.json()["trace_id"] is None
    assert lost.json()["verification_reasons"] == ["runner reported failed", "no trace"]
    put(env, ev_id, run(ev_id, "c2", 0, trace_id=trace(env, gap=True)))
    put(env, ev_id, run(ev_id, "c2", 1, status="failed", trace_id=trace(env, status="failed")))
    done = finalize(env, ev_id).json()
    assert done["status"] == "completed" and done["status_reason"] is None and done["summary"]["missing"] == 0
    assert done["summary"]["evidence"] == {"status": "partially_verified", "scorable_runs": 1, "unverified_runs": 3,
                                           "not_executed_runs": 0, "missing_runs": 0}
    assert done["summary"]["per_config"]["baseline"] == {
        "expected": 4, "recorded": 4, "missing": 0, "verification": {"verified_complete": 1, "evidence_incomplete": 3}}
    assert "status_meaning" in done and '"passed"' not in json.dumps(done)
    # only the verified run would be scorable; the trace-less one is kept as evidence, not discarded
    runs = env["c"].get(f"/api/v3/evaluations/{ev_id}/runs", headers=bearer(env["keys"]["reader"])).json()["items"]
    assert len(runs) == 4 and sum(r["verification"] == "verified_complete" for r in runs) == 1
    assert next(r for r in runs if r["repeat_index"] == 1 and r["case_id"] == "c1")["reported"]["error"]["message"] == \
        "HTTP 429 from ingest"


def test_a_resume_never_duplicates_overwrites_or_reattributes_runs(env) -> None:
    first = create(env, key="resume-key-01").json()
    t1 = trace(env)
    p1 = run(first["id"], "c1", trace_id=t1, output={"answer": "A"})
    assert put(env, first["id"], p1).status_code == 201
    resumed = create(env, key="resume-key-01")  # the restarted runner
    assert resumed.status_code == 200 and resumed.json()["id"] == first["id"]
    assert resumed.json()["summary"]["recorded"] == 1
    seen = env["c"].get(f"/api/v3/evaluations/{first['id']}/runs", headers=bearer(env["keys"]["runner"])).json()
    assert [(r["config_name"], r["case_id"], r["repeat_index"]) for r in seen["items"]] == [("baseline", "c1", 0)]
    assert put(env, first["id"], p1).status_code == 200  # replaying an accepted run: no second row
    redo = put(env, first["id"], run(first["id"], "c1", trace_id=trace(env), output={"answer": "B"}))
    assert redo.status_code == 409 and redo.json()["error"]["code"] == "run_conflict"  # never overwritten
    # the same idempotency key under another runner key is that runner's own, separate evaluation
    other = create(env, who="runner_b", key="resume-key-01").json()
    assert other["id"] != first["id"] and other["summary"]["recorded"] == 0
    assert put(env, other["id"], run(other["id"], "c1", trace_id=t1), who="runner_b").json()["error"]["code"] == \
        "foreign_trace"  # runner B cannot claim runner A's trace
    with session_scope(env["factory"]) as s:
        rows = s.scalars(select(AgentEvalRun)).all()
    assert len(rows) == 1 and rows[0].evaluation_id == first["id"] and rows[0].reported["output"] == {"answer": "A"}


def test_a_trace_still_open_at_upload_is_reverified_at_finalization(env) -> None:
    ev_id = create(env, dataset_version=1).json()["id"]
    tid = trace(env, status="running")
    first = put(env, ev_id, run(ev_id, "c1", trace_id=tid)).json()
    assert first["verification"] == "evidence_incomplete" and "trace is RUNNING" in first["verification_reasons"]
    end = {"type": "run", "event_id": f"end-{tid}", "trace_id": tid, "agent_id": AGENT, "status": "completed",
           "started_at": T0.isoformat(), "ended_at": (T0 + timedelta(seconds=2)).isoformat()}
    env["c"].post("/api/v3/ingest", json={"schema_version": "3.0", "source": SRC, "agent_id": AGENT, "events": [end]},
                  headers=bearer(env["keys"]["runner"]))
    put(env, ev_id, run(ev_id, "c2", trace_id=trace(env)))
    done = finalize(env, ev_id).json()
    assert done["status"] == "completed" and done["summary"]["evidence"]["status"] == "all_verified", done
    runs = env["c"].get(f"/api/v3/evaluations/{ev_id}/runs", headers=bearer(env["keys"]["runner"])).json()["items"]
    assert runs[0]["verification"] == "verified_complete" and runs[0]["trace_status"] == "COMPLETED"


def test_a_cancelled_runner_finalizes_incomplete(env) -> None:
    ev_id = create(env).json()["id"]
    put(env, ev_id, run(ev_id, "c1", trace_id=trace(env)))
    done = finalize(env, ev_id, "cancelled").json()
    assert done["status"] == "incomplete" and done["runner_reported_status"] == "cancelled"
    assert put(env, ev_id, run(ev_id, "c2", trace_id=trace(env))).json()["error"]["code"] == "evaluation_closed"


def test_a_crashed_runner_is_abandoned_when_its_lease_expires(env) -> None:
    ev_id = create(env).json()["id"]
    put(env, ev_id, run(ev_id, "c1", trace_id=trace(env)))
    hb = env["c"].post(f"/api/v3/evaluations/{ev_id}/heartbeat", headers=bearer(env["keys"]["runner"]))
    assert hb.status_code == 200
    with session_scope(env["factory"]) as s:  # the runner died: no heartbeat, no upload, until the lease ran out
        s.execute(update(AgentEvaluation).values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    got = env["c"].get(f"/api/v3/evaluations/{ev_id}", headers=bearer(env["keys"]["reader"])).json()
    assert got["status"] == "abandoned" and got["summary"]["recorded"] == 1 and got["summary"]["missing"] == 1
    assert put(env, ev_id, run(ev_id, "c2", trace_id=trace(env))).json()["error"]["code"] == "evaluation_closed"
    retry = create(env)  # the restarted runner learns it must start a new evaluation
    assert retry.status_code == 200 and retry.json()["status"] == "abandoned"
    assert finalize(env, ev_id).json()["status"] == "abandoned"
    with session_scope(env["factory"]) as s:
        assert s.scalar(select(AdminAuditEvent.actor).where(AdminAuditEvent.action == "evaluation.abandoned")) == "system"


def test_audit_details_never_hold_secrets_or_payloads(env) -> None:
    ev_id = create(env).json()["id"]
    put(env, ev_id, run(ev_id, trace_id=uuid.uuid4().hex))  # refused: foreign trace
    with session_scope(env["factory"]) as s:
        rows = s.scalars(select(AdminAuditEvent).where(AdminAuditEvent.action.like("evaluation.%"))).all()
    blob = json.dumps([r.details for r in rows])
    assert all(k not in blob for k in env["keys"].values()) and "reported" not in blob and '"metrics"' not in blob
