"""Autopilot job runtime: event log, budget accounting and (candidate, case) evaluation.

Every evaluation is a real, traced execution (or a retrieval-probe execution) scored with the
standard deterministic evaluator; results are persisted immediately so jobs survive restarts and
completed work is never redone.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.autopilot.search_space import is_synthesis_only, retrieval_only
from app.autopilot.selection import CaseOutcome
from app.core.ids import new_id
from app.db.models import (
    AutopilotCandidate,
    AutopilotCaseResult,
    AutopilotEvent,
    AutopilotJob,
    EvalCase,
    Execution,
    ReplayCheckpoint,
    Span,
)
from app.db.session import session_scope
from app.evaluation.evaluators import evaluate_case
from app.evaluation.runner import INFRA_FAILURES
from app.execution.ownership import ensure_owner
from app.execution.service import create_execution, run_execution

log = logging.getLogger(__name__)

DEFAULT_BUDGET = {"max_candidates": 4, "max_executions": 60, "max_llm_calls": 150, "max_wall_clock_s": 2400,
                  "max_tokens": 300_000, "rungs": [3, 6], "holdout_cases": 6, "max_concurrency": 1}
BUDGET_LIMITS = {"max_candidates": (1, 8), "max_executions": (5, 200), "max_llm_calls": (5, 600),
                 "max_wall_clock_s": (60, 7200), "max_tokens": (10_000, 2_000_000), "holdout_cases": (0, 20)}


class BudgetExceeded(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


class JobCancelled(Exception):
    """Raised at the next evaluation checkpoint after a cancellation request (shared job-control contract)."""


def emit(factory: sessionmaker[Session], job_id: str, stage: str, kind: str, message: str, **data: Any) -> None:
    with session_scope(factory) as s:
        s.add(AutopilotEvent(job_id=job_id, stage=stage, kind=kind, message=message, data=data))
        if kind == "stage_started":
            job = s.get(AutopilotJob, job_id)
            if job is not None:
                job.stage = stage


@dataclass
class JobRuntime:
    factory: sessionmaker[Session]
    job_id: str
    budget: dict[str, Any]
    eval_mode: str = "agent"  # agent | retrieval
    used: dict[str, Any] = field(default_factory=lambda: {"executions": 0, "llm_calls": 0, "tokens": 0,
                                                          "tokens_unknown": 0, "tool_calls": 0})
    t0: float = field(default_factory=time.monotonic)
    consecutive_infra: int = 0

    def load_used(self) -> None:
        with session_scope(self.factory) as s:
            job = s.get(AutopilotJob, self.job_id)
            if job and job.budget_used:
                self.used.update({k: v for k, v in job.budget_used.items() if k in self.used})

    def check(self) -> None:
        with session_scope(self.factory) as s:
            ensure_owner(s)  # cooperative stop point: lost lease, shutdown or maximum runtime
            job = s.get(AutopilotJob, self.job_id)
            if job is not None and job.cancel_requested_at is not None:
                raise JobCancelled(f"cancelled by {job.cancel_requested_by or 'unknown'}")
        b = self.budget
        if self.used["executions"] >= b["max_executions"]:
            raise BudgetExceeded(f"execution budget exhausted ({b['max_executions']})")
        if self.used["llm_calls"] >= b["max_llm_calls"]:
            raise BudgetExceeded(f"LLM-call budget exhausted ({b['max_llm_calls']})")
        if self.used["tokens"] >= b["max_tokens"]:
            raise BudgetExceeded(f"token budget exhausted ({b['max_tokens']})")
        if time.monotonic() - self.t0 >= b["max_wall_clock_s"]:
            raise BudgetExceeded(f"wall-clock budget exhausted ({b['max_wall_clock_s']} s)")

    def account(self, spans: list[Span]) -> None:
        self.used["executions"] += 1
        llm = [s for s in spans if s.kind == "llm"]
        self.used["llm_calls"] += len(llm)
        self.used["tool_calls"] += sum(1 for s in spans if s.kind == "tool")
        for s in llm:
            if s.input_tokens is None or s.output_tokens is None:
                self.used["tokens_unknown"] += 1  # counted separately; never assumed to be zero
            else:
                self.used["tokens"] += s.input_tokens + s.output_tokens
        self.persist()

    def persist(self) -> None:
        with session_scope(self.factory) as s:
            job = s.get(AutopilotJob, self.job_id)
            if job is not None:
                job.budget_used = {**self.used, "wall_clock_s": round(time.monotonic() - self.t0, 1),
                                   "note": "local inference: no monetary cost estimate, but compute is real"}

    def note_outcome(self, status: str, category: str | None) -> None:
        if status != "COMPLETED" and category in INFRA_FAILURES:
            self.consecutive_infra += 1
            if self.consecutive_infra >= 3:
                raise ProviderUnavailable(f"{self.consecutive_infra} consecutive provider/infrastructure failures")
        else:
            self.consecutive_infra = 0


def outcome_from(r: AutopilotCaseResult) -> CaseOutcome:
    m = r.metrics or {}
    perf = m.get("performance") or {}
    return CaseOutcome(case_key=r.case_key, completed=r.execution_status == "COMPLETED", passed=r.passed,
                       citation_validity=(m.get("grounding") or {}).get("citation_validity"),
                       latency_ms=r.latency_ms, tokens=perf.get("tokens_total"),
                       ndcg5=(m.get("retrieval") or {}).get("ndcg@5"), synthesis_ms=perf.get("synthesis_ms"),
                       synthesis_tokens=perf.get("synthesis_tokens"), trace_id=r.trace_id)


def on_basis(o: CaseOutcome, basis: str) -> CaseOutcome:
    """Re-express latency/tokens on a comparable basis. Stage-replayed candidates only execute synthesis,
    so comparing them with full baseline runs end-to-end would be meaningless."""
    if basis == "synthesis_stage":
        return CaseOutcome(o.case_key, o.completed, o.passed, o.citation_validity, o.synthesis_ms, o.synthesis_tokens,
                           o.ndcg5, o.synthesis_ms, o.synthesis_tokens, o.trace_id)
    return o


def existing_result(s: Session, candidate_id: str, case_key: str, partition: str) -> AutopilotCaseResult | None:
    return s.scalar(select(AutopilotCaseResult).where(AutopilotCaseResult.candidate_id == candidate_id,
                                                      AutopilotCaseResult.case_key == case_key,
                                                      AutopilotCaseResult.partition == partition))


def evaluate(rt: JobRuntime, candidate_id: str, case_key: str, dataset_id: str, partition: str, rung: int,
             baseline_id: str) -> CaseOutcome:
    """Evaluate one candidate on one case (idempotent). Baseline always runs a full execution; a
    synthesis-only candidate is stage-replayed from the baseline's checkpoint for the same case."""
    with session_scope(rt.factory) as s:
        prior = existing_result(s, candidate_id, case_key, partition)
        if prior is not None:
            return outcome_from(prior)
        cand = s.get(AutopilotCandidate, candidate_id)
        base = s.get(AutopilotCandidate, baseline_id)
        case = s.scalar(select(EvalCase).where(EvalCase.dataset_id == dataset_id, EvalCase.case_key == case_key))
        assert cand is not None and base is not None and case is not None
        cfg, base_cfg, case_id, question = dict(cand.config), dict(base.config), case.id, case.question
        resume, mode = None, "full"
        if rt.eval_mode == "retrieval" and (cand.role == "baseline" or retrieval_only(base_cfg, cfg)):
            mode = "retrieval_probe"
        elif cand.role != "baseline" and is_synthesis_only(base_cfg, cfg):
            base_res = existing_result(s, baseline_id, case_key, partition)
            ck = (s.scalar(select(ReplayCheckpoint).where(ReplayCheckpoint.execution_id == base_res.execution_id))
                  if base_res and base_res.execution_id else None)
            if ck is not None:
                resume, mode = dict(ck.state), "stage_synthesis"
    rt.check()
    agent_id = "retrieval_probe" if mode == "retrieval_probe" else "research_agent"
    # The probe ranks to depth 10 so recall@10 / NDCG are comparable across candidates.
    run_cfg = ({"retrieval_strategy": cfg["retrieval_strategy"], "candidate_k": cfg["candidate_k"], "top_k": 10}
               if mode == "retrieval_probe" else cfg)
    with session_scope(rt.factory) as s:
        ex, _ = create_execution(s, agent_id, {"question": question}, run_cfg, eval_case_id=case_id, enqueue=False)
        ex_id = ex.id
    t0 = time.perf_counter()
    run_execution(rt.factory, ex_id, resume_state=resume, trace_attributes={
        "autopilot": {"job_id": rt.job_id, "candidate_id": candidate_id, "partition": partition, "rung": rung,
                      "mode": mode}})
    with session_scope(rt.factory) as s:
        ex_row = s.get(Execution, ex_id)
        case = s.get(EvalCase, case_id)
        assert ex_row is not None and case is not None
        spans = list(s.scalars(select(Span).where(Span.trace_id == ex_row.trace_id)))
        fields = evaluate_case(case, ex_row, spans, "retrieval" if mode == "retrieval_probe" else "agent")
        perf = fields["metrics"].setdefault("performance", {})
        tin, tout = perf.get("input_tokens"), perf.get("output_tokens")
        perf["tokens_total"] = (tin + tout) if tin is not None and tout is not None else (0 if mode == "retrieval_probe" else None)
        stage_spans = [x for x in spans if x.name in ("node.synthesize", "node.verify")]
        perf["synthesis_ms"] = sum(x.duration_ms or 0 for x in stage_spans) if stage_spans else None
        synth_llm = [x for x in spans if x.name.startswith("llm.synthesize")]
        perf["synthesis_tokens"] = (sum((x.input_tokens or 0) + (x.output_tokens or 0) for x in synth_llm)
                                    if synth_llm and all(x.input_tokens is not None and x.output_tokens is not None
                                                         for x in synth_llm) else None)
        latency = (ex_row.finished_at - ex_row.started_at).total_seconds() * 1000 if ex_row.finished_at and ex_row.started_at \
            else (time.perf_counter() - t0) * 1000
        s.execute(insert(AutopilotCaseResult).values(
            id=new_id(), job_id=rt.job_id, candidate_id=candidate_id, case_key=case_key, partition=partition,
            rung=rung, replay_mode=mode, execution_id=ex_id, trace_id=ex_row.trace_id,
            execution_status=ex_row.status, passed=fields["passed"], correctness=fields["correctness"],
            failure_category=fields["failure_category"], metrics=fields["metrics"], latency_ms=latency,
            created_at=datetime.now(UTC)).on_conflict_do_nothing(
                index_elements=["candidate_id", "case_key", "partition"]))
        status, category = ex_row.status, ex_row.error_category
        result = existing_result(s, candidate_id, case_key, partition)
        assert result is not None
        out = outcome_from(result)
    rt.account(spans)
    rt.note_outcome(status, category)
    return out
