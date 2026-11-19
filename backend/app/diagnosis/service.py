"""Diagnosis lifecycle (request -> PENDING -> RUNNING -> COMPLETED | FAILED)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.errors import classify_exception
from app.core.ids import new_id, new_trace_id
from app.db.models import Diagnosis, Trace
from app.db.session import session_scope
from app.diagnosis.investigator import INVESTIGATOR_ID, INVESTIGATOR_VERSION, InvestigatorConfig, investigate
from app.execution import jobs
from app.execution.ownership import ensure_owner
from app.execution.runtime import get_provider
from app.execution.service import ExecutionRequestError
from app.instrumentation.sinks import DbTraceSink
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind, TraceRecord, TraceStatus

log = logging.getLogger(__name__)


def create_diagnosis(session: Session, trace_id: str, *, use_llm: bool = True, model: str | None = None,
                     idempotency_key: str | None = None) -> tuple[Diagnosis, bool]:
    if idempotency_key:
        existing = session.scalar(select(Diagnosis).where(Diagnosis.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    tr = session.get(Trace, trace_id)
    if tr is None:
        raise ExecutionRequestError("unknown trace", status_code=404)
    if tr.status == "RUNNING":
        raise ExecutionRequestError("trace is still running; diagnose it after it finishes", status_code=409)
    if tr.agent_id == INVESTIGATOR_ID:
        raise ExecutionRequestError("investigator traces cannot be diagnosed", status_code=422)
    d = Diagnosis(id=new_id(), target_trace_id=trace_id, status="PENDING", idempotency_key=idempotency_key,
                  use_llm=use_llm, model_name=model or get_settings().default_model)
    session.add(d)
    session.flush()
    jobs.enqueue(session, "diagnosis", d.id)
    return d, True


def run_diagnosis(factory: sessionmaker[Session], diagnosis_id: str) -> str:
    with session_scope(factory) as s:
        d = s.get(Diagnosis, diagnosis_id)
        if d is None or d.status != "PENDING":
            return d.status if d else "MISSING"
        d.status, d.started_at = "RUNNING", datetime.now(UTC)
        target, use_llm, model = d.target_trace_id, d.use_llm, d.model_name or get_settings().default_model
        inv_trace_id = new_trace_id()
        d.investigator_trace_id = inv_trace_id
    config = InvestigatorConfig(model=model, use_llm=use_llm)
    rec = TraceRecord(trace_id=inv_trace_id, agent_id=INVESTIGATOR_ID, agent_version=INVESTIGATOR_VERSION,
                      name="Failure Investigator", started_at=datetime.now(UTC), input_preview=f"diagnose {target}",
                      model_provider="ollama", model_name=model, config=config.model_dump(),
                      attributes={"target_trace_id": target})
    tracer = Tracer(rec, DbTraceSink(factory))
    report, error = None, None
    try:
        with tracer.span("agent.failure_investigator", SpanKind.AGENT, input={"target_trace_id": target}):
            report = investigate(factory, target, config, tracer=tracer, provider=get_provider())
    except Exception as exc:
        error = exc
        log.exception("diagnosis failed", extra={"diagnosis_id": diagnosis_id})
    tracer.finish(TraceStatus.COMPLETED if error is None else TraceStatus.FAILED, error=error,
                  output=(report or {}).get("summary"))
    with session_scope(factory) as s:
        ensure_owner(s)
        d = s.get(Diagnosis, diagnosis_id)
        assert d is not None
        d.report = report
        d.status = "COMPLETED" if error is None else "FAILED"
        d.error_message = None if error is None else f"{classify_exception(error).value}: {error}"[:2000]
        d.finished_at = datetime.now(UTC)
        return d.status


def mark_diagnosis_interrupted(factory: sessionmaker[Session], diagnosis_id: str) -> None:
    with session_scope(factory) as s:
        d = s.get(Diagnosis, diagnosis_id)
        if d is not None and d.status in ("PENDING", "RUNNING"):
            d.status, d.finished_at = "FAILED", datetime.now(UTC)
            d.error_message = "interrupted: worker stopped during diagnosis"
