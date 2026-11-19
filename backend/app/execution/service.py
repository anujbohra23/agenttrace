"""Execution lifecycle: create (idempotent) -> PENDING -> RUNNING -> COMPLETED | FAILED | TIMED_OUT."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.errors import AgentTraceError, ErrorCategory, classify_exception
from app.core.ids import new_id, new_trace_id, stable_hash
from app.db.models import Execution, Trace
from app.db.session import session_scope
from app.execution import jobs
from app.execution.agents import AgentDefinition, get_agent
from app.execution.ownership import ensure_owner
from app.instrumentation.langgraph import ExecutionDeadlineError
from app.instrumentation.redaction import redact_text, to_preview
from app.instrumentation.sinks import DbTraceSink
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind, TraceRecord, TraceStatus

log = logging.getLogger(__name__)


class ExecutionRequestError(Exception):
    def __init__(self, message: str, status_code: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.details = details


def validate_request(agent_id: str, inp: dict[str, Any], config: dict[str, Any]) -> tuple[AgentDefinition, BaseModel, BaseModel]:
    agent = get_agent(agent_id)
    if agent is None:
        raise ExecutionRequestError(f"unknown agent {agent_id!r}", status_code=404)
    try:
        parsed_in = agent.input_model.model_validate(inp)
        parsed_cfg = agent.config_model.model_validate(config)
    except ValidationError as exc:
        raise ExecutionRequestError("invalid execution request", details=exc.errors(include_url=False)) from exc
    return agent, parsed_in, parsed_cfg


def create_execution(session: Session, agent_id: str, inp: dict[str, Any], config: dict[str, Any], *,
                     idempotency_key: str | None = None, eval_run_id: str | None = None,
                     eval_case_id: str | None = None, enqueue: bool = True,
                     config_version_id: str | None = None) -> tuple[Execution, bool]:
    """Create an execution. Returns (execution, created). Same idempotency key -> same execution."""
    agent, parsed_in, parsed_cfg = validate_request(agent_id, inp, config)
    cfg = parsed_cfg.model_dump(mode="json")
    in_json = parsed_in.model_dump(mode="json")
    if idempotency_key:
        existing = session.scalar(select(Execution).where(Execution.idempotency_key == idempotency_key))
        if existing is not None:
            # Normalise the stored config through the current schema: runs recorded before a config field
            # existed must still match an identical retry (new fields take their defaults).
            try:
                stored_cfg = agent.config_model.model_validate(existing.config).model_dump(mode="json")
            except ValidationError:
                stored_cfg = existing.config
            if existing.agent_id != agent_id or existing.input != in_json or stored_cfg != cfg:
                raise ExecutionRequestError("idempotency key reused with a different request", status_code=409)
            return existing, False
    ex = Execution(
        id=new_id(), agent_id=agent_id, agent_version=agent.version, idempotency_key=idempotency_key,
        status="PENDING", input=in_json, config=cfg, config_hash=stable_hash(cfg),
        eval_run_id=eval_run_id, eval_case_id=eval_case_id, synthetic_fault=cfg.get("fault"),
        config_version_id=config_version_id,
    )
    session.add(ex)
    session.flush()
    if enqueue:
        jobs.enqueue(session, "execution", ex.id)
    return ex, True


def _status_for(exc: BaseException) -> TraceStatus:
    return TraceStatus.TIMED_OUT if isinstance(exc, ExecutionDeadlineError) else TraceStatus.FAILED


def _checkpoint_saver(factory: sessionmaker[Session], execution_id: str, trace_id: str, agent_version: str,
                      corpus_hash: str):
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.db.models import ReplayCheckpoint

    def save(stage: str, state: dict[str, Any], upstream_hash: str) -> None:
        try:
            with session_scope(factory) as s:
                s.execute(pg_insert(ReplayCheckpoint).values(
                    id=new_id(), execution_id=execution_id, trace_id=trace_id, stage=stage,
                    agent_version=agent_version, corpus_hash=corpus_hash, upstream_config_hash=upstream_hash,
                    state=state).on_conflict_do_nothing(index_elements=["execution_id", "stage"]))
        except Exception:  # checkpoints are an optimisation; never fail the run because of them
            log.exception("checkpoint save failed", extra={"execution_id": execution_id})
    return save


def run_execution(factory: sessionmaker[Session], execution_id: str, *, experiment_id: str | None = None,
                  resume_state: dict[str, Any] | None = None, trace_attributes: dict[str, Any] | None = None) -> str:
    """Run a PENDING execution to completion. Safe to call twice: the second call is a no-op."""
    settings = get_settings()
    trace_id = new_trace_id()
    now = datetime.now(UTC)
    with session_scope(factory) as s:
        ensure_owner(s)
        claimed = s.execute(
            update(Execution).where(Execution.id == execution_id, Execution.status == "PENDING")
            .values(status="RUNNING", started_at=now, trace_id=trace_id).returning(Execution.id)
        ).first()
        if claimed is None:
            current = s.get(Execution, execution_id)
            log.info("execution not pending; skipping", extra={"execution_id": execution_id,
                                                                "status": current.status if current else None})
            return current.status if current else "MISSING"
        ex = s.get(Execution, execution_id)
        assert ex is not None
        agent_id, inp, cfg, eval_run_id, fault = ex.agent_id, dict(ex.input), dict(ex.config), ex.eval_run_id, ex.synthetic_fault

    agent = get_agent(agent_id)
    assert agent is not None
    config = agent.config_model.model_validate(cfg)
    provenance = agent.provenance(config) if agent.provenance else {}
    record = TraceRecord(
        trace_id=trace_id, agent_id=agent_id, agent_version=agent.version, name=f"{agent.name}",
        started_at=now, execution_id=execution_id, experiment_id=experiment_id, eval_run_id=eval_run_id,
        input_preview=to_preview(inp.get("question", inp), settings.max_preview_chars),
        model_provider="ollama" if agent.uses_llm else None, model_name=agent.model_name(config),
        config=cfg, synthetic_fault=fault,
        attributes={"provenance": provenance, "config_hash": stable_hash(cfg), **(trace_attributes or {})},
    )
    tracer = Tracer(record, DbTraceSink(factory), preview_limit=settings.max_preview_chars)
    from app.execution.context import ExecutionContext, current_execution

    ectx = ExecutionContext(
        execution_id=execution_id, trace_id=trace_id, resume_state=resume_state, provenance=provenance,
        save_checkpoint=(_checkpoint_saver(factory, execution_id, trace_id, provenance.get("agent_version", ""),
                                           provenance.get("corpus_hash", "")) if provenance else None))
    ctx_token = current_execution.set(ectx)
    log.info("execution started", extra={"execution_id": execution_id, "trace_id": trace_id, "agent": agent_id})
    output: dict[str, Any] | None = None
    error: BaseException | None = None
    try:
        with tracer.span(f"agent.{agent_id}", SpanKind.AGENT, input=inp,
                         attributes={"agent_version": agent.version, "config_hash": stable_hash(cfg),
                                     "synthetic_fault": fault, "provenance": provenance,
                                     "replay": (trace_attributes or {}).get("replay")}) as root:
            output = agent.runner(inp, config, tracer)
            root.set_output({k: output[k] for k in list(output)[:6]})
    except Exception as exc:  # recorded, classified and persisted; never reported as success
        error = exc
    finally:
        current_execution.reset(ctx_token)
    status = TraceStatus.COMPLETED if error is None else _status_for(error)
    category = classify_exception(error) if error is not None else None
    tracer.finish(status, error=error, category=category,
                  output=(output or {}).get("answer", output) if output else None)
    with session_scope(factory) as s:
        ensure_owner(s)  # a stale worker must not overwrite the outcome recorded by recovery or the current owner
        s.execute(update(Execution).where(Execution.id == execution_id).values(
            status=status.value, finished_at=datetime.now(UTC), output=output,
            error_category=category.value if category else None,
            error_message=redact_text(f"{type(error).__name__}: {error}")[:2000] if error else None,
        ))
    log.info("execution finished", extra={"execution_id": execution_id, "status": status.value,
                                           "error_category": category.value if category else None})
    return status.value


def mark_interrupted(factory: sessionmaker[Session], execution_id: str) -> None:
    """Called for executions whose worker died: record the interruption, keep partial spans."""
    from app.instrumentation.types import TraceRecord as TR
    from app.tracing import store

    with session_scope(factory) as s:
        ex = s.get(Execution, execution_id)
        if ex is None or ex.status not in ("PENDING", "RUNNING"):
            return
        ex.status = "FAILED"
        ex.error_category = ErrorCategory.INTERRUPTED.value
        ex.error_message = "Worker stopped while this execution was running; partial trace retained."
        ex.finished_at = datetime.now(UTC)
        if ex.trace_id:
            tr = s.get(Trace, ex.trace_id)
            if tr is not None and tr.status == "RUNNING":
                rec = TR(trace_id=tr.id, agent_id=tr.agent_id, agent_version=tr.agent_version, name=tr.name,
                         started_at=tr.started_at, execution_id=tr.execution_id, experiment_id=tr.experiment_id,
                         eval_run_id=tr.eval_run_id, status=TraceStatus.FAILED, ended_at=datetime.now(UTC),
                         input_preview=tr.input_preview, model_provider=tr.model_provider,
                         model_name=tr.model_name, config=tr.config, synthetic_fault=tr.synthetic_fault,
                         error_category=ErrorCategory.INTERRUPTED.value,
                         error_message=ex.error_message)
                store.finalize_trace(s, rec)


def is_agent_error(exc: BaseException) -> bool:
    return isinstance(exc, AgentTraceError)
