"""Autopilot job lifecycle: create (validated, idempotent) -> run (worker, batch lane) -> review."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.autopilot import policy as pol
from app.autopilot.runtime import BUDGET_LIMITS, DEFAULT_BUDGET, emit
from app.autopilot.search_space import DIMENSIONS
from app.core.config import get_settings
from app.core.ids import new_id, new_trace_id
from app.db.models import AutopilotJob, Execution, Job, Trace
from app.db.session import session_scope
from app.execution import jobs
from app.execution.ownership import ensure_owner
from app.execution.runtime import get_provider
from app.execution.service import ExecutionRequestError
from app.instrumentation.sinks import DbTraceSink
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind, TraceRecord, TraceStatus

log = logging.getLogger(__name__)

GOALS = {
    "fix_failure": "Fix the target failure without regressions",
    "improve_grounding": "Improve citation validity / grounding",
    "reduce_retrieval_misses": "Get the relevant evidence retrieved",
}


def _budget(raw: dict[str, Any] | None) -> dict[str, Any]:
    b = {**DEFAULT_BUDGET, **(raw or {})}
    unknown = set(b) - set(DEFAULT_BUDGET)
    if unknown:
        raise ExecutionRequestError(f"unknown budget keys {sorted(unknown)}")
    for k, (lo, hi) in BUDGET_LIMITS.items():
        if not isinstance(b[k], int) or not lo <= b[k] <= hi:
            raise ExecutionRequestError(f"budget.{k} must be an integer in [{lo}, {hi}]")
    rungs = b["rungs"]
    if not isinstance(rungs, list) or not 1 <= len(rungs) <= 4 or any(not isinstance(r, int) or not 1 <= r <= 30
                                                                         for r in rungs) or rungs != sorted(rungs):
        raise ExecutionRequestError("budget.rungs must be 1-4 increasing integers in [1, 30]")
    if b["max_concurrency"] != 1:
        raise ExecutionRequestError("max_concurrency must be 1 on local inference (one model generation at a time)")
    return b


def _policy(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if raw is None or isinstance(raw, str):
        name = raw or "balanced"
        if name not in pol.PRESETS:
            raise ExecutionRequestError(f"unknown policy preset {name!r}; available: {sorted(pol.PRESETS)}")
        return dict(pol.PRESETS[name])
    base = dict(pol.PRESETS[raw.get("name", "balanced")] if raw.get("name") in pol.PRESETS else pol.PRESETS["balanced"])
    unknown = set(raw) - set(base)
    if unknown:
        raise ExecutionRequestError(f"unknown policy keys {sorted(unknown)}")
    return {**base, **raw, "name": raw.get("name", "custom")}


def create_job(session: Session, trace_id: str, *, goal: str = "fix_failure", allowed_dimensions: list[str] | None = None,
               budget: dict[str, Any] | None = None, policy: str | dict[str, Any] | None = None, use_llm: bool = True,
               idempotency_key: str | None = None) -> tuple[AutopilotJob, bool]:
    from app.registry.service import get_active

    if idempotency_key:
        existing = session.scalar(select(AutopilotJob).where(AutopilotJob.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    if goal not in GOALS:
        raise ExecutionRequestError(f"goal must be one of {sorted(GOALS)}")
    dims = allowed_dimensions or list(DIMENSIONS)
    if not set(dims) <= set(DIMENSIONS):
        raise ExecutionRequestError(f"allowed_dimensions must be a subset of {list(DIMENSIONS)}")
    tr = session.get(Trace, trace_id)
    if tr is None:
        raise ExecutionRequestError("unknown trace", status_code=404)
    if tr.agent_id != "research_agent":
        raise ExecutionRequestError("Autopilot optimises agents with a declared search space and replay contract; "
                                    f"'{tr.agent_id}' has none", status_code=422)
    if tr.status == "RUNNING":
        raise ExecutionRequestError("trace is still running", status_code=409)
    ex = session.get(Execution, tr.execution_id) if tr.execution_id else None
    if ex is None:
        raise ExecutionRequestError("source execution missing", status_code=422)
    from research_agent.config import ResearchAgentConfig

    baseline = ResearchAgentConfig.model_validate(ex.config).model_dump(mode="json")
    if baseline.get("fault"):
        baseline["fault"] = None  # the injected fault is not part of the agent's configuration
    active = get_active(session, "research_agent")
    job = AutopilotJob(id=new_id(), agent_id="research_agent", status="PENDING", idempotency_key=idempotency_key,
                       source_trace_id=tr.id, source_execution_id=ex.id, goal=goal, allowed_dimensions=dims,
                       budget=_budget(budget), budget_used={}, policy=_policy(policy), baseline_config=baseline,
                       baseline_version_id=active[1].id if active else None, use_llm=use_llm)
    session.add(job)
    session.flush()
    jobs.enqueue(session, "autopilot", job.id)
    return job, True


def run_job(factory: sessionmaker[Session], job_id: str) -> str:
    from app.autopilot.optimizer import OPTIMIZER_ID, OPTIMIZER_VERSION, run_optimizer

    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        if job is None or job.status not in ("PENDING", "RUNNING"):
            return job.status if job else "MISSING"
        if job.cancel_requested_at is not None:
            job.status, job.stage, job.finished_at = "CANCELLED", "cancelled", datetime.now(UTC)
            return "CANCELLED"
        job.status, job.started_at = "RUNNING", job.started_at or datetime.now(UTC)
        trace_id = new_trace_id()
        job.optimizer_trace_id = trace_id
        budget, use_llm, source = dict(job.budget), job.use_llm, job.source_trace_id
    model = get_settings().default_model
    rec = TraceRecord(trace_id=trace_id, agent_id=OPTIMIZER_ID, agent_version=OPTIMIZER_VERSION,
                      name="Autopilot Optimizer", started_at=datetime.now(UTC), input_preview=f"optimize {source}",
                      model_provider="ollama", model_name=model, config={"budget": budget},
                      attributes={"autopilot_job_id": job_id, "source_trace_id": source})
    tracer = Tracer(rec, DbTraceSink(factory))
    emit(factory, job_id, "job", "info", "Optimizer started")
    error: Exception | None = None
    try:
        with tracer.span("agent.autopilot_optimizer", SpanKind.AGENT, input={"job_id": job_id}):
            run_optimizer(factory, job_id, tracer=tracer, provider=get_provider(), model=model, use_llm=use_llm,
                          budget=budget)
    except Exception as exc:
        error = exc
        log.exception("autopilot job failed", extra={"job_id": job_id})
    tracer.finish(TraceStatus.COMPLETED if error is None else TraceStatus.FAILED, error=error)
    with session_scope(factory) as s:
        ensure_owner(s)
        job = s.get(AutopilotJob, job_id)
        assert job is not None
        from app.autopilot.runtime import JobCancelled

        if isinstance(error, JobCancelled):
            job.status, job.stage, job.error_message = "CANCELLED", "cancelled", str(error)[:2000]
            job.decision = None
        elif error is not None:
            job.status, job.error_message = "FAILED", f"{type(error).__name__}: {error}"[:2000]
        job.finished_at = datetime.now(UTC)
        status = job.status
    emit(factory, job_id, "job", "warning" if status == "CANCELLED" else "error" if error else "info",
         "Optimizer cancelled; nothing promoted" if status == "CANCELLED" else
         f"Optimizer failed: {error}" if error else f"Optimizer finished: {status}")
    return status


def mark_job_interrupted(factory: sessionmaker[Session], job_id: str) -> None:
    with session_scope(factory) as s:
        job = s.get(AutopilotJob, job_id)
        if job is not None and job.status in ("PENDING", "RUNNING"):
            job.status, job.finished_at = "FAILED", datetime.now(UTC)
            job.error_message = "interrupted: worker stopped; resume to continue (completed evaluations are kept)"
    emit(factory, job_id, "job", "error", "Interrupted: the worker stopped during this job")


def resume_job(session: Session, job_id: str) -> AutopilotJob:
    job = session.get(AutopilotJob, job_id)
    if job is None:
        raise ExecutionRequestError("unknown Autopilot job", status_code=404)
    if job.status != "FAILED":
        raise ExecutionRequestError(f"only FAILED jobs can be resumed (status {job.status})", status_code=409)
    job.status, job.error_message, job.finished_at = "PENDING", None, None
    session.execute(update(Job).where(Job.kind == "autopilot", Job.ref_id == job_id)
                    .values(status="PENDING", worker_id=None, lease_expires_at=None))
    return job
