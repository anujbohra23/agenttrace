"""E2 versioned evaluation datasets: hashing (identical to the runner), immutability, versioning under concurrency,
validation, ownership, and who may read or write what (people by scope; runner keys only within their bindings)."""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from agenttrace_runner.cli import cases_hash
from agenttrace_runner.contract import Case
from app import keys as key_admin
from app.core.config import get_settings
from app.db.models import AdminAuditEvent, AgentDataset, AgentDatasetVersion, ApiKey
from app.db.session import session_scope
from app.main import create_app
from app.v3 import datasets as ds
from app.v3.auth import create_key as legacy_key

pytestmark = pytest.mark.db

CASES = [{"id": "c1", "input": {"q": "refund for order 1?"}, "expected": {"action": "refund"}},
         {"id": "c2", "input": {"q": "where is order 2?"}, "tool_modes": {"lookup": "fixture"},
          "fixtures": {"lookup": {"status": "shipped"}}, "note": "fixture"}]


def jsonl(cases: list[dict[str, Any]], **dump: Any) -> str:
    return "\n".join(json.dumps(c, **dump) for c in cases) + "\n"


@pytest.fixture
def local(factory, migrated):
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c


@pytest.fixture
def token(factory, migrated, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        yield c


def make(c: TestClient, name: str = "support", agent: str = "support_agent", source: str = "src-a",
         headers: dict[str, str] | None = None) -> dict[str, Any]:
    r = c.post("/api/v3/datasets", json={"name": name, "agent_id": agent, "source": source}, headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


def upload(c: TestClient, did: str, body: str, headers: dict[str, str] | None = None):
    return c.post(f"/api/v3/datasets/{did}/versions", json={"jsonl": body}, headers=headers or {})


# ---- hashing and versioning --------------------------------------------------------------------------------------

def test_the_content_hash_is_the_runners_cases_hash() -> None:
    normalized = ds.parse_cases(jsonl=jsonl(CASES))
    assert ds.canonical_hash(normalized) == cases_hash([Case.model_validate(c) for c in CASES])
    # key order, whitespace and omitted defaults never change it
    reordered = [dict(reversed(list(c.items()))) for c in CASES]
    assert ds.canonical_hash(ds.parse_cases(jsonl=jsonl(reordered, indent=None, separators=(", ", " : ")))) == \
        ds.canonical_hash(normalized)
    explicit = [{**CASES[0], "tool_modes": {}, "fixtures": {}, "note": None}, CASES[1]]
    assert ds.canonical_hash(ds.parse_cases(cases=explicit)) == ds.canonical_hash(normalized)


def test_versions_are_immutable_and_identical_uploads_change_nothing(local, factory) -> None:
    d = make(local)
    v1 = upload(local, d["id"], jsonl(CASES))
    assert v1.status_code == 201 and v1.json()["version"] == 1 and v1.json()["created"] is True
    again = upload(local, d["id"], jsonl([dict(reversed(list(c.items()))) for c in CASES]))  # same content
    assert again.status_code == 200 and again.json()["id"] == v1.json()["id"] and again.json()["created"] is False
    changed = upload(local, d["id"], jsonl([CASES[1], CASES[0]]))  # order is part of the content
    assert changed.status_code == 201 and changed.json()["version"] == 2
    assert changed.json()["content_hash"] != v1.json()["content_hash"]
    edited = upload(local, d["id"], jsonl([{**CASES[0], "expected": {"action": "deny"}}, CASES[1]]))
    assert edited.json()["version"] == 3
    got = local.get(f"/api/v3/datasets/{d['id']}/versions/1", params={"include_cases": True}).json()
    assert got["content_hash"] == v1.json()["content_hash"] and [c["id"] for c in got["cases"]] == ["c1", "c2"]
    assert got["cases"][0]["expected"] == {"action": "refund"}  # v1 never changed
    for sql in ("UPDATE agent_dataset_versions SET case_count = 0", "DELETE FROM agent_dataset_versions",
                "UPDATE agent_datasets SET source = 'other'", "DELETE FROM agent_datasets"):
        with factory() as s, pytest.raises(DBAPIError, match="immutable"):
            s.execute(text(sql))
            s.commit()
    with session_scope(factory) as s:
        assert s.scalar(select(AgentDatasetVersion.case_count).where(AgentDatasetVersion.version == 1)) == 2


def test_concurrent_uploads_never_duplicate_or_skip_versions(local, factory) -> None:
    d = make(local)
    out: list[Any] = []

    def go(body: str) -> None:
        out.append(upload(local, d["id"], body))
    same = [threading.Thread(target=go, args=(jsonl(CASES),)) for _ in range(8)]
    for t in same:
        t.start()
    for t in same:
        t.join()
    assert {r.status_code for r in out} <= {200, 201} and len({r.json()["id"] for r in out}) == 1
    assert sum(r.status_code == 201 for r in out) == 1
    out.clear()
    distinct = [threading.Thread(target=go, args=(jsonl([{**CASES[0], "input": {"q": f"v{i}"}}]),)) for i in range(8)]
    for t in distinct:
        t.start()
    for t in distinct:
        t.join()
    assert sorted(r.json()["version"] for r in out) == list(range(2, 10))  # 2..9, no gaps, no duplicates


@pytest.mark.parametrize("body,match", [
    (jsonl([{**CASES[0], "tool_modes": {"send_email": "live"}}]), "'live' is never allowed"),
    (jsonl([CASES[0], CASES[0]]), "duplicate case id"),
    ('{"id": "c1", "input": {}}\n{not json}\n', "not valid JSON"),
    (jsonl([{**CASES[0], "inputs": {}}]), "input"),
    (jsonl([{"id": "Bad ID", "input": {}}]), "id"),
    (jsonl([{**CASES[0], "tool_modes": {"x": "production"}}]), "tool_modes"),
    ("\n\n", "at least one case"),
])
def test_invalid_cases_are_refused_with_their_line(local, body, match) -> None:
    d = make(local)
    r = upload(local, d["id"], body)
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert match in json.dumps(err), err
    if err["code"] == "invalid_cases":
        assert all("line" in e for e in err["details"])
    assert local.get(f"/api/v3/datasets/{d['id']}/versions").json()["items"] == []


def test_limits(local, monkeypatch) -> None:
    d = make(local)
    monkeypatch.setattr(ds, "MAX_CASES", 2)
    assert upload(local, d["id"], jsonl([{"id": f"c{i}", "input": {}} for i in range(3)])).json()["error"]["code"] == "too_many_cases"
    monkeypatch.setattr(ds, "MAX_CASE_BYTES", 100)
    assert "larger than" in upload(local, d["id"], jsonl([{"id": "c1", "input": {"x": "y" * 200}}])).text


# ---- ownership ------------------------------------------------------------------------------------------------------

def test_dataset_ownership_rules(local, factory) -> None:
    make(local, name="taken")
    assert local.post("/api/v3/datasets", json={"name": "taken", "agent_id": "a", "source": "s"}).status_code == 409
    assert local.post("/api/v3/datasets", json={"name": "x", "agent_id": "a", "source": "in_process"}).json()["error"]["code"] == "reserved_source"
    assert local.post("/api/v3/datasets", json={"name": "Bad Name", "agent_id": "a", "source": "s"}).status_code == 422
    with session_scope(factory) as s:
        from app.v3 import registry
        from app.v3.contracts import AgentRegistrationIn

        registry.register_sdk_agent(s, AgentRegistrationIn(agent_id="owned_agent", display_name="Owned"),
                                    owner_source="src-owner")
    r = local.post("/api/v3/datasets", json={"name": "y", "agent_id": "owned_agent", "source": "src-other"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "agent_owned_elsewhere"
    assert local.post("/api/v3/datasets", json={"name": "z", "agent_id": "owned_agent", "source": "src-owner"}).status_code == 201
    assert local.post("/api/v3/datasets", json={"name": "b", "agent_id": "research_agent", "source": "s"}).json()["error"]["code"] == "builtin_agent"


# ---- access -----------------------------------------------------------------------------------------------------

def bearer(k: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {k}"}


def test_runner_keys_read_only_datasets_within_their_bindings(token, factory) -> None:
    with session_scope(factory) as s:
        op = legacy_key(s, "ops", ["read", "operate"])
        runner_a = key_admin.create_key(s, name="ra", key_type="runner", sources=["src-a"]).secret
        runner_agent = key_admin.create_key(s, name="rg", key_type="runner", sources=["src-a"], agents=["agent-x"]).secret
        sdk = key_admin.create_key(s, name="sdk", key_type="sdk", sources=["src-a"]).secret
        reader = key_admin.create_key(s, name="svc", key_type="service", sources=[], scopes=["read"]).secret
    da = make(token, name="a1", agent="agent-x", source="src-a", headers=bearer(op))
    db_ = make(token, name="b1", agent="agent-y", source="src-b", headers=bearer(op))
    dc = make(token, name="a2", agent="agent-y", source="src-a", headers=bearer(op))
    for d in (da, db_, dc):
        assert upload(token, d["id"], jsonl(CASES), headers=bearer(op)).status_code == 201
    names = lambda k: sorted(x["name"] for x in token.get("/api/v3/datasets", headers=bearer(k)).json()["items"])  # noqa: E731
    assert names(runner_a) == ["a1", "a2"] and names(runner_agent) == ["a1"] and names(reader) == ["a1", "a2", "b1"]
    missing = token.get(f"/api/v3/datasets/{'0' * 32}", headers=bearer(runner_a))
    for path in (f"/api/v3/datasets/{db_['id']}", f"/api/v3/datasets/{db_['id']}/versions",
                 f"/api/v3/datasets/{db_['id']}/versions/1"):
        r = token.get(path, headers=bearer(runner_a))
        assert r.status_code == 404 and r.json()["error"]["code"] == missing.json()["error"]["code"], path
    assert token.get(f"/api/v3/datasets/{dc['id']}", headers=bearer(runner_agent)).status_code == 404  # agent bound
    ok = token.get(f"/api/v3/datasets/{da['id']}/versions/1", params={"include_cases": True}, headers=bearer(runner_a))
    assert ok.status_code == 200 and len(ok.json()["cases"]) == 2
    # writes need `operate`; runner, SDK and read-only keys can never create or change datasets
    for k in (runner_a, sdk, reader):
        assert token.post("/api/v3/datasets", json={"name": "n", "agent_id": "a", "source": "src-a"}, headers=bearer(k)).status_code == 403
        assert upload(token, da["id"], jsonl(CASES), headers=bearer(k)).status_code == 403
    assert token.get("/api/v3/datasets", headers=bearer(sdk)).status_code == 403  # no `evaluate`, no `read`
    with session_scope(factory) as s:
        s.execute(update(ApiKey).where(ApiKey.name == "ra").values(revoked_at=text("now()")))
    assert token.get("/api/v3/datasets", headers=bearer(runner_a)).status_code == 401


def test_dataset_changes_are_audited_without_content(local, factory) -> None:
    d = make(local)
    upload(local, d["id"], jsonl(CASES))
    upload(local, d["id"], jsonl(CASES))  # identical: no new version, no new audit event
    with session_scope(factory) as s:
        rows = list(s.scalars(select(AdminAuditEvent).where(AdminAuditEvent.target_id == d["id"])
                              .order_by(AdminAuditEvent.at)))
    assert [r.action for r in rows] == ["dataset.created", "dataset.version_created"]
    assert rows[1].details["case_count"] == 2 and "cases" not in rows[1].details
    with session_scope(factory) as s:
        assert s.scalar(select(AgentDataset.created_by).where(AgentDataset.id == d["id"])) == "local-user"
