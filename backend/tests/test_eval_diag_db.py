"""DB integration tests: evaluation runs, dataset freezing, experiment comparison, diagnosis."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.db.models import Diagnosis, EvalDataset, EvalResult, EvalRun, Experiment, Span, Trace
from app.db.session import session_scope
from app.diagnosis.service import create_diagnosis, run_diagnosis
from app.evaluation.datasets import DatasetFile, DatasetIntegrityError, sync_dataset
from app.evaluation.runner import create_eval_run, run_eval_run
from app.execution.service import ExecutionRequestError
from app.experiments.compare import compare_runs
from app.experiments.service import create_experiment, run_experiment
from tests.test_execution_db import BM25, _run

pytestmark = pytest.mark.db
CASES = ["fact-01", "fact-04", "conflict-01", "unans-01"]


def _dataset_id(s) -> str:
    return s.scalar(select(EvalDataset.id).where(EvalDataset.name == "kestrel-qa"))


def test_dataset_is_frozen(factory) -> None:
    with session_scope(factory) as s:
        ds = s.scalar(select(EvalDataset).where(EvalDataset.name == "kestrel-qa"))
        assert ds.case_count == 46
        f = DatasetFile(name=ds.name, version=ds.version, description="x", corpus="c", cases=[])
        with pytest.raises(DatasetIntegrityError):
            sync_dataset(s, f, "different-hash", "c")


def test_retrieval_eval_run_scores_cases(factory) -> None:
    with session_scope(factory) as s:
        run, _ = create_eval_run(s, dataset_id=_dataset_id(s), mode="retrieval", config={"retrieval_strategy": "bm25"},
                                 case_keys=CASES, enqueue=False)
        run_id = run.id
    assert run_eval_run(factory, run_id) == "COMPLETED"
    assert run_eval_run(factory, run_id) == "COMPLETED"  # idempotent
    with session_scope(factory) as s:
        run = s.get(EvalRun, run_id)
        results = {r.case_key: r for r in s.scalars(select(EvalResult).where(EvalResult.run_id == run_id))}
        assert run.progress_done == 4 and len(results) == 4
        assert results["unans-01"].passed is None  # no judgements -> not evaluable, not a pass
        fact = results["fact-04"].metrics["retrieval"]
        assert 0 <= fact["ndcg@5"] <= 1 and fact["hit@5"] is True
        agg = run.aggregate
        assert agg["cases"] == 4 and agg["retrieval"]["cases_with_judgements"] == 3
        assert agg["cost_usd"] is None
        # every case links to a real trace
        for r in results.values():
            assert s.get(Trace, r.trace_id).eval_run_id == run_id


def test_agent_eval_run_correctness(factory, scripted) -> None:
    with session_scope(factory) as s:
        run, _ = create_eval_run(s, dataset_id=_dataset_id(s), mode="agent", config=BM25,
                                 case_keys=["fact-04", "unans-01"], enqueue=False)
        run_id = run.id
    run_eval_run(factory, run_id)
    with session_scope(factory) as s:
        res = {r.case_key: r for r in s.scalars(select(EvalResult).where(EvalResult.run_id == run_id))}
        # the scripted LLM echoes the top passage; whether it passes depends on real retrieval
        assert res["fact-04"].correctness in {"correct", "incorrect", "partial"}
        assert res["unans-01"].correctness in {"correct_abstention", "missed_abstention"}
        assert res["fact-04"].metrics["grounding"]["verdict"] == "verified"
        assert s.get(EvalRun, run_id).aggregate["tokens"]["known_for_all_cases"] is True


def test_experiment_compares_paired_cases(factory) -> None:
    with session_scope(factory) as s:
        exp, _ = create_experiment(s, name="bm25 k5 vs k10", dataset_id=_dataset_id(s), mode="retrieval",
                                   baseline_config={"retrieval_strategy": "bm25", "top_k": 3},
                                   candidate_config={"retrieval_strategy": "bm25", "top_k": 10}, case_keys=CASES)
        exp_id = exp.id
        with pytest.raises(ExecutionRequestError):
            create_experiment(s, name="same", dataset_id=_dataset_id(s), mode="retrieval",
                              baseline_config={"retrieval_strategy": "bm25"},
                              candidate_config={"retrieval_strategy": "bm25"})
    assert run_experiment(factory, exp_id) == "COMPLETED"
    with session_scope(factory) as s:
        exp = s.get(Experiment, exp_id)
        cmp = exp.comparison
        assert cmp["complete"] and cmp["paired_cases"] == 4
        assert cmp["counts"]["not_applicable"] == 1
        assert sum(cmp["counts"].values()) == 4
        # top_k=3 vs 10 cannot change NDCG@5 beyond top 3 being identical prefixes -> no regressions
        assert cmp["counts"]["regressed"] == 0
        assert cmp["metrics"]["recall@10"]["candidate"] >= cmp["metrics"]["recall@10"]["baseline"]
        traces = list(s.scalars(select(Trace).where(Trace.experiment_id == exp_id)))
        assert len(traces) == 8


def _fake_result(case_key, status, passed, ndcg=None):
    return EvalResult(id=case_key + status, run_id="r", case_id=case_key, case_key=case_key, execution_status=status,
                      passed=passed, metrics={"retrieval": {"ndcg@5": ndcg} if ndcg is not None else {}},
                      details={"question": "q", "tags": []}, latency_ms=10.0)


def test_compare_excludes_inconclusive_pairs() -> None:
    base = [_fake_result("a", "COMPLETED", False), _fake_result("b", "COMPLETED", True),
            _fake_result("c", "FAILED", False), _fake_result("d", "COMPLETED", True)]
    cand = [_fake_result("a", "COMPLETED", True), _fake_result("b", "COMPLETED", False),
            _fake_result("c", "COMPLETED", True), _fake_result("d", "COMPLETED", True)]
    cmp = compare_runs(base, cand, "agent", True, True)
    assert cmp["counts"] == {"improved": 1, "regressed": 1, "unchanged": 1, "inconclusive": 1, "not_applicable": 0}
    assert cmp["paired_cases"] == 3
    assert cmp["metrics"]["task_success_rate"]["baseline"] == pytest.approx(2 / 3)
    assert compare_runs(base, cand, "agent", True, False)["verdict"] == "incomplete"


def _diagnose(factory, trace_id, use_llm=True):
    with session_scope(factory) as s:
        d, _ = create_diagnosis(s, trace_id, use_llm=use_llm)
        d_id = d.id
    assert run_diagnosis(factory, d_id) == "COMPLETED"
    with session_scope(factory) as s:
        d = s.get(Diagnosis, d_id)
        s.expunge(d)
    return d


@pytest.mark.parametrize("fault,category,rule", [
    ("tool_timeout", "tool_timeout", "R05_tool_timeout"),
    ("malformed_tool_response", "tool_exception", "R07_malformed_tool"),
    ("rate_limit", "rate_limited", "R02_rate_limited"),
    ("budget_exhaustion", "step_budget_exhausted", "R10_budget"),
    ("unsupported_citation", "invalid_citation", "R13_invalid_citation"),
])
def test_deterministic_diagnosis_of_faults(factory, scripted, monkeypatch, fault, category, rule) -> None:
    import research_agent.tools as rtools

    monkeypatch.setattr(rtools, "SEARCH_TIMEOUT_S", 0.2)
    _, _ex, tr, spans = _run(factory, fault=fault)
    llm_calls_before = len(scripted.calls)
    d = _diagnose(factory, tr.id)
    rep = d.report
    primary = rep["primary_finding"]
    assert primary["category"] == category and primary["rule_id"] == rule
    assert primary["method"] == "deterministic" and rep["llm"]["used"] is False
    assert len(scripted.calls) == llm_calls_before  # no model call for an objective failure
    span_ids = {s.id for s in spans}
    assert primary["evidence_span_ids"] and set(primary["evidence_span_ids"]) <= span_ids
    assert rep["validated"] is False and rep["synthetic_fault"] == fault
    with session_scope(factory) as s:  # the investigator is traced and did not modify the target
        inv = s.get(Trace, d.investigator_trace_id)
        assert inv.agent_id == "failure_investigator" and inv.status == "COMPLETED"
        assert len(list(s.scalars(select(Span).where(Span.trace_id == tr.id)))) == len(spans)


def test_model_inferred_hypotheses_are_validated(factory, scripted) -> None:
    # an evaluated wrong answer with no recorded error -> ambiguous -> LLM consulted
    with session_scope(factory) as s:
        run, _ = create_eval_run(s, dataset_id=_dataset_id(s), mode="agent", config=BM25,
                                 case_keys=["conflict-02"], enqueue=False)
        run_id = run.id
    scripted.queue("DraftAnswer", json.dumps({"answer": "It was 65 percent.", "abstained": False, "citations": [
        {"passage_id": "press-release-2024#3", "claim": "renewable sources supplied 65 percent in 2023"}],
        "uncertainty": "low", "uncertainty_reason": "", "conflicting_evidence": None}))
    run_eval_run(factory, run_id)
    with session_scope(factory) as s:
        r = s.scalar(select(EvalResult).where(EvalResult.run_id == run_id))
        assert r.passed is False and r.correctness == "incorrect"
        trace_id = r.trace_id
    d = _diagnose(factory, trace_id)
    rep = d.report
    inferred = [f for f in rep["findings"] if f["method"] == "model_inferred"]
    assert rep["llm"]["used"] is True and inferred
    assert "deadbeefdeadbeef" in rep["llm"]["rejected_span_refs"]
    # the scripted LLM claims "incorrect_answer" (consistent); free-text ids are validated too
    assert all(f["contradicted_by"] is None for f in inferred)
    assert all("deadbeefdeadbeef" not in f["evidence_span_ids"] for f in inferred)
    assert all(f["confidence"] <= 0.8 for f in inferred)
    # LLM disabled -> no hypotheses, explicit reason
    d2 = _diagnose(factory, trace_id, use_llm=False)
    assert d2.report["llm"]["used"] is False and "disabled" in d2.report["llm"]["reason"]


def test_successful_trace_has_no_failure(factory, scripted) -> None:
    _, _, tr, _ = _run(factory)
    rep = _diagnose(factory, tr.id).report
    assert rep["failure_observed"] is False and rep["findings"] == []


def test_investigator_never_sees_fault_label(factory, scripted) -> None:
    from app.diagnosis.evidence import InvestigationTools
    from app.diagnosis.investigator import _evidence_pack

    _run(factory)  # a successful reference trace exists
    _, _, tr, _ = _run(factory, fault="retrieval_miss")
    tools = InvestigationTools(factory, tr.id)
    ev = {"trace": tools.get_trace(), "failed": tools.get_failed_spans(), "model": tools.get_model_call_metadata(),
          "retrieval": tools.get_retrieval_results(), "evaluation": tools.get_evaluation_result()}
    ref = tools.compare_with_successful_trace()
    pack = _evidence_pack({"evidence": ev, "findings": [], "reference": {"successful": ref}})
    assert "retrieval_miss" not in pack and "stale index" not in pack and "fault" not in ref["config_differences"]


def test_interrupted_experiment_resumes_without_redoing_cases(factory) -> None:
    from app.experiments.service import mark_experiment_interrupted, resume_experiment

    with session_scope(factory) as s:
        exp, _ = create_experiment(s, name="resume", dataset_id=_dataset_id(s), mode="retrieval",
                                   baseline_config={"retrieval_strategy": "bm25", "top_k": 3},
                                   candidate_config={"retrieval_strategy": "bm25", "top_k": 10}, case_keys=CASES)
        exp_id = exp.id
    run_experiment(factory, exp_id)
    with session_scope(factory) as s:  # simulate a crash after completion of the baseline only
        exp = s.get(Experiment, exp_id)
        exp.status = "RUNNING"
        cand = s.get(EvalRun, exp.candidate_run_id)
        cand.status = "RUNNING"
        s.query(EvalResult).filter(EvalResult.run_id == cand.id, EvalResult.case_key != "fact-01").delete()
        baseline_ids = {r.id for r in s.scalars(select(EvalResult).where(EvalResult.run_id == exp.baseline_run_id))}
    mark_experiment_interrupted(factory, exp_id)
    with session_scope(factory) as s:
        assert s.get(Experiment, exp_id).status == "FAILED"
        resume_experiment(s, exp_id)
    assert run_experiment(factory, exp_id) == "COMPLETED"
    with session_scope(factory) as s:
        exp = s.get(Experiment, exp_id)
        assert exp.comparison["paired_cases"] == 4
        assert {r.id for r in s.scalars(select(EvalResult).where(EvalResult.run_id == exp.baseline_run_id))} == baseline_ids


def test_circuit_breaker_and_resume_retries_infrastructure_failures(factory, scripted, monkeypatch) -> None:
    from app.core.errors import ProviderConnectionError
    from app.evaluation.runner import ProviderCircuitOpen, resume_eval_run

    keys = ["fact-01", "fact-02", "fact-03", "fact-04", "fact-05"]
    with session_scope(factory) as s:
        run, _ = create_eval_run(s, dataset_id=_dataset_id(s), mode="agent", config=BM25, case_keys=keys, enqueue=False)
        run_id = run.id
    real_chat = scripted.chat

    def down(*a, **k):
        raise ProviderConnectionError("ollama is down")
    monkeypatch.setattr(scripted, "chat", down)
    with pytest.raises(ProviderCircuitOpen):
        run_eval_run(factory, run_id)
    with session_scope(factory) as s:
        run = s.get(EvalRun, run_id)
        assert run.status == "FAILED" and "consecutive" in run.error_message and run.progress_done == 3
    monkeypatch.setattr(scripted, "chat", real_chat)  # provider recovers
    with session_scope(factory) as s:
        resume_eval_run(s, run_id)
    assert run_eval_run(factory, run_id) == "COMPLETED"
    with session_scope(factory) as s:
        res = list(s.scalars(select(EvalResult).where(EvalResult.run_id == run_id)))
        assert len(res) == 5 and all(r.execution_status == "COMPLETED" for r in res)


def test_case_repair_reruns_only_named_cases_and_keeps_provenance(factory, scripted) -> None:
    from app.db.models import Execution
    from app.experiments.service import repair_experiment_cases

    keys = ["fact-01", "fact-04", "unans-01"]
    with session_scope(factory) as s:
        exp, _ = create_experiment(s, name="repair", dataset_id=_dataset_id(s), mode="agent",
                                   baseline_config=BM25, candidate_config={**BM25, "prompt_variant": "v2"}, case_keys=keys)
        exp_id = exp.id
    assert run_experiment(factory, exp_id) == "COMPLETED"
    with session_scope(factory) as s:
        exp = s.get(Experiment, exp_id)
        before = {r.case_key: r.execution_id for r in s.scalars(select(EvalResult).where(EvalResult.run_id == exp.baseline_run_id))}
        with pytest.raises(ExecutionRequestError):  # completed cases are not infrastructure failures
            repair_experiment_cases(s, exp_id, "baseline", ["fact-01"], "infrastructure_failure")
    with session_scope(factory) as s:
        entries = repair_experiment_cases(s, exp_id, "baseline", ["fact-01"], "resource_contention")
        assert entries[0]["previous_execution_id"] == before["fact-01"]
    calls_before = len(scripted.calls)
    assert run_experiment(factory, exp_id) == "COMPLETED"
    with session_scope(factory) as s:
        exp = s.get(Experiment, exp_id)
        after = {r.case_key: r.execution_id for r in s.scalars(select(EvalResult).where(EvalResult.run_id == exp.baseline_run_id))}
        assert after["fact-01"] != before["fact-01"]                       # re-executed
        assert after["fact-04"] == before["fact-04"] and after["unans-01"] == before["unans-01"]  # untouched
        assert s.get(Execution, before["fact-01"]) is not None             # old execution + trace kept
        assert exp.comparison["repairs"]["baseline"][0]["reason"] == "resource_contention"
        assert exp.comparison["paired_cases"] == 3
    assert len(scripted.calls) - calls_before == 2  # exactly one case re-run (plan + synthesize)
