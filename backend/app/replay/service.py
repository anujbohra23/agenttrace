"""Execution reconstruction and counterfactual replay.

Modes
-----
* ``reconstruction``  read-only view of a past run assembled from persisted records. No model or
                      tool call is made, and nothing is re-executed.
* ``full``            a brand-new execution of the whole agent with a (possibly modified) config.
* ``stage_synthesis`` a new execution that restores the source run's checkpointed pre-synthesis
                      state (plan, queries, retrieved passages) and re-runs only synthesize -> verify.
                      Allowed only when (a) a checkpoint exists, (b) the candidate differs from the
                      source config in synthesis-only fields, (c) agent version and corpus hash match.

Source traces/executions are never modified. Every replay records provenance: what was reused,
what was newly executed, and the versions/hashes of everything that shaped the result.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ErrorCategory
from app.core.ids import new_id, stable_hash
from app.db.models import (
    EvalCase,
    EvalDataset,
    EvalResult,
    EvalRun,
    Execution,
    Replay,
    ReplayCheckpoint,
    Span,
    Trace,
)
from app.db.session import session_scope
from app.evaluation.evaluators import evaluate_case
from app.execution import jobs
from app.execution.agents import get_agent
from app.execution.ownership import ensure_owner
from app.execution.service import ExecutionRequestError, create_execution, run_execution

log = logging.getLogger(__name__)

MODES = ("reconstruction", "full", "stage_synthesis")
REPLAYABLE_AGENTS = {"research_agent"}
SINGLE_REPLAY_NOTE = ("A single replay compares one execution against one other. It is not evidence that the change "
                      "improves the agent in general; use an evaluation or Autopilot run for that.")


class ReplayError(ExecutionRequestError):
    def __init__(self, message: str, category: str, status_code: int = 422) -> None:
        super().__init__(message, status_code=status_code, details={"replay_error": category})
        self.category = category


# ---- lookups ------------------------------------------------------------------------------


def find_case(session: Session, ex: Execution) -> EvalCase | None:
    if ex.eval_case_id:
        c = session.get(EvalCase, ex.eval_case_id)
        if c is not None:
            return c
    q = (ex.input or {}).get("question")
    return session.scalar(select(EvalCase).where(EvalCase.question == q).limit(1)) if q else None


def source_corpus_hash(session: Session, tr: Trace, ex: Execution) -> tuple[str | None, str]:
    """Corpus hash the source run used, and where that knowledge comes from."""
    prov = (tr.attributes or {}).get("provenance") or {}
    if prov.get("corpus_hash"):
        return prov["corpus_hash"], "trace provenance"
    if ex.eval_run_id:
        run = session.get(EvalRun, ex.eval_run_id)
        ds = session.get(EvalDataset, run.dataset_id) if run else None
        if ds is not None and ds.corpus_hash:
            return ds.corpus_hash, f"dataset {ds.name}@{ds.version} (corpus hash recorded at sync)"
    return None, "not recorded (pre-v2 playground trace)"


def current_corpus_hash() -> str:
    from app.execution.runtime import get_retrieval_engine

    return get_retrieval_engine().corpus.content_hash


def _load_source(session: Session, trace_id: str) -> tuple[Trace, Execution]:
    tr = session.get(Trace, trace_id)
    if tr is None:
        raise ReplayError("source trace not found", "incomplete_source", status_code=404)
    if tr.status == "RUNNING":
        raise ReplayError("source trace is still running", "incomplete_source", status_code=409)
    if tr.agent_id not in REPLAYABLE_AGENTS:
        raise ReplayError(f"agent {tr.agent_id!r} has no replay contract (declared tunable config + deterministic "
                          "tools); only the research agent supports replay", "unsupported_agent")
    ex = session.get(Execution, tr.execution_id) if tr.execution_id else None
    if ex is None or not ex.input or ex.config is None:
        raise ReplayError("source execution, input or configuration snapshot is missing", "missing_configuration")
    return tr, ex


def _validate_config(agent_id: str, cfg: dict[str, Any], what: str) -> dict[str, Any]:
    agent = get_agent(agent_id)
    assert agent is not None
    try:
        return agent.config_model.model_validate(cfg).model_dump(mode="json")
    except ValidationError as exc:
        raise ReplayError(f"{what} configuration is not valid for the current agent version: "
                          f"{exc.error_count()} error(s)", "incompatible_configuration") from exc


# ---- reconstruction -----------------------------------------------------------------------------


def reconstruct(session: Session, trace_id: str) -> dict[str, Any]:
    """Read-only reconstruction of a past execution from persisted records."""
    tr, ex = _load_source(session, trace_id)
    spans = list(session.scalars(select(Span).where(Span.trace_id == trace_id).order_by(Span.started_at, Span.sequence)))
    out = ex.output or {}
    case = find_case(session, ex)
    er = session.scalar(select(EvalResult).where(EvalResult.trace_id == trace_id))
    ck = session.scalar(select(ReplayCheckpoint).where(ReplayCheckpoint.execution_id == ex.id))
    corpus, corpus_src = source_corpus_hash(session, tr, ex)
    prov = (tr.attributes or {}).get("provenance") or {}
    missing = []
    if not prov:
        missing.append("provenance (prompt hashes, model ids) was not recorded for this pre-v2 trace")
    if ck is None:
        missing.append("no pre-synthesis checkpoint: only full replay is possible")
    if corpus is None:
        missing.append("corpus version unknown")
    return {
        "mode": "reconstruction", "note": "Reconstructed from persisted records; no model or tool call was made.",
        "trace_id": tr.id, "execution_id": ex.id, "agent_id": tr.agent_id, "agent_version": tr.agent_version,
        "status": tr.status, "error_category": tr.error_category, "error_message": tr.error_message,
        "question": ex.input.get("question"), "config": ex.config, "config_hash": stable_hash(ex.config),
        "plan": out.get("plan"), "queries": out.get("queries"),
        "retrieved_passage_ids": (out.get("retrieved_passage_ids") or [])[:15],
        "passages_used": out.get("passages_used"), "answer": out.get("answer"), "abstained": out.get("abstained"),
        "citations": out.get("citations"), "grounding": out.get("grounding"),
        "llm_calls": [{"span_id": s.id, "name": s.name, "model": s.model_name, "input_tokens": s.input_tokens,
                       "output_tokens": s.output_tokens, "duration_ms": s.duration_ms, "status": s.status}
                      for s in spans if s.kind == "llm"],
        "tool_calls": [{"span_id": s.id, "tool": s.tool_name, "status": s.status, "duration_ms": s.duration_ms,
                        "error_category": s.error_category, "input": (s.input_preview or "")[:200]}
                       for s in spans if s.kind == "tool"],
        "evaluation": None if er is None else {"case_key": er.case_key, "passed": er.passed,
                                               "correctness": er.correctness, "failure_category": er.failure_category,
                                               "retrieval": (er.metrics or {}).get("retrieval")},
        "dataset_case": None if case is None else {"case_key": case.case_key, "dataset_id": case.dataset_id},
        "provenance": prov or None, "corpus_hash": corpus, "corpus_hash_source": corpus_src,
        "checkpoint": None if ck is None else {"checkpoint_id": ck.id, "stage": ck.stage,
                                               "agent_version": ck.agent_version,
                                               "passages": len(ck.state.get("passages", []))},
        "replay_support": {"full": True, "stage_synthesis": ck is not None}, "missing": missing,
    }


# ---- creation --------------------------------------------------------------------------------------


def plan_replay(session: Session, tr: Trace, ex: Execution, mode: str, overrides: dict[str, Any],
                acknowledge_unverified_corpus: bool = False) -> dict[str, Any]:
    """Validate a replay request. Returns resolved configs, checkpoint and provenance or raises ReplayError."""
    if mode not in MODES:
        raise ReplayError(f"mode must be one of {MODES}", "invalid_mode")
    from research_agent.config import AGENT_VERSION
    from research_agent.graph import upstream_config

    src = _validate_config(tr.agent_id, ex.config, "source")
    cand = _validate_config(tr.agent_id, {**src, **overrides}, "candidate")
    corpus, corpus_src = source_corpus_hash(session, tr, ex)
    now_corpus = current_corpus_hash()
    prov: dict[str, Any] = {"source_corpus_hash": corpus, "source_corpus_hash_source": corpus_src,
                            "current_corpus_hash": now_corpus, "source_agent_version": tr.agent_version,
                            "replay_agent_version": AGENT_VERSION,
                            "source_provenance": (tr.attributes or {}).get("provenance")}
    if mode != "reconstruction":
        if corpus is None and not acknowledge_unverified_corpus:
            raise ReplayError("the corpus version used by the source run was not recorded; refusing to assume it "
                              "matches the current corpus (pass acknowledge_unverified_corpus to override)",
                              "missing_corpus_version")
        if corpus is not None and corpus != now_corpus:
            raise ReplayError(f"corpus changed since the source run ({corpus} -> {now_corpus}); replay would not be "
                              "comparable", "corpus_mismatch")
        if corpus is None:
            prov["corpus_unverified_override"] = True
    checkpoint = None
    if mode == "stage_synthesis":
        checkpoint = session.scalar(select(ReplayCheckpoint).where(ReplayCheckpoint.execution_id == ex.id,
                                                                   ReplayCheckpoint.stage == "pre_synthesis"))
        if checkpoint is None:
            raise ReplayError("no pre-synthesis checkpoint exists for this execution (runs before v1.2.0 support "
                              "full replay only)", "missing_checkpoint")
        if checkpoint.agent_version != AGENT_VERSION:
            raise ReplayError(f"checkpoint was written by agent {checkpoint.agent_version}, current is "
                              f"{AGENT_VERSION}; use a full replay", "incompatible_checkpoint")
        if checkpoint.corpus_hash != now_corpus:
            raise ReplayError("checkpoint corpus differs from the current corpus", "corpus_mismatch")
        if stable_hash(upstream_config(cand)) != checkpoint.upstream_config_hash:
            changed = sorted(k for k in set(src) | set(cand)
                             if src.get(k) != cand.get(k) and k in upstream_config({k: 1}))
            raise ReplayError(f"stage-scoped replay cannot change upstream settings {changed}: reusing the old "
                              "retrieval/planning state would be invalid; use a full replay", "invalid_replay_boundary")
        prov["reused_operations"] = ["plan", "search", "inspect (retrieved passages, assessment)"]
        prov["executed_operations"] = ["synthesize", "verify"]
    elif mode == "full":
        prov["reused_operations"] = []
        prov["executed_operations"] = ["plan", "search", "inspect", "followup?", "synthesize", "verify"]
    return {"source_config": src, "candidate_config": cand, "checkpoint": checkpoint, "provenance": prov}


def create_replay(session: Session, trace_id: str, *, mode: str, overrides: dict[str, Any] | None = None,
                  acknowledge_unverified_corpus: bool = False, idempotency_key: str | None = None,
                  autopilot_job_id: str | None = None, enqueue: bool = True) -> tuple[Replay, bool]:
    from app.registry.service import config_diff

    if idempotency_key:
        existing = session.scalar(select(Replay).where(Replay.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    tr, ex = _load_source(session, trace_id)
    plan = plan_replay(session, tr, ex, mode, overrides or {}, acknowledge_unverified_corpus)
    src, cand = plan["source_config"], plan["candidate_config"]
    rp = Replay(id=new_id(), mode=mode, idempotency_key=idempotency_key, source_trace_id=tr.id,
                source_execution_id=ex.id, source_config=src, source_config_hash=stable_hash(src),
                candidate_config=None if mode == "reconstruction" else cand,
                candidate_config_hash=None if mode == "reconstruction" else stable_hash(cand),
                config_diff={} if mode == "reconstruction" else config_diff(src, cand),
                checkpoint_id=plan["checkpoint"].id if plan["checkpoint"] else None,
                provenance=plan["provenance"], autopilot_job_id=autopilot_job_id, status="PENDING")
    session.add(rp)
    session.flush()
    if mode == "reconstruction":
        rp.reconstruction = reconstruct(session, tr.id)
        rp.status, rp.started_at, rp.finished_at = "COMPLETED", datetime.now(UTC), datetime.now(UTC)
    elif enqueue:
        jobs.enqueue(session, "replay", rp.id)
    return rp, True


# ---- execution -----------------------------------------------------------------------------------------


def run_replay(factory: sessionmaker[Session], replay_id: str) -> str:
    with session_scope(factory) as s:
        rp = s.get(Replay, replay_id)
        if rp is None or rp.status != "PENDING":
            return rp.status if rp else "MISSING"
        rp.status, rp.started_at = "RUNNING", datetime.now(UTC)
        src_ex = s.get(Execution, rp.source_execution_id)
        assert src_ex is not None and rp.candidate_config is not None
        resume = None
        if rp.mode == "stage_synthesis":
            ck = s.get(ReplayCheckpoint, rp.checkpoint_id) if rp.checkpoint_id else None
            if ck is None:
                rp.status, rp.error_category = "FAILED", "missing_checkpoint"
                rp.error_message, rp.finished_at = "checkpoint disappeared", datetime.now(UTC)
                return "FAILED"
            resume = dict(ck.state)
        new_ex, _ = create_execution(s, src_ex.agent_id, src_ex.input, rp.candidate_config, enqueue=False)
        new_ex_id, mode, source_trace = new_ex.id, rp.mode, rp.source_trace_id
        rp.new_execution_id = new_ex_id
    run_execution(factory, new_ex_id, resume_state=resume, trace_attributes={
        "replay": {"replay_id": replay_id, "mode": mode, "source_trace_id": source_trace}})
    with session_scope(factory) as s:
        ensure_owner(s)
        rp = s.get(Replay, replay_id)
        assert rp is not None
        done_ex = s.get(Execution, new_ex_id)
        assert done_ex is not None
        new_ex = done_ex
        rp.new_trace_id = new_ex.trace_id
        rp.comparison = compare_executions(s, rp.source_execution_id, new_ex_id)  # type: ignore[arg-type]
        new_tr = s.get(Trace, new_ex.trace_id) if new_ex.trace_id else None
        rp.provenance = {**rp.provenance, "replay_provenance": (new_tr.attributes or {}).get("provenance") if new_tr else None,
                         "replay_model": new_tr.model_name if new_tr else None}
        if new_ex.status == "COMPLETED":
            rp.status = "COMPLETED"
        else:
            rp.status = "FAILED"
            rp.error_category = new_ex.error_category or ErrorCategory.UNKNOWN.value
            rp.error_message = new_ex.error_message
        rp.finished_at = datetime.now(UTC)
        return rp.status


def mark_replay_interrupted(factory: sessionmaker[Session], replay_id: str) -> None:
    with session_scope(factory) as s:
        rp = s.get(Replay, replay_id)
        if rp is not None and rp.status in ("PENDING", "RUNNING"):
            rp.status, rp.error_category = "FAILED", ErrorCategory.INTERRUPTED.value
            rp.error_message, rp.finished_at = "worker stopped during replay", datetime.now(UTC)
        if rp is not None and rp.new_execution_id:
            from app.execution.service import mark_interrupted

            mark_interrupted(factory, rp.new_execution_id)


# ---- comparison ----------------------------------------------------------------------------------------


def execution_summary(session: Session, ex: Execution, case: EvalCase | None) -> dict[str, Any]:
    spans = list(session.scalars(select(Span).where(Span.trace_id == ex.trace_id))) if ex.trace_id else []
    out = ex.output or {}
    ev = evaluate_case(case, ex, spans, "agent") if case is not None else None
    llm = [s for s in spans if s.kind == "llm"]
    tin = [s.input_tokens for s in llm]
    tout = [s.output_tokens for s in llm]
    latency = ((ex.finished_at - ex.started_at).total_seconds() * 1000) if ex.finished_at and ex.started_at else None
    return {
        "execution_id": ex.id, "trace_id": ex.trace_id, "status": ex.status, "error_category": ex.error_category,
        "answer": out.get("answer"), "abstained": out.get("abstained"), "grounding": out.get("grounding"),
        "citations": [{k: c.get(k) for k in ("passage_id", "raw_passage_id", "exists", "retrieved_in_run",
                                             "supported", "format_issue", "claim")} for c in out.get("citations") or []],
        "retrieved_passage_ids": (out.get("retrieved_passage_ids") or [])[:10],
        "passages_used": out.get("passages_used"), "queries": out.get("queries"),
        "passed": ev["passed"] if ev else None, "correctness": ev["correctness"] if ev else None,
        "failure_category": ev["failure_category"] if ev else None,
        "missing_facts": ((ev["details"].get("correctness") or {}).get("missing_groups") if ev else None),
        "retrieval_metrics": (ev["metrics"].get("retrieval") if ev else None),
        "tool_calls": sum(1 for s in spans if s.kind == "tool"),
        "llm_calls": len(llm),
        "input_tokens": sum(tin) if llm and None not in tin else None,
        "output_tokens": sum(tout) if llm and None not in tout else None,
        "latency_ms": latency,
        "node_path": [s.name for s in sorted(spans, key=lambda x: x.started_at) if s.kind == "node"],
    }


def compare_executions(session: Session, source_execution_id: str, new_execution_id: str) -> dict[str, Any]:
    from app.registry.service import config_diff

    a = session.get(Execution, source_execution_id)
    b = session.get(Execution, new_execution_id)
    assert a is not None and b is not None
    case = find_case(session, a)
    sa, sb = execution_summary(session, a, case), execution_summary(session, b, case)
    if a.status != "COMPLETED" or b.status != "COMPLETED":
        verdict = "inconclusive"  # an execution that did not complete says nothing about the configuration
    elif sa["passed"] is None or sb["passed"] is None:
        verdict = "not_scored" if case is None else "inconclusive"
    elif sb["passed"] and not sa["passed"]:
        verdict = "fixed"
    elif sa["passed"] and not sb["passed"]:
        verdict = "broke"
    else:
        verdict = "same_outcome"
    return {"case": None if case is None else {"case_key": case.case_key, "expected_answer": case.expected_answer,
                                               "dataset_id": case.dataset_id},
            "original": sa, "replay": sb, "verdict": verdict,
            "config_diff": config_diff(a.config or {}, b.config or {}),
            "answer_changed": (sa["answer"] or "") != (sb["answer"] or ""),
            "note": SINGLE_REPLAY_NOTE}


def replay_json(rp: Replay, full: bool = False) -> dict[str, Any]:
    d = {"replay_id": rp.id, "mode": rp.mode, "status": rp.status, "source_trace_id": rp.source_trace_id,
         "source_execution_id": rp.source_execution_id, "source_config_hash": rp.source_config_hash,
         "candidate_config_hash": rp.candidate_config_hash, "config_diff": rp.config_diff,
         "new_execution_id": rp.new_execution_id, "new_trace_id": rp.new_trace_id,
         "autopilot_job_id": rp.autopilot_job_id, "error_category": rp.error_category,
         "error_message": rp.error_message, "created_at": rp.created_at, "started_at": rp.started_at,
         "finished_at": rp.finished_at,
         "verdict": (rp.comparison or {}).get("verdict")}
    if full:
        d.update({"source_config": rp.source_config, "candidate_config": rp.candidate_config,
                  "provenance": rp.provenance, "reconstruction": rp.reconstruction, "comparison": rp.comparison,
                  "checkpoint_id": rp.checkpoint_id})
    return d
