"""External, unmodified LangGraph ReAct agent (langchain-ai/react-agent @ d3b77136) observed through the SDK.

The deterministic tests run the real upstream graph, the real ToolNode, the real ``search`` tool, the real
``langchain_tavily`` client and real HTTP to the local fixture server; only the chat model is a scripted
stand-in (swapped in this test process, no upstream file is edited). ``test_real_ollama_*`` uses the local
model instead.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from app.main import create_app
from external_react_agent import harness, policies

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "external_react_agent"
pytestmark = pytest.mark.db


class ScriptedToolModel(GenericFakeChatModel):
    """Deterministic stand-in for the chat model: returns pre-scripted AIMessages (with tool calls)."""

    def bind_tools(self, tools: Any, **kw: Any) -> ScriptedToolModel:  # the upstream graph binds its TOOLS
        return self


def search_call(i: int, query: str = "Orrin Valley Observatory founded") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "search", "args": {"query": query}, "id": f"call_{i}"}])


@pytest.fixture
def api(factory, migrated):  # `factory` truncates the test database first
    app = create_app(start_worker=False, warm=False, database_url=migrated)
    with TestClient(app) as c:
        policies.register(c, "http://testserver")
        yield c


def run_scripted(api: TestClient, monkeypatch, script: list[AIMessage], mode: str = "ok") -> harness.RunReport:
    import importlib

    upstream_graph = importlib.import_module("react_agent.graph")  # the module (the package re-exports `graph`)

    model = ScriptedToolModel(messages=iter(script))
    monkeypatch.setattr(upstream_graph, "load_chat_model", lambda _name: model)
    client = harness.make_client("http://testserver", http_client=api)
    return harness.run(mode=mode, model="scripted/test", client=client)  # type: ignore[arg-type]


def trace_view(api: TestClient, tid: str) -> tuple[dict, dict, dict]:
    tr = api.get(f"/api/traces/{tid}").json()
    ev = api.get(f"/api/v3/traces/{tid}/events").json()
    findings = {f["policy_id"]: f for f in api.get(f"/api/v3/traces/{tid}/findings").json()["items"]}
    return tr, ev, findings


# ---- provenance -------------------------------------------------------------------------------------------


def test_upstream_source_is_byte_identical_to_pinned_commit() -> None:
    root = EXAMPLE / "upstream" / "react-agent"
    manifest = json.loads((EXAMPLE / "upstream" / "UPSTREAM_MANIFEST.json").read_text())
    assert manifest["commit"] == "d3b771365dbe01e92bdd28286ee41610cd69302f" and manifest["license"] == "MIT"
    caches = {"__pycache__", ".ruff_cache", ".mypy_cache", ".pytest_cache"}  # tool output, gitignored
    on_disk = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not caches & set(p.parts)}
    assert on_disk == set(manifest["files"])  # nothing added or removed
    for rel, sha in manifest["files"].items():
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == sha, rel
    assert "MIT License" in (root / "LICENSE").read_text()
    for p in (root / "src").rglob("*.py"):
        assert "agenttrace" not in p.read_text().lower()  # no instrumentation inside the upstream agent


def test_integration_uses_only_public_interfaces() -> None:
    for p in EXAMPLE.glob("*.py"):
        src = p.read_text()
        assert not re.search(r"^\s*(from|import) app(\.|\s|$)", src, re.M), p.name  # never imports the backend


# ---- successful run -------------------------------------------------------------------------------------


def test_successful_run_traces_real_graph_execution(api, monkeypatch) -> None:
    rep = run_scripted(api, monkeypatch, [search_call(1), AIMessage(content="Founded in 1911 by Mara Ellison.")])
    assert rep.error is None and rep.answer == "Founded in 1911 by Mara Ellison." and rep.delivery["batches_failed"] == 0
    assert rep.fixture["requests"] == 1 and rep.fixture["statuses"] == {"200": 1}  # one real HTTP request served
    tr, ev, findings = trace_view(api, rep.trace_id)
    assert tr["trace"]["status"] == "COMPLETED" and tr["trace"].get("synthetic_fault") is None
    spans = tr["spans"]
    by_id = {s["span_id"]: s for s in spans}
    names = [s["name"] for s in sorted(spans, key=lambda s: s["sequence"])]
    assert names.count("node.call_model") == 2 and names.count("node.tools") == 1
    assert "graph.ReAct Agent" in names and names.count("llm.chat") == 2
    parent = lambda s: by_id.get(s["parent_span_id"], {}).get("name")  # noqa: E731
    assert all(parent(s) == "node.call_model" for s in spans if s["name"] == "llm.chat")
    tool_search = next(s for s in spans if s["name"] == "tool.search")
    assert parent(tool_search) == "node.tools"
    assert parent(next(s for s in spans if s["name"] == "tool.tavily_search")) == "tool.search"
    assert all(parent(s) == "graph.ReAct Agent" for s in spans if s["kind"] == "node")
    steps = sorted((s["attributes"]["langgraph_step"], s["name"]) for s in spans if s["kind"] == "node")
    assert [n for _, n in steps] == ["node.call_model", "node.tools", "node.call_model"]  # LangGraph's own step order
    transitions = [lk for lk in ev["links"] if lk["link_type"] == "follows_from"]
    assert len(transitions) == 2 and rep.handler_stats["transitions"] == 2
    routes = [s["attributes"].get("route_decision") for s in spans if s["name"] == "edge.route_model_output"]
    assert routes == ["tools", "__end__"]  # the real conditional-edge decisions
    calls = {t["tool_name"]: t for t in ev["tool_calls"]}
    assert calls["search"]["status"] == "ok" and calls["search"]["effect"] == "read"
    assert calls["tavily_search"]["status"] == "ok" and calls["search"]["span_id"] == tool_search["span_id"]
    assert findings["external.react_agent.search_errors"]["result"] == "PASS"
    assert findings["external.react_agent.search_budget"]["result"] == "PASS"
    assert [i for i in api.get("/api/v3/incidents").json()["items"] if i["trace_id"] == rep.trace_id] == []


# ---- injected failure ------------------------------------------------------------------------------------


def test_injected_http_500_is_detected_with_evidence(api, monkeypatch) -> None:
    script = [search_call(1), search_call(2), search_call(3, "Orrin Valley Observatory history"),
              AIMessage(content="I could not retrieve the information.")]
    rep = run_scripted(api, monkeypatch, script, mode="http_500")
    assert rep.synthetic_fault == "tavily_http_500"
    assert rep.fixture["statuses"] == {"500": 3}  # the server really answered 500 three times
    tr, ev, findings = trace_view(api, rep.trace_id)
    assert tr["trace"]["synthetic_fault"] == "tavily_http_500"  # injected, and labelled as such
    assert tr["trace"]["status"] == "COMPLETED"  # the agent itself did not crash: the error was swallowed
    searches = sorted((t for t in ev["tool_calls"] if t["tool_name"] == "search"), key=lambda t: t["attempt"])
    tavily = [t for t in ev["tool_calls"] if t["tool_name"] == "tavily_search"]
    assert [t["attempt"] for t in searches] == [1, 2, 3] and all(t["status"] == "error" for t in searches)
    assert all(t["status"] == "error" and t["error_category"] == "Exception" for t in tavily) and len(tavily) == 3
    spans = {s["span_id"]: s for s in tr["spans"]}
    assert all(spans[t["span_id"]]["attributes"]["error_observed_via"] == "exception_in_result" for t in tavily)
    assert all(spans[t["span_id"]]["attributes"]["error_observed_via"] == "nested_tool_error" for t in searches)
    assert any("Error 500" in str(spans[t["span_id"]].get("error_message")) for t in tavily)  # the actual error text
    retries = [lk for lk in ev["links"] if lk["link_type"] == "retry_of"]
    assert len(retries) == 4 and rep.handler_stats["tool_retries"] == 4  # attempts 2 and 3 of search and tavily_search
    f = findings["external.react_agent.search_errors"]
    assert f["result"] == "FAIL" and f["severity"] == "high"
    assert {w["span_id"] for w in f["witness"]} == {t["span_id"] for t in searches}
    assert findings["external.react_agent.search_budget"]["result"] == "PASS"  # 3 <= 4: budget alone would miss it
    inc = [i for i in api.get("/api/v3/incidents").json()["items"] if i["trace_id"] == rep.trace_id]
    assert len(inc) == 1 and inc[0]["kind"] == "policy_violation" and inc[0]["basis"] == "policy_rule"
    assert inc[0]["title"].startswith("[injected fault: tavily_http_500]")
    full = api.get(f"/api/v3/incidents/{inc[0]['id']}").json()
    assert full["evidence"]["failure_origin"] == "injected"
    assert set(full["evidence"]["span_ids"]) == {t["span_id"] for t in searches}
    assert full["root_cause"]["span_id"] in full["evidence"]["span_ids"]


def test_external_agent_stays_observe_only(api, monkeypatch) -> None:
    rep = run_scripted(api, monkeypatch, [AIMessage(content="No tools needed.")])
    reg = api.get(f"/api/v3/agents/{harness.AGENT_ID}").json()
    assert reg["effective_level"] == "OBSERVE" and reg["replay_adapter"] is None and reg["optimizer_adapter"] is None
    assert api.get(f"/api/v3/agents/{harness.AGENT_ID}/replay-spec").json()["available"] is False
    r = api.post(f"/api/v3/traces/{rep.trace_id}/replay", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "REPLAY_UNAVAILABLE"
    r = api.post(f"/api/v3/agents/{harness.AGENT_ID}/optimize", json={"source_trace_id": rep.trace_id})
    assert r.status_code == 409


def test_fixture_server_is_loopback_only() -> None:
    from external_react_agent.fixture_server import FixtureSearchServer

    with FixtureSearchServer("ok") as fx:
        assert fx.url.startswith("http://127.0.0.1:")
    with pytest.raises(ValueError):
        with harness.tavily_pointed_at("http://example.com"):
            pass


# ---- real local model -------------------------------------------------------------------------------------


@pytest.mark.ollama
@pytest.mark.parametrize("mode", ["ok", "http_500"])
def test_real_ollama_run(api, mode) -> None:
    client = harness.make_client("http://testserver", http_client=api)
    rep = harness.run(mode=mode, client=client)  # type: ignore[arg-type]
    tr, ev, findings = trace_view(api, rep.trace_id)
    llm = [s for s in tr["spans"] if s["kind"] == "llm"]
    assert llm and all(s["attributes"].get("gen_ai.request.model") == "qwen2.5:7b-instruct" for s in llm)
    searches = [t for t in ev["tool_calls"] if t["tool_name"] == "search"]
    assert searches, "the model did not call the search tool; nothing to observe (reported, not faked)"
    assert rep.fixture["requests"] == len([t for t in ev["tool_calls"] if t["tool_name"] == "tavily_search"])
    f = findings["external.react_agent.search_errors"]
    if mode == "ok":
        assert f["result"] == "PASS" and all(t["status"] == "ok" for t in searches)
    else:
        assert f["result"] == "FAIL" and all(t["status"] == "error" for t in searches)
        inc = [i for i in api.get("/api/v3/incidents").json()["items"] if i["trace_id"] == rep.trace_id]
        assert len(inc) == 1 and inc[0]["title"].startswith("[injected fault: tavily_http_500]")
    print(mode, rep.trace_id, rep.handler_stats, rep.fixture["statuses"], f["result"], repr(rep.answer)[:120])
