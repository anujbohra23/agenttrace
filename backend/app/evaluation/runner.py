"""Evaluation runs: execute every case of a frozen dataset through the real agent and score it.

Runs are resumable: results are keyed by (run, case), so if the worker stops mid-run the
already-scored cases are kept and a resumed run only executes the remaining ones.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.ids import new_id, stable_hash
from app.db.models import EvalCase, EvalDataset, EvalResult, EvalRun, Execution, Job, Span
from app.db.session import session_scope
from app.evaluation.aggregate import aggregate_results
from app.evaluation.evaluators import evaluate_case
from app.execution import jobs
from app.execution.agents import get_agent
from app.execution.ownership import ensure_owner
from app.execution.service import ExecutionRequestError, create_execution, run_execution

log = logging.getLogger(__name__)

MODE_AGENT = {"agent": "research_agent", "retrieval": "retrieval_probe"}
MAX_CASES_PER_RUN = 100
# Failures that describe the infrastructure, not the agent. They trip the circuit breaker and are
# re-run on resume instead of being kept as measurements.
INFRA_FAILURES = {"provider_timeout", "provider_connection", "provider_error", "rate_limited", "interrupted"}
CIRCUIT_BREAKER_THRESHOLD = 3


class ProviderCircuitOpen(Exception):
    pass


def validate_eval_config(mode: str, config: dict[str, Any]) -> dict[str, Any]:
    if mode not in MODE_AGENT:
        raise ExecutionRequestError(f"mode must be one of {sorted(MODE_AGENT)}")
    agent = get_agent(MODE_AGENT[mode])
    assert agent is not None
    try:
        return agent.config_model.model_validate(config).model_dump(mode="json")
    except ValidationError as exc:
        raise ExecutionRequestError("invalid evaluation config", details=exc.errors(include_url=False)) from exc


def create_eval_run(session: Session, *, dataset_id: str, mode: str, config: dict[str, Any], name: str | None = None,
                    case_keys: list[str] | None = None, experiment_id: str | None = None, arm: str | None = None,
                    idempotency_key: str | None = None, enqueue: bool = True) -> tuple[EvalRun, bool]:
    if idempotency_key:
        existing = session.scalar(select(EvalRun).where(EvalRun.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    ds = session.get(EvalDataset, dataset_id)
    if ds is None:
        raise ExecutionRequestError(f"unknown dataset {dataset_id!r}", status_code=404)
    cfg = validate_eval_config(mode, config)
    all_keys = set(session.scalars(select(EvalCase.case_key).where(EvalCase.dataset_id == dataset_id)))
    if case_keys:
        unknown = sorted(set(case_keys) - all_keys)
        if unknown:
            raise ExecutionRequestError(f"unknown case keys: {unknown[:5]}")
        total = len(set(case_keys))
    else:
        total = len(all_keys)
    if total > MAX_CASES_PER_RUN:
        raise ExecutionRequestError(f"evaluation batches are limited to {MAX_CASES_PER_RUN} cases")
    run = EvalRun(id=new_id(), dataset_id=dataset_id, name=name or f"{mode} · {cfg.get('retrieval_strategy')}",
                  mode=mode, config=cfg, config_hash=stable_hash(cfg),
                  case_keys=sorted(set(case_keys)) if case_keys else None, status="PENDING",
                  experiment_id=experiment_id, arm=arm, idempotency_key=idempotency_key, progress_total=total)
    session.add(run)
    session.flush()
    if enqueue:
        jobs.enqueue(session, "eval_run", run.id)
    return run, True


def _cases(session: Session, run: EvalRun) -> list[EvalCase]:
    q = select(EvalCase).where(EvalCase.dataset_id == run.dataset_id).order_by(EvalCase.case_key)
    cases = list(session.scalars(q))
    if run.case_keys:
        wanted = set(run.case_keys)
        cases = [c for c in cases if c.case_key in wanted]
    return cases


def run_eval_run(factory: sessionmaker[Session], run_id: str) -> str:
    with session_scope(factory) as s:
        run = s.get(EvalRun, run_id)
        if run is None:
            return "MISSING"
        if run.status not in ("PENDING", "RUNNING"):
            return run.status
        run.status = "RUNNING"
        run.started_at = run.started_at or datetime.now(UTC)
        mode, cfg, experiment_id = run.mode, dict(run.config), run.experiment_id
        case_ids = [(c.id, c.case_key, c.question) for c in _cases(s, run)]
        done = set(s.scalars(select(EvalResult.case_id).where(EvalResult.run_id == run_id)))
    agent_id = MODE_AGENT[mode]
    log.info("eval run started", extra={"run_id": run_id, "cases": len(case_ids), "already_done": len(done)})
    consecutive_infra = 0
    synthetic = bool(cfg.get("fault"))  # injected provider faults must not trip the breaker
    for case_id, case_key, question in case_ids:
        if case_id in done:
            continue
        with session_scope(factory) as s:
            # Reuse a finished execution for this case if a previous attempt completed it but was
            # interrupted before scoring; interrupted/failed attempts are re-run on resume.
            superseded = [r["previous_execution_id"] for r in (s.get(EvalRun, run_id).repairs or [])  # type: ignore[union-attr]
                          if r.get("previous_execution_id")]
            reuse = s.scalar(select(Execution.id).where(
                Execution.eval_run_id == run_id, Execution.eval_case_id == case_id,
                Execution.status == "COMPLETED", Execution.id.not_in(superseded or [""])))
            if reuse is None:
                ex, _ = create_execution(s, agent_id, {"question": question}, cfg, eval_run_id=run_id,
                                         eval_case_id=case_id, enqueue=False)
                ex_id = ex.id
            else:
                ex_id = reuse
        if reuse is None:
            run_execution(factory, ex_id, experiment_id=experiment_id)
        with session_scope(factory) as s:
            ensure_owner(s)
            ex_row = s.get(Execution, ex_id)
            case = s.get(EvalCase, case_id)
            assert ex_row is not None and case is not None
            ex = ex_row
            spans = list(s.scalars(select(Span).where(Span.trace_id == ex.trace_id)))
            fields = evaluate_case(case, ex, spans, mode)
            latency = ((ex.finished_at - ex.started_at).total_seconds() * 1000
                       if ex.finished_at and ex.started_at else None)
            s.execute(insert(EvalResult).values(
                id=new_id(), run_id=run_id, case_id=case_id, case_key=case_key, execution_id=ex.id,
                trace_id=ex.trace_id, execution_status=ex.status, latency_ms=latency, **fields,
            ).on_conflict_do_nothing(index_elements=["run_id", "case_id"]))
            s.execute(update(EvalRun).where(EvalRun.id == run_id)
                      .values(progress_done=EvalRun.progress_done + 1))
            infra = ex.status != "COMPLETED" and ex.error_category in INFRA_FAILURES
        consecutive_infra = consecutive_infra + 1 if infra else 0
        if consecutive_infra >= CIRCUIT_BREAKER_THRESHOLD and not synthetic:
            with session_scope(factory) as s:
                ensure_owner(s)
                run_row = s.get(EvalRun, run_id)
                assert run_row is not None
                run_row.status, run_row.finished_at = "FAILED", datetime.now(UTC)
                run_row.error_message = (f"stopped: {consecutive_infra} consecutive provider/infrastructure failures "
                                         f"({ex.error_category}); fix the provider and resume — infrastructure "
                                         "failures are re-run on resume")
            log.error("eval run circuit breaker opened", extra={"run_id": run_id})
            raise ProviderCircuitOpen(f"eval run {run_id} stopped after repeated provider failures")
    return finalize_eval_run(factory, run_id)


def finalize_eval_run(factory: sessionmaker[Session], run_id: str) -> str:
    with session_scope(factory) as s:
        ensure_owner(s)
        run = s.get(EvalRun, run_id)
        assert run is not None
        results = list(s.scalars(select(EvalResult).where(EvalResult.run_id == run_id)))
        run.aggregate = aggregate_results(results, run.mode)
        run.progress_done = len(results)
        run.status = "COMPLETED" if len(results) == run.progress_total else "FAILED"
        if run.status == "FAILED":
            run.error_message = f"only {len(results)} of {run.progress_total} cases were evaluated"
        run.finished_at = datetime.now(UTC)
        export_run(run, results)
        return run.status


def export_run(run: EvalRun, results: list[EvalResult]) -> None:
    """Write the measured results to evals/results/ so benchmarks are reviewable in Git."""
    try:
        d = get_settings().results_dir
        d.mkdir(parents=True, exist_ok=True)
        payload = {"run_id": run.id, "name": run.name, "mode": run.mode, "config": run.config,
                   "config_hash": run.config_hash, "dataset_id": run.dataset_id, "status": run.status,
                   "experiment_id": run.experiment_id, "arm": run.arm,
                   "started_at": run.started_at, "finished_at": run.finished_at, "aggregate": run.aggregate,
                   "cases": [{"case_key": r.case_key, "passed": r.passed, "correctness": r.correctness,
                              "failure_category": r.failure_category, "trace_id": r.trace_id,
                              "latency_ms": r.latency_ms, "retrieval": (r.metrics or {}).get("retrieval")}
                             for r in sorted(results, key=lambda r: r.case_key)]}
        (d / f"{run.started_at:%Y%m%dT%H%M%S}_{run.mode}_{run.id[:8]}.json").write_text(
            json.dumps(payload, indent=1, default=str))
    except Exception:
        log.exception("failed to export eval run results", extra={"run_id": run.id})


def mark_eval_interrupted(factory: sessionmaker[Session], run_id: str) -> None:
    with session_scope(factory) as s:
        run = s.get(EvalRun, run_id)
        if run is None or run.status not in ("PENDING", "RUNNING"):
            return
        run.status = "FAILED"
        run.error_message = (f"interrupted after {run.progress_done}/{run.progress_total} cases; "
                             "completed case results are kept — resume to finish")
        run.finished_at = datetime.now(UTC)
    from app.execution.service import mark_interrupted

    with session_scope(factory) as s:
        ids = list(s.scalars(select(Execution.id).where(Execution.eval_run_id == run_id,
                                                        Execution.status.in_(["PENDING", "RUNNING"]))))
    for ex_id in ids:
        mark_interrupted(factory, ex_id)


def resume_eval_run(session: Session, run_id: str) -> EvalRun:
    run = session.get(EvalRun, run_id)
    if run is None:
        raise ExecutionRequestError("unknown evaluation run", status_code=404)
    if not can_resume(session, run):
        raise ExecutionRequestError(
            f"nothing to resume: run is {run.status} without infrastructure failures", status_code=409)
    reset_for_resume(session, run)
    session.execute(update(Job).where(Job.kind == "eval_run", Job.ref_id == run_id)
                    .values(status="PENDING", worker_id=None, lease_expires_at=None))
    return run


def reset_for_resume(session: Session, run: EvalRun) -> int:
    """Prepare a FAILED run for resumption. Results caused by infrastructure failures are deleted so
    those cases run again; genuine agent outcomes (including agent failures) are kept."""
    from sqlalchemy import delete

    deleted = session.execute(
        delete(EvalResult).where(EvalResult.run_id == run.id, EvalResult.execution_status != "COMPLETED",
                                 EvalResult.failure_category.in_(INFRA_FAILURES))
        .returning(EvalResult.id)).all()
    remaining = session.scalar(select(func.count()).select_from(EvalResult).where(EvalResult.run_id == run.id)) or 0
    run.status, run.error_message, run.finished_at, run.progress_done = "PENDING", None, None, remaining
    return len(deleted)


def infra_failure_count(session: Session, run_id: str) -> int:
    return session.scalar(select(func.count()).select_from(EvalResult).where(
        EvalResult.run_id == run_id, EvalResult.execution_status != "COMPLETED",
        EvalResult.failure_category.in_(INFRA_FAILURES))) or 0


def can_resume(session: Session, run: EvalRun) -> bool:
    """FAILED runs can always resume; finished runs only to retry infrastructure failures."""
    return run.status == "FAILED" or (run.status == "COMPLETED" and infra_failure_count(session, run.id) > 0)


REPAIR_REASONS = {
    "infrastructure_failure": "execution failed for an infrastructure reason (provider/worker), not an agent outcome",
    "resource_contention": "measured while the host was resource-starved; latency not representative",
}


def repair_cases(session: Session, run: EvalRun, case_keys: list[str], reason: str) -> list[dict[str, Any]]:
    """Mark specific cases of a finished run for re-execution.

    The previous result row is removed from the run (so aggregates use the new measurement) but the
    previous execution and its trace are kept, and the repair is recorded on the run with the
    previous outcome/latency, so repaired measurements stay distinguishable from originals.
    """
    if reason not in REPAIR_REASONS:
        raise ExecutionRequestError(f"reason must be one of {sorted(REPAIR_REASONS)}")
    if run.status in ("PENDING", "RUNNING"):
        raise ExecutionRequestError("run is still in progress", status_code=409)
    rows = {r.case_key: r for r in session.scalars(select(EvalResult).where(
        EvalResult.run_id == run.id, EvalResult.case_key.in_(case_keys)))}
    missing = sorted(set(case_keys) - set(rows))
    if missing:
        raise ExecutionRequestError(f"no results for case keys {missing}")
    if reason == "infrastructure_failure":
        not_infra = [k for k, r in rows.items() if r.execution_status == "COMPLETED"]
        if not_infra:
            raise ExecutionRequestError(f"cases {not_infra} completed; they are not infrastructure failures")
    now = datetime.now(UTC).isoformat()
    log_entries = []
    for k, r in rows.items():
        log_entries.append({
            "case_key": k, "reason": reason, "at": now, "previous_execution_id": r.execution_id,
            "previous_trace_id": r.trace_id, "previous_execution_status": r.execution_status,
            "previous_passed": r.passed, "previous_correctness": r.correctness,
            "previous_failure_category": r.failure_category, "previous_latency_ms": r.latency_ms,
        })
        session.delete(r)
    session.flush()
    run.repairs = [*(run.repairs or []), *log_entries]
    remaining = session.scalar(select(func.count()).select_from(EvalResult).where(EvalResult.run_id == run.id)) or 0
    run.status, run.error_message, run.finished_at, run.progress_done = "PENDING", None, None, remaining
    return log_entries
