"""End-to-end Autopilot workflow on PostgreSQL with a scripted (mock) LLM.

Verifies orchestration, persistence, replay, statistics, policy, approval and rollback. These are
mocked-provider tests: they do not show that real models improve (see test_real_ollama / docs)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.autopilot.review import approve_job, reject_job
from app.autopilot.service import create_job, resume_job, run_job
from app.db.models import (
    AutopilotCandidate,
    AutopilotCaseResult,
    AutopilotEvent,
    AutopilotHypothesis,
    AutopilotJob,
    DatasetPartition,
    EvalDataset,
    EvalResult,
    Execution,
    Replay,
)
from app.db.session import session_scope
from app.evaluation.runner import create_eval_run, run_eval_run
from app.execution.service import ExecutionRequestError, create_execution, run_execution
from app.registry import service as registry
from tests.test_execution_db import BM25, _run

pytestmark = pytest.mark.db
BAD = json.dumps({"answer": "Island Grid Services and KIEC work together on the island grid.", "abstained": False,
                  "citations": [{"passage_id": "kiec-overview#4", "claim": "Island Grid Services and KIEC grid"}],
                  "uncertainty": "low", "uncertainty_reason": "", "conflicting_evidence": None})
SMALL = {"max_candidates": 2, "rungs": [2, 4], "holdout_cases": 3, "max_executions": 60}
BASE_CFG = {**BM25}


def _failed_multi09(factory, scripted) -> str:
    with session_scope(factory) as s:
        ds = s.scalar(select(EvalDataset.id).where(EvalDataset.name == "kestrel-qa"))
        run, _ = create_eval_run(s, dataset_id=ds, mode="agent", config=BASE_CFG, case_keys=["multi-09"], enqueue=False)
        rid = run.id
    scripted.queue("DraftAnswer", BAD)
    run_eval_run(factory, rid)
    with session_scope(factory) as s:
        r = s.scalar(select(EvalResult).where(EvalResult.run_id == rid))
        assert r.passed is False
        return r.trace_id


def _job(factory, trace_id, **kw):
    with session_scope(factory) as s:
        job, _ = create_job(s, trace_id, budget=kw.pop("budget", SMALL), **kw)
        return job.id


def test_full_autopilot_journey(factory, scripted) -> None:
    tid = _failed_multi09(factory, scripted)
    # The configuration being optimised must be the active one for approval to be allowed.
    with session_scope(factory) as s:
        v, _ = registry.register_version(s, "research_agent", BASE_CFG, source="manual", actor="t")
        registry.promote(s, "research_agent", v.id, expected_revision=1, actor="t")
    scripted.queue("DraftAnswer", BAD)  # reproduction reproduces the omission
    scripted.queue("LLMProposals", json.dumps({"proposals": [
        {"parameter": "top_k", "value_json": "8", "rationale": "more passages", "predicted_improvement": "x", "tradeoff": "y",
         "confidence": 0.9},
        {"parameter": "synthesis_instructions", "value_json": "[\"quote_figures\"]", "rationale": "figures",
         "predicted_improvement": "x", "tradeoff": "y", "confidence": 0.9}]}))
    job_id = _job(factory, tid, allowed_dimensions=["prompt"])
    assert run_job(factory, job_id) == "AWAITING_REVIEW"
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        assert job.diagnosis["family"] == "synthesis" and job.target_case_key == "multi-09"
        assert job.decision == "RECOMMEND" and job.recommendation["requires_human_approval"]
        gates = {g["gate"]: g["status"] for g in job.recommendation["policy"]["gates"]}
        assert gates["target_fixed"] == "pass" and gates["regressions"] == "pass" and gates["holdout"] == "pass"
        hyps = list(s.scalars(select(AutopilotHypothesis).where(AutopilotHypothesis.job_id == job_id)))
        rejected = [h for h in hyps if h.status == "rejected"]
        assert any(h.method == "model_inferred" and "dimension 'retrieval' not allowed" in (h.rejection_reason or "")
                   for h in rejected)  # model proposal outside the allowed / evidence-consistent space
        cands = list(s.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id)))
        assert len([c for c in cands if c.role == "candidate"]) <= 2
        rec = next(c for c in cands if c.status == "recommended")
        assert "complete_all_parts" in rec.config["synthesis_instructions"] or \
            "enumerate_specifics" in rec.config["synthesis_instructions"]
        # target replays are real Replay rows; synthesis candidates were stage-replayed from the reproduction
        modes = {r.mode for r in s.scalars(select(Replay).where(Replay.autopilot_job_id == job_id))}
        assert {"reconstruction", "full", "stage_synthesis"} <= modes
        results = list(s.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id)))
        part = s.get(DatasetPartition, job.partition_id)
        hold = {r.case_key for r in results if r.partition == "holdout"}
        opt = {r.case_key for r in results if r.partition == "optimization"}
        assert hold and opt and not hold & opt and hold <= set(part.holdout_keys) and part.holdout_uses == 1
        assert all(r.trace_id for r in results)  # every measurement links to a real trace
        assert {r.replay_mode for r in results if r.candidate_id == rec.id and r.partition != "target"} == {"stage_synthesis"}
        assert job.pareto["nondominated"] and job.optimizer_trace_id
        stages = [e.stage for e in s.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == job_id,
                                                                         AutopilotEvent.kind == "stage_started"))]
        assert stages[:3] == ["load_target", "reconstruct_evidence", "diagnose_failure"]
        # held-out questions never reached the optimizer's LLM
        hold_q = [c for c in part.holdout_keys]
        prompt = next(c for c in scripted.calls if c["schema"] == "LLMProposals")["messages"][-1]["content"]
        assert not any(k in prompt for k in hold_q)
        act_rev = registry.get_active(s, "research_agent")[0].revision
    with session_scope(factory) as s:  # stale revision is refused
        with pytest.raises(ExecutionRequestError):
            approve_job(s, job_id, expected_revision=act_rev - 1, actor="alice")
    with session_scope(factory) as s:
        act = approve_job(s, job_id, expected_revision=act_rev, actor="alice", reason="demo")
        promoted = act.version_id
        assert s.get(AutopilotJob, job_id).review["action"] == "approved"
    with session_scope(factory) as s:  # new ordinary runs use the promoted version
        cfg, vid = registry.resolve_run_config(s, "research_agent", {})
        assert vid == promoted and cfg["synthesis_instructions"]
        ex, _ = create_execution(s, "research_agent", {"question": "Who leads KIEC?"}, cfg, enqueue=False,
                                 config_version_id=vid)
        ex_id = ex.id
    run_execution(factory, ex_id)
    with session_scope(factory) as s:
        assert s.get(Execution, ex_id).config_version_id == promoted
        prev = s.get(AutopilotJob, job_id).review["previous_version_id"]
        registry.rollback(s, "research_agent", prev, expected_revision=act_rev + 1, actor="alice", reason="rollback")
    with session_scope(factory) as s:
        assert registry.get_active(s, "research_agent")[1].id == prev
        assert s.get(Execution, ex_id).config["synthesis_instructions"]  # old run keeps its snapshot
        with pytest.raises(ExecutionRequestError):  # cannot approve twice
            approve_job(s, job_id, expected_revision=act_rev + 2, actor="alice")


def test_no_candidate_fixes_target_is_reported_honestly(factory, scripted) -> None:
    tid = _failed_multi09(factory, scripted)
    for _ in range(4):
        scripted.queue("DraftAnswer", BAD)  # every replay keeps omitting the facts
    job_id = _job(factory, tid, use_llm=False, allowed_dimensions=["prompt"])
    assert run_job(factory, job_id) == "COMPLETED"
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        assert job.decision == "REJECT" and job.recommendation["stop"]["code"] == "target_not_fixed"
        assert not s.scalar(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id,
                                                              AutopilotCaseResult.partition == "holdout"))
        with pytest.raises(ExecutionRequestError):
            approve_job(s, job_id, expected_revision=1, actor="x")


def test_synthetic_fault_and_passing_runs_stop_early(factory, scripted, monkeypatch) -> None:
    import research_agent.tools as rtools

    monkeypatch.setattr(rtools, "SEARCH_TIMEOUT_S", 0.2)
    _, _, tr, _ = _run(factory, "How are responsibilities divided between Island Grid Services and KIEC?",
                       fault="tool_timeout")
    job_id = _job(factory, tr.id, use_llm=False)
    run_job(factory, job_id)
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        assert job.recommendation["stop"]["code"] == "not_configurable" and job.diagnosis["family"] == "infrastructure"


def test_budget_exhaustion_yields_needs_more_evidence(factory, scripted) -> None:
    tid = _failed_multi09(factory, scripted)
    scripted.queue("DraftAnswer", BAD)
    job_id = _job(factory, tid, use_llm=False, allowed_dimensions=["prompt"],
                  budget={**SMALL, "max_executions": 6, "rungs": [3, 6]})
    run_job(factory, job_id)
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        assert job.decision in ("NEEDS_MORE_EVIDENCE", "REJECT")
        assert job.budget_used["executions"] <= 7
        assert any(e.kind == "warning" and "budget" in e.message for e in
                   s.scalars(select(AutopilotEvent).where(AutopilotEvent.job_id == job_id)))


def test_job_validation_reject_and_resume(factory, scripted) -> None:
    tid = _failed_multi09(factory, scripted)
    with session_scope(factory) as s:
        for bad in ({"budget": {"max_executions": 10_000}}, {"budget": {"rungs": [6, 3]}},
                    {"policy": "yolo"}, {"allowed_dimensions": ["shell"]}, {"budget": {"max_concurrency": 4}}):
            with pytest.raises(ExecutionRequestError):
                create_job(s, tid, **bad)
        a, c1 = create_job(s, tid, idempotency_key="k")
        b, c2 = create_job(s, tid, idempotency_key="k")
        assert a.id == b.id and c1 and not c2
        a.status = "FAILED"
    with session_scope(factory) as s:
        assert resume_job(s, a.id).status == "PENDING"
        with pytest.raises(ExecutionRequestError):
            reject_job(s, a.id, actor="x")  # not awaiting review


def _bm25_retrieval_miss(factory, scripted) -> str:
    """para-fact-06: BM25 retrieves nothing relevant (measured: recall@10 = 0) -> a genuine retrieval miss."""
    with session_scope(factory) as s:
        ds = s.scalar(select(EvalDataset.id).where(EvalDataset.name == "kestrel-qa-paraphrase"))
        run, _ = create_eval_run(s, dataset_id=ds, mode="agent", config=BASE_CFG, case_keys=["para-fact-06"],
                                 enqueue=False)
        rid = run.id
    run_eval_run(factory, rid)
    with session_scope(factory) as s:
        r = s.scalar(select(EvalResult).where(EvalResult.run_id == rid))
        assert r.passed is False and r.failure_category == "retrieval_miss"
        return r.trace_id


@pytest.mark.ml
@pytest.mark.parametrize("dims,expect_probe", [(["retrieval"], True), (["retrieval", "context"], False)])
def test_retrieval_jobs_measure_every_arm_the_same_way(factory, scripted, dims, expect_probe) -> None:
    tid = _bm25_retrieval_miss(factory, scripted)
    job_id = _job(factory, tid, use_llm=False, allowed_dimensions=dims, policy={"require_target_fixed": False},
                  budget={**SMALL, "max_candidates": 4})
    run_job(factory, job_id)
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        assert job.diagnosis["family"] == "retrieval"
        cands = {c.id: c for c in s.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id))}
        strategies = {c.config["retrieval_strategy"] for c in cands.values()}
        assert "bm25" in strategies and {"hybrid_rerank", "dense"} & strategies  # BM25 baseline plus alternatives
        if not expect_probe:
            widen = [c for c in cands.values() if c.diff.get("max_passages")]
            assert widen and "top_k" in widen[0].diff  # widening changes both, or it cannot reach the model
        modes = {r.replay_mode for r in s.scalars(select(AutopilotCaseResult).where(
            AutopilotCaseResult.job_id == job_id, AutopilotCaseResult.partition != "target"))}
        if modes:  # every non-target measurement uses one mode for all arms
            assert modes == ({"retrieval_probe"} if expect_probe else {"full"})
