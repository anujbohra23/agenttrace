"""API contract tests (FastAPI TestClient against the real test database)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.execution import jobs
from app.main import build_worker, create_app

pytestmark = pytest.mark.db
Q = "How long was wind turbine T4 offline after its gearbox failure?"


@pytest.fixture
def client(factory, migrated):
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        yield c


def test_health_and_ready(client) -> None:
    assert client.get("/api/health").json() == {"status": "ok"}
    r = client.get("/api/ready").json()
    assert r["checks"]["database"]["ok"] is True
    assert "llm_provider" in r["checks"]


def test_agents_catalog(client) -> None:
    items = client.get("/api/agents").json()["items"]
    ra = next(a for a in items if a["agent_id"] == "research_agent")
    assert {s["value"] for s in ra["retrieval_strategies"]} == {"bm25", "dense", "hybrid", "hybrid_rerank"}
    assert len(ra["faults"]) == 8 and "properties" in ra["config_schema"]
    assert client.get("/api/agents/nope").status_code == 404
    assert client.get("/api/agents/nope").json()["error"]["code"] == "not_found"


def test_execution_lifecycle_through_queue(client, factory, scripted) -> None:
    body = {"agent_id": "research_agent", "input": {"question": Q}, "config": {"retrieval_strategy": "bm25"}}
    r1 = client.post("/api/executions", json=body, headers={"Idempotency-Key": "api-1"})
    r2 = client.post("/api/executions", json=body, headers={"Idempotency-Key": "api-1"})
    assert r1.status_code == 202 and r1.json()["status"] == "PENDING"
    assert r2.json()["execution_id"] == r1.json()["execution_id"] and r2.json()["created"] is False
    conflict = client.post("/api/executions", json={**body, "input": {"question": "other question"}},
                           headers={"Idempotency-Key": "api-1"})
    assert conflict.status_code == 409
    ex_id = r1.json()["execution_id"]
    build_worker(factory).run_once(jobs.INTERACTIVE_KINDS)
    ex = client.get(f"/api/executions/{ex_id}").json()
    assert ex["status"] == "COMPLETED" and ex["output"]["answer"]
    trace = client.get(f"/api/traces/{ex['trace_id']}").json()
    assert trace["trace"]["status"] == "COMPLETED" and trace["spans"][0]["parent_span_id"] is None
    span = trace["spans"][1]
    assert client.get(f"/api/traces/{ex['trace_id']}/spans/{span['span_id']}").json()["name"] == span["name"]
    ev = client.post(f"/api/executions/{ex_id}/evaluate").json()
    assert ev["matched_case"]["case_key"] == "fact-04"
    listing = client.get("/api/traces", params={"agent_id": "research_agent", "q": "turbine T4"}).json()
    assert listing["total"] == 1 and listing["items"][0]["trace_id"] == ex["trace_id"]
    assert client.get("/api/traces", params={"status": "FAILED"}).json()["total"] == 0
    ov = client.get("/api/metrics/overview").json()
    assert ov["total_executions"] == 1 and ov["success_rate"] == 1.0


def test_validation_errors_are_structured(client) -> None:
    r = client.post("/api/executions", json={"agent_id": "research_agent", "input": {"question": "hi"},
                                             "config": {"retrieval_strategy": "magic"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"
    r = client.get("/api/traces", params={"limit": 5000})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert client.get("/api/traces/doesnotexist").status_code == 404
    ds = client.get("/api/datasets").json()["items"][0]["dataset_id"]
    bad = client.post("/api/eval-runs", json={"dataset_id": ds, "mode": "agent", "case_keys": ["nope"]})
    assert bad.status_code == 422


def test_ingest_is_idempotent(client) -> None:
    now = datetime.now(UTC)
    span = {"span_id": "ab" * 8, "name": "external.step", "kind": "custom", "status": "OK",
            "started_at": now.isoformat(), "ended_at": (now + timedelta(milliseconds=40)).isoformat(),
            "input": {"token": "secret-value-123"}, "input_tokens": 3}
    batch = {"trace_id": "cd" * 16, "agent_id": "external_agent", "started_at": now.isoformat(), "status": "COMPLETED",
             "ended_at": (now + timedelta(milliseconds=50)).isoformat(), "spans": [span]}
    first = client.post("/api/ingest/traces", json=batch).json()
    second = client.post("/api/ingest/traces", json=batch).json()
    assert first["accepted"] == 1 and second["ignored_duplicates"] == 1
    detail = client.get(f"/api/traces/{'cd' * 16}").json()
    assert detail["trace"]["span_count"] == 1 and "secret-value-123" not in detail["spans"][0]["input_preview"]
    assert detail["spans"][0]["duration_ms"] == pytest.approx(40, abs=1)
    bad = {**batch, "spans": [{**span, "ended_at": (now - timedelta(seconds=1)).isoformat(), "span_id": "ef" * 8}]}
    assert client.post("/api/ingest/traces", json=bad).status_code == 422


def test_diagnosis_api_guards(client) -> None:
    assert client.post("/api/diagnoses", json={"trace_id": "missing"}).status_code == 404
