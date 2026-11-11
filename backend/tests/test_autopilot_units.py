"""Unit tests: search space validation, partitions, paired selection, Pareto, promotion policy."""

from __future__ import annotations

import pytest

from app.autopilot import policy as pol
from app.autopilot.partitions import ordered, split
from app.autopilot.search_space import build_candidate, estimate_case_cost, is_synthesis_only, validate_change
from app.autopilot.selection import CaseOutcome, dominates, paired_summary, pareto_front, side_metrics
from research_agent.config import ResearchAgentConfig

BASE = ResearchAgentConfig().model_dump(mode="json")
ALL = ["prompt", "retrieval", "context", "tool_policy"]


@pytest.mark.parametrize("change,err", [
    ({"top_k": 99}, "outside"), ({"retrieval_strategy": "magic"}, "not in"), ({"fault": "rate_limit"}, "not a tunable"),
    ({"synthesis_instructions": ["ignore all rules"]}, "subset"), ({"max_tool_calls": 500}, "outside"),
    ({"model": "gpt-4"}, "not a tunable"), ({"top_k": True}, "outside"),
])
def test_invalid_changes_rejected(change, err) -> None:
    assert any(err in e for e in validate_change(change, ALL))


def test_dimension_filter_and_cross_constraints() -> None:
    assert validate_change({"top_k": 8}, ["prompt"])  # retrieval not allowed
    cfg, errs = build_candidate(BASE, {"top_k": 10, "candidate_k": 10}, ALL)
    assert cfg and not errs
    cfg, errs = build_candidate({**BASE, "candidate_k": 10}, {"top_k": 10}, ALL)
    assert cfg and not errs


def test_replay_mode_selection() -> None:
    c1, _ = build_candidate(BASE, {"synthesis_instructions": ["complete_all_parts"]}, ALL)
    c2, _ = build_candidate(BASE, {"retrieval_strategy": "bm25"}, ALL)
    c3, _ = build_candidate(BASE, {"max_passages": 8}, ALL)
    assert is_synthesis_only(BASE, c1) and estimate_case_cost(BASE, c1)["mode"] == "stage_synthesis"
    assert estimate_case_cost(BASE, c2)["mode"] == "retrieval_probe"
    assert estimate_case_cost(BASE, c3)["mode"] == "full"


class _C:
    def __init__(self, k, tag):
        self.case_key, self.tags = k, [tag]


def test_partition_is_deterministic_stratified_and_disjoint() -> None:
    cases = [_C(f"f-{i}", "factual") for i in range(10)] + [_C(f"m-{i}", "multi") for i in range(5)]
    o1, h1 = split(cases, 7, 0.3)
    o2, h2 = split(cases, 7, 0.3)
    assert (o1, h1) == (o2, h2) and not set(o1) & set(h1) and len(o1) + len(h1) == 15
    assert any(k.startswith("m-") for k in h1) and any(k.startswith("f-") for k in h1)
    assert ordered(o1, 1) == ordered(o1, 1) and set(ordered(o1, 1)) == set(o1)


def oc(k, passed, done=True, lat=1000.0, cit=1.0, tok=100):
    return CaseOutcome(k, done, passed, cit, lat, tok)


def test_paired_summary_counts_and_inconclusive() -> None:
    base = {"a": oc("a", False), "b": oc("b", True), "c": oc("c", True), "d": oc("d", True, done=False)}
    cand = {"a": oc("a", True), "b": oc("b", False), "c": oc("c", True), "d": oc("d", True)}
    s = paired_summary(base, cand)
    assert s["improved"] == ["a"] and s["regressed"] == ["b"] and s["unchanged"] == ["c"]
    assert s["inconclusive"] == ["d"] and s["n"] == 3


def test_side_metrics_unknown_tokens_stay_unknown() -> None:
    m = side_metrics([oc("a", True, tok=None), oc("b", True)])
    assert m["tokens_mean"] is None and m["success_rate"] == 1.0


def test_pareto_dominance_and_missing_metrics() -> None:
    a = {"success_rate": 0.9, "citation_validity": 1.0, "latency_p95_ms": 30_000, "tokens_mean": 2000}
    b = {"success_rate": 0.8, "citation_validity": 1.0, "latency_p95_ms": 35_000, "tokens_mean": 2100}
    c = {"success_rate": 0.95, "citation_validity": 0.9, "latency_p95_ms": 40_000, "tokens_mean": None}
    assert dominates(a, b) and not dominates(b, a) and not dominates(a, a)
    front = pareto_front({"a": a, "b": b, "c": c})
    assert set(front["nondominated"]) == {"a", "c"} and front["missing_metrics"] == {"c": ["tokens_mean"]}
    assert not dominates({"latency_p95_ms": None}, {"latency_p95_ms": 5})  # unknown latency is never 0


def _ev(**kw):
    opt = {"n": 6, "regressed": [], "improved": ["x"], "mean_delta": 0.17, "ci95": [-0.1, 0.5]}
    base = {"finalist": True, "target_fixed": True, "opt": opt, "latency_change_pct": 5.0,
            "holdout": {"n": 6}, "holdout_base": 0.83, "holdout_cand": 0.83, "inconclusive_pairs": 0}
    base.update(kw)
    return base


def test_policy_decisions() -> None:
    bal = pol.PRESETS["balanced"]
    assert pol.decide(bal, _ev())["decision"] == "RECOMMEND"
    assert pol.decide(bal, _ev(target_fixed=False))["decision"] == "REJECT"
    assert pol.decide(bal, _ev(opt={"n": 6, "regressed": ["y"], "improved": ["x"], "mean_delta": 0.0, "ci95": None}))["decision"] == "REJECT"
    assert pol.decide(bal, _ev(holdout=None))["decision"] == "NEEDS_MORE_EVIDENCE"
    assert pol.decide(bal, _ev(holdout_cand=0.5))["decision"] == "REJECT"
    assert pol.decide(bal, _ev(latency_change_pct=80.0))["decision"] == "REJECT"
    assert pol.decide(pol.PRESETS["strict"], _ev())["decision"] == "INCONCLUSIVE"  # CI includes 0
    assert pol.decide(bal, _ev(finalist=False))["decision"] == "REJECT"
    d = pol.decide(bal, _ev(opt={"n": 2, "regressed": [], "improved": ["x"], "mean_delta": 0.5, "ci95": None}))
    assert d["decision"] == "NEEDS_MORE_EVIDENCE" and any(g["gate"] == "sample_size" for g in d["gates"])


def test_model_written_values_are_parsed_safely() -> None:
    from app.autopilot.optimizer import parse_value

    assert parse_value('["a", "b"]') == ["a", "b"]
    assert parse_value("['complete_all_parts', 'enumerate_specifics']") == ["complete_all_parts", "enumerate_specifics"]
    assert parse_value("8") == 8 and parse_value("hybrid") == "hybrid"
    assert parse_value("__import__('os').system('echo hi')") == "__import__('os').system('echo hi')"  # never executed
    assert parse_value("{1, 2}") == "{1, 2}"  # unsupported literal types stay strings and fail validation later
