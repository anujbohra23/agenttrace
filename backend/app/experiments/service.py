"""Experiment lifecycle: baseline + candidate evaluation runs on one frozen dataset, then compare."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.ids import new_id
from app.db.models import EvalDataset, EvalResult, EvalRun, Experiment
from app.db.session import session_scope
from app.evaluation.runner import can_resume, create_eval_run, reset_for_resume, run_eval_run, validate_eval_config
from app.execution import jobs
from app.execution.ownership import ensure_owner
from app.execution.service import ExecutionRequestError
from app.experiments.compare import compare_runs

log = logging.getLogger(__name__)


def create_experiment(session: Session, *, name: str, dataset_id: str, mode: str,
                      baseline_config: dict[str, Any], candidate_config: dict[str, Any],
                      baseline_label: str = "baseline", candidate_label: str = "candidate",
                      description: str | None = None, case_keys: list[str] | None = None,
                      idempotency_key: str | None = None) -> tuple[Experiment, bool]:
    if idempotency_key:
        existing = session.scalar(select(Experiment).where(Experiment.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    if session.get(EvalDataset, dataset_id) is None:
        raise ExecutionRequestError(f"unknown dataset {dataset_id!r}", status_code=404)
    b = validate_eval_config(mode, baseline_config)
    c = validate_eval_config(mode, candidate_config)
    if b == c:
        raise ExecutionRequestError("baseline and candidate configurations are identical")
    exp = Experiment(id=new_id(), name=name, description=description, dataset_id=dataset_id, mode=mode,
                     baseline_config=b, candidate_config=c, baseline_label=baseline_label,
                     candidate_label=candidate_label, case_keys=case_keys, status="PENDING",
                     idempotency_key=idempotency_key)
    session.add(exp)
    session.flush()
    jobs.enqueue(session, "experiment", exp.id)
    return exp, True


def run_experiment(factory: sessionmaker[Session], experiment_id: str) -> str:
    with session_scope(factory) as s:
        exp = s.get(Experiment, experiment_id)
        if exp is None or exp.status not in ("PENDING", "RUNNING"):
            return exp.status if exp else "MISSING"
        exp.status, exp.started_at = "RUNNING", datetime.now(UTC)
        run_ids = {}
        for arm, cfg, label, existing in (("baseline", exp.baseline_config, exp.baseline_label, exp.baseline_run_id),
                                          ("candidate", exp.candidate_config, exp.candidate_label,
                                           exp.candidate_run_id)):
            if existing:
                run_ids[arm] = existing
                continue
            run, _ = create_eval_run(s, dataset_id=exp.dataset_id, mode=exp.mode, config=cfg,
                                     name=f"{exp.name} · {label}", case_keys=exp.case_keys,
                                     experiment_id=exp.id, arm=arm, enqueue=False)
            run_ids[arm] = run.id
        exp.baseline_run_id, exp.candidate_run_id = run_ids["baseline"], run_ids["candidate"]
    from app.evaluation.runner import ProviderCircuitOpen

    try:
        for arm in ("baseline", "candidate"):
            run_eval_run(factory, run_ids[arm])
    except ProviderCircuitOpen as exc:
        finalize_experiment(factory, experiment_id)
        with session_scope(factory) as s:
            ensure_owner(s)
            exp = s.get(Experiment, experiment_id)
            assert exp is not None
            exp.error_message = f"{exc}; resume after fixing the provider (already-scored cases are kept)"
        return "FAILED"
    return finalize_experiment(factory, experiment_id)


def finalize_experiment(factory: sessionmaker[Session], experiment_id: str) -> str:
    with session_scope(factory) as s:
        ensure_owner(s)
        exp = s.get(Experiment, experiment_id)
        assert exp is not None
        b_run = s.get(EvalRun, exp.baseline_run_id) if exp.baseline_run_id else None
        c_run = s.get(EvalRun, exp.candidate_run_id) if exp.candidate_run_id else None
        b_res = list(s.scalars(select(EvalResult).where(EvalResult.run_id == exp.baseline_run_id)))
        c_res = list(s.scalars(select(EvalResult).where(EvalResult.run_id == exp.candidate_run_id)))
        cmp = compare_runs(b_res, c_res, exp.mode,
                           baseline_complete=bool(b_run and b_run.status == "COMPLETED"),
                           candidate_complete=bool(c_run and c_run.status == "COMPLETED"))
        cmp["repairs"] = {"baseline": (b_run.repairs or []) if b_run else [],
                          "candidate": (c_run.repairs or []) if c_run else []}
        cmp["baseline_aggregate"] = b_run.aggregate if b_run else None
        cmp["candidate_aggregate"] = c_run.aggregate if c_run else None
        exp.comparison = cmp
        exp.status = "COMPLETED" if cmp["complete"] else "FAILED"
        if not cmp["complete"]:
            exp.error_message = "one or both evaluation runs did not complete; comparison is partial"
        exp.finished_at = datetime.now(UTC)
        return exp.status


def mark_experiment_interrupted(factory: sessionmaker[Session], experiment_id: str) -> None:
    from app.evaluation.runner import mark_eval_interrupted

    with session_scope(factory) as s:
        exp = s.get(Experiment, experiment_id)
        if exp is None or exp.status not in ("PENDING", "RUNNING"):
            return
        exp.status, exp.finished_at = "FAILED", datetime.now(UTC)
        exp.error_message = "interrupted: worker stopped while the experiment was running"
        runs = [r for r in (exp.baseline_run_id, exp.candidate_run_id) if r]
    for r in runs:
        mark_eval_interrupted(factory, r)


def resume_experiment(session: Session, experiment_id: str) -> Experiment:
    """Re-queue a FAILED (e.g. interrupted) experiment. Already-scored cases are kept: each child
    eval run skips cases that have results, so only the remaining work is executed."""
    from sqlalchemy import update

    from app.db.models import Job

    exp = session.get(Experiment, experiment_id)
    if exp is None:
        raise ExecutionRequestError("unknown experiment", status_code=404)
    runs = [r for r in (session.get(EvalRun, i) if i else None for i in (exp.baseline_run_id, exp.candidate_run_id)) if r]
    resumable = [r for r in runs if can_resume(session, r)]
    if exp.status not in ("FAILED", "COMPLETED") or (exp.status == "COMPLETED" and not resumable):
        raise ExecutionRequestError(
            f"nothing to resume: experiment is {exp.status} without infrastructure failures", status_code=409)
    for run in resumable:
        reset_for_resume(session, run)
    exp.status, exp.error_message, exp.finished_at, exp.comparison = "PENDING", None, None, None
    session.execute(update(Job).where(Job.kind == "experiment", Job.ref_id == experiment_id)
                    .values(status="PENDING", worker_id=None, lease_expires_at=None))
    return exp


def repair_experiment_cases(session: Session, experiment_id: str, arm: str, case_keys: list[str],
                            reason: str) -> list[dict[str, Any]]:
    """Re-run specific cases of one arm (see evaluation.runner.repair_cases) and re-compare."""
    from sqlalchemy import update

    from app.db.models import Job
    from app.evaluation.runner import repair_cases

    exp = session.get(Experiment, experiment_id)
    if exp is None:
        raise ExecutionRequestError("unknown experiment", status_code=404)
    if exp.status in ("PENDING", "RUNNING"):
        raise ExecutionRequestError("experiment is still running", status_code=409)
    run_id = {"baseline": exp.baseline_run_id, "candidate": exp.candidate_run_id}.get(arm)
    run = session.get(EvalRun, run_id) if run_id else None
    if run is None:
        raise ExecutionRequestError("arm must be 'baseline' or 'candidate' with an existing run")
    entries = repair_cases(session, run, case_keys, reason)
    exp.status, exp.error_message, exp.finished_at = "PENDING", None, None
    session.execute(update(Job).where(Job.kind == "experiment", Job.ref_id == experiment_id)
                    .values(status="PENDING", worker_id=None, lease_expires_at=None))
    return entries
