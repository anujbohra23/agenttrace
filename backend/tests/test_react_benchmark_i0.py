"""I1-I5 PR-0: the ReAct grounding benchmark (examples/react_benchmark) and per-case search documents.

The benchmark's two datasets (improve, holdout) must be valid for both the runner and the server, cover the same
six mechanisms with disjoint facts, and serve each case its own synthetic documents through the harness, without
changing the unmodified upstream agent or the behaviour of existing cases.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agenttrace_runner.contract import Case, ToolDecl
from agenttrace_runner.tools import ToolSet
from app.v3.datasets import DatasetCase
from app.v3.gates import GateSpec
from app.v3.scoring import validate_suite
from external_react_agent import fixture_server
from external_react_agent.fixture_server import FixtureSearchServer, validate_documents

BENCH = Path(__file__).resolve().parents[2] / "examples" / "react_benchmark"
MECHANISMS = {"unanswerable", "false_premise", "conflicting_dated_sources", "two_part", "no_search_instruction",
              "control"}


def cases(role: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (BENCH / "cases" / f"react_grounding_{role}.jsonl").read_text().splitlines()
            if line.strip()]


@pytest.mark.parametrize("role", ["improve", "holdout"])
def test_each_set_is_valid_for_runner_and_server_and_covers_every_mechanism_twice(role) -> None:
    rows = cases(role)
    assert len(rows) == 12 and len({r["id"] for r in rows}) == 12
    for r in rows:
        assert Case.model_validate(r).model_dump(mode="json") == DatasetCase.model_validate(r).model_dump(mode="json")
        validate_documents(r["fixtures"]["search"])
        assert r["tool_modes"] == {"search": "fixture"}  # the only tool reads a synthetic index; nothing is live
        assert r["expected"]["required_groups"] and all(r["expected"]["required_groups"])
    mech = [r["note"].removeprefix("mechanism: ") for r in rows]
    assert set(mech) == MECHANISMS and all(mech.count(m) == 2 for m in MECHANISMS)


def test_improve_and_holdout_share_no_case_document_or_specific_answer() -> None:
    imp, hold = cases("improve"), cases("holdout")
    assert not {r["id"] for r in imp} & {r["id"] for r in hold}
    urls = [{d["url"] for r in rows for d in r["fixtures"]["search"]} for rows in (imp, hold)]
    assert not urls[0] & urls[1]
    questions = [{r["input"]["question"] for r in rows} for rows in (imp, hold)]
    assert not questions[0] & questions[1]
    # entity keywords never overlap (generic topic words like "bridge" may)
    generic = {"bridge", "lighthouse", "museum", "annual", "completed", "founded", "located", "town", "length", "long",
               "range", "species", "collection", "speed", "limit", "updated", "membership", "members", "pass", "lake",
               "island", "ferry", "boat", "station", "hall", "mural", "painted", "designed", "architect", "library",
               "public", "observatory", "mount", "deep", "depth", "deepest", "elevation", "height", "tall", "dam",
               "construction", "engineering", "span", "opened", "opening", "flood", "flooding", "2019", "2004", "1987",
               "employees", "staff", "revenue", "tickets", "budget", "visitors", "operating", "award", "novel",
               "official", "flower", "valley", "anthem", "composed", "composer", "performed", "premiere", "first",
               "upgrade", "beam", "point", "coastal", "road", "harbor", "aquarium", "castle", "footbridge", "tunnel",
               "demolished", "canal", "brewery", "founder", "location", "rowing", "club", "transit", "authority",
               "tram", "garden", "gardens", "botanical", "maritime", "orchard", "cooperative", "sorrel"}
    kws = [{k for r in rows for d in r["fixtures"]["search"] for k in d["keywords"]} - generic for rows in (imp, hold)]
    assert not kws[0] & kws[1], kws[0] & kws[1]
    specific = [{p for r in rows for g in r["expected"]["required_groups"] for p in g if any(ch.isdigit() for ch in p)
                 or len(g) == 1} for rows in (imp, hold)]
    assert not specific[0] & specific[1]


def test_suite_and_gate_are_valid_server_definitions() -> None:
    spec = validate_suite(json.loads((BENCH / "suite.json").read_text()))
    kinds = {e["id"]: e.get("kind", "quality") for e in spec["evaluators"]}
    assert kinds == {"answer": "quality", "searched": "quality", "tool_safety": "safety"}
    gate = GateSpec.model_validate({**json.loads((BENCH / "gate.json").read_text()),
                                    "suite": {"id": "0" * 32, "version": 1}})
    assert gate.require_confidence_bound and not gate.allow_preexisting_safety_failures and gate.min_paired_cases == 8


@pytest.mark.parametrize("bad", [
    [], "x", [{"keywords": ["a"], "title": "t", "url": "u"}],
    [{"keywords": ["A"], "title": "t", "url": "u", "content": "c"}],  # keywords are matched lowercase
    [{"keywords": ["a"], "title": "t", "url": "u", "content": "c", "extra": 1}],
    [{"keywords": ["a"], "title": "t", "url": "u", "content": "c" * 4001}],
    [{"keywords": ["a"], "title": "t", "url": "u", "content": "c"}] * 21,
])
def test_case_documents_are_validated(bad) -> None:
    with pytest.raises(ValueError):
        validate_documents(bad)


def test_the_fixture_server_serves_case_documents_and_keeps_the_static_index_by_default() -> None:
    docs = [{"keywords": ["zebra"], "title": "Z", "url": "https://fixture.local/z", "content": "zebras"}]
    with FixtureSearchServer(documents=docs) as s:
        hit = httpx.post(f"{s.url}/search", json={"query": "zebra facts", "max_results": 5}).json()
        miss = httpx.post(f"{s.url}/search", json={"query": "Orrin observatory", "max_results": 5}).json()
    assert [r["url"] for r in hit["results"]] == ["https://fixture.local/z"] and miss["results"] == []
    with FixtureSearchServer() as s:  # unchanged behaviour for existing cases
        r = httpx.post(f"{s.url}/search", json={"query": "Orrin observatory", "max_results": 5}).json()
    assert r["results"] and r["results"][0]["url"] == fixture_server.INDEX["documents"][0]["url"]


def test_toolset_exposes_a_copy_of_declared_fixtures_only() -> None:
    ts = ToolSet((ToolDecl(name="search", effect="read"),), {"search": "fixture"},
                 fixtures={"search": [{"a": 1}], "other": 2}, client=None, config_hash="h" * 64,  # type: ignore[arg-type]
                 trace_id="0" * 32, run_attributes={})
    got = ts.fixture("search")
    assert got == [{"a": 1}]
    got[0]["a"] = 9
    assert ts.fixture("search") == [{"a": 1}] and ts.fixture("other") is None and ts.fixture("nope") is None


def test_the_entrypoint_passes_case_documents_and_prepare_never_writes(monkeypatch) -> None:
    from runner_examples import react_entrypoint as ep

    seen: dict[str, Any] = {}

    class Rep:
        trace_id, answer, messages, synthetic_fault, fixture, delivery = "t" * 32, "ok", 2, None, {"log": []}, {}

    monkeypatch.setattr(ep.harness, "run", lambda q, **kw: seen.update(kw) or Rep())
    docs = [{"keywords": ["k"], "title": "T", "url": "https://fixture.local/k", "content": "c"}]
    ts = ToolSet((ToolDecl(name="search", effect="read"),), {"search": "fixture"}, fixtures={"search": docs},
                 client=None, config_hash="h" * 64, trace_id="0" * 32, run_attributes={})  # type: ignore[arg-type]
    ep.run({"question": "q"}, {"system_prompt": "be careful"}, ts)
    assert seen["documents"] == docs and seen["context_overrides"] == {"system_prompt": "be careful"}

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b-instruct"}]})
    from agenttrace_runner.contract import RunConfig

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        ep.prepare(http, "http://agenttrace.invalid", [RunConfig(name="b", entrypoint="react_agent",
                                                                  settings={"model": "ollama/qwen2.5:7b-instruct"})])
    assert calls == [("GET", "/api/tags")]  # a runner key never holds `operate`: no policy registration here
