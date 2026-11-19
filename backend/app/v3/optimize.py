"""Shared optimization core: grid strategy (refund agent, finance workflow).

Search (bounded, deterministic): every single-knob change from the baseline, successive halving on the
optimization partition, greedy accumulation, then pairwise combinations of non-harmful changes. The holdout
is never used for selection: only the baseline and the single finalist run on it, paired by case. The
finalist then goes through the fail-closed release gates (``app/optimization/release.py``); only an
ELIGIBLE candidate is registered as a version awaiting human approval.

Durability: jobs run on the existing PostgreSQL queue (kind ``v3_optimize``, batch lane). Every (candidate,
case) result is persisted as soon as it is measured; because the search is deterministic, a job resumed
after a crash replays the same decisions and reuses every persisted result instead of re-running it. Each
case run uses a fresh disposable sandbox, so re-running an interrupted case can never repeat a side effect.
Cancellation and budgets (candidates, case runs, wall clock) are checked before every case run.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.autopilot.selection import CaseOutcome, halving_keep, paired_summary
from app.core.ids import new_id, stable_hash
from app.db.models import AutopilotCandidate, AutopilotCaseResult, AutopilotEvent, AutopilotJob, Job, Trace
from app.db.session import session_scope
from app.execution.ownership import ensure_owner
from app.v3 import configs

log = logging.getLogger(__name__)
QUEUE_KIND = "v3_optimize"
GOAL = "v3_reliability"
DEFAULT_BUDGET = {"max_candidates": 40, "max_case_runs": 500, "max_wall_clock_s": 900}
BUDGET_LIMITS = {"max_candidates": (1, 60), "max_case_runs": (10, 2000), "max_wall_clock_s": (30, 3600)}


@dataclass
class Outcome:
    case_key: str
    completed: bool
    passed: bool | None
    metrics: dict[str, Any]
    trace_id: str | None


@dataclass(frozen=True)
class OptimizerSpec:
    agent_id: str
    knobs: dict[str, tuple[Any, ...]]  # allow-listed values per knob (protected settings are never listed)
    optimization: tuple[str, ...]
    holdout: tuple[str, ...]
    run: Callable[..., Outcome]  # (factory, case_key, config, *, job_id) -> Outcome (sandbox only)
    dataset: str = ""


_SPECS: dict[str, OptimizerSpec] = {}


def install(spec: OptimizerSpec) -> None:
    _SPECS[spec.agent_id] = spec


def get_spec(agent_id: str) -> OptimizerSpec | None:
    return _SPECS.get(agent_id)


class OptimizeUnavailable(Exception):
    pass


class ActiveJobExists(Exception):
    def __init__(self, job_id: str) -> None:
        super().__init__(f"an optimization job for this agent is already queued or running ({job_id})")
        self.job_id = job_id


class _Cancelled(Exception):
    pass


class _BudgetExhausted(Exception):
    pass


def _event(factory: Any, job_id: str, stage: str, kind: str, message: str, data: dict[str, Any] | None = None) -> None:
    with session_scope(factory) as s:
        s.add(AutopilotEvent(job_id=job_id, stage=stage, kind=kind, message=message, data=data or {}))
        if kind == "stage_started":
            j = s.get(AutopilotJob, job_id)
            if j is not None:
                j.stage = stage


def _co(o: Outcome) -> CaseOutcome:
    return CaseOutcome(case_key=o.case_key, completed=o.completed, passed=o.passed, citation_validity=None,
                       latency_ms=o.metrics.get("latency_ms"), tokens=None, trace_id=o.trace_id)


def _budget(raw: dict[str, Any] | None) -> dict[str, Any]:
    b = {**DEFAULT_BUDGET, **(raw or {})}
    for k, (lo, hi) in BUDGET_LIMITS.items():
        b[k] = int(min(max(int(b[k]), lo), hi))
    return {k: b[k] for k in DEFAULT_BUDGET}


# ---- submission --------------------------------------------------------------------------------------


def submit_job(s: Session, agent_id: str, *, source_trace_id: str, owner: str, idempotency_key: str | None = None,
               budget: dict[str, Any] | None = None) -> tuple[AutopilotJob, bool]:
    """Queue a job. Returns (job, created). Same idempotency key -> the original job. At most one queued or
    running job per agent (enforced by a partial unique index; raises ActiveJobExists)."""
    from app.registry.service import ensure_baseline, get_active
    from app.v3.adapters_install import install_all

    install_all()
    spec, cspec = get_spec(agent_id), configs.get(agent_id)
    if spec is None or cspec is None:
        raise OptimizeUnavailable(f"no trusted optimizer adapter for {agent_id}")
    if idempotency_key:
        prior = s.scalar(select(AutopilotJob).where(AutopilotJob.idempotency_key == idempotency_key))
        if prior is not None:
            if prior.agent_id != agent_id or prior.source_trace_id != source_trace_id:
                raise ValueError("idempotency key was already used for a different request")
            return prior, False
    if s.get(Trace, source_trace_id) is None:
        raise LookupError("source trace not found")
    active = s.scalar(select(AutopilotJob).where(AutopilotJob.agent_id == agent_id, AutopilotJob.goal == GOAL,
                                                 AutopilotJob.status.in_(["PENDING", "RUNNING"])))
    if active is not None:
        raise ActiveJobExists(active.id)
    ensure_baseline(s, agent_id)
    act = get_active(s, agent_id)
    assert act is not None
    job = AutopilotJob(id=new_id(), agent_id=agent_id, status="PENDING", stage="queued", source_trace_id=source_trace_id,
                       goal=GOAL, allowed_dimensions=sorted(spec.knobs), use_llm=False, budget=_budget(budget),
                       policy={"decision": "paired holdout + fail-closed release gates", "dataset": spec.dataset},
                       baseline_config=dict(act[1].config), baseline_version_id=act[1].id, owner=owner,
                       idempotency_key=idempotency_key, progress={"case_runs": 0})
    try:
        with s.begin_nested():
            s.add(job)
            s.flush()
    except IntegrityError as exc:  # lost a race with a concurrent submission
        active = s.scalar(select(AutopilotJob).where(AutopilotJob.agent_id == agent_id, AutopilotJob.goal == GOAL,
                                                     AutopilotJob.status.in_(["PENDING", "RUNNING"])))
        raise ActiveJobExists(active.id if active else "unknown") from exc
    from app.execution import jobs as queue

    queue.enqueue(s, QUEUE_KIND, job.id)
    s.add(AutopilotEvent(job_id=job.id, stage="queued", kind="info", message=f"queued by {owner}", data={"budget": job.budget}))
    return job, True


def request_cancel(s: Session, job_id: str, *, actor: str, may_override_owner: bool) -> AutopilotJob:
    j = s.scalar(select(AutopilotJob).where(AutopilotJob.id == job_id).with_for_update())
    if j is None:
        raise LookupError("job not found")
    if j.owner and j.owner != actor and not may_override_owner:
        raise PermissionError("only the job owner (or an approver) can cancel this job")
    if j.status not in ("PENDING", "RUNNING"):
        raise ValueError(f"job is {j.status}; only queued or running jobs can be cancelled")
    j.cancel_requested_at, j.cancel_requested_by = datetime.now(UTC), actor
    if j.status == "PENDING":  # never started: cancel immediately and retire the queue entry
        j.status, j.stage, j.finished_at = "CANCELLED", "cancelled", datetime.now(UTC)
        # any strategy's queue entry (v3_optimize or V2 autopilot) is retired
        s.execute(update(Job).where(Job.kind.in_([QUEUE_KIND, "autopilot"]), Job.ref_id == job_id, Job.status == "PENDING")
                  .values(status="DONE", error_message="cancelled before start"))
    s.add(AutopilotEvent(job_id=job_id, stage="cancel", kind="warning", message=f"cancellation requested by {actor}"))
    return j


# ---- execution ---------------------------------------------------------------------------------------


class _Search:
    """Candidate/result store backed by the database, so a resumed job reuses everything already measured."""

    def __init__(self, factory: Any, job_id: str, spec: OptimizerSpec, model: Any, budget: dict[str, Any],
                 started: datetime) -> None:
        self.f, self.job_id, self.spec, self.model, self.budget, self.started = factory, job_id, spec, model, budget, started
        self.cands: dict[str, dict[str, Any]] = {}  # config hash -> {id, config, diff, role, name, results}
        self.case_runs = 0
        self.reused = 0
        with session_scope(factory) as s:
            for c in s.scalars(select(AutopilotCandidate).where(AutopilotCandidate.job_id == job_id,
                                                               AutopilotCandidate.status != "invalid")):
                self.cands[c.config_hash] = {"id": c.id, "config": c.config, "diff": c.diff, "role": c.role,
                                             "name": c.name, "results": {}}
            by_id = {c["id"]: c for c in self.cands.values()}
            for r in s.scalars(select(AutopilotCaseResult).where(AutopilotCaseResult.job_id == job_id)):
                if r.candidate_id in by_id:
                    by_id[r.candidate_id]["results"][(r.partition, r.case_key)] = Outcome(
                        r.case_key, r.execution_status == "COMPLETED", r.passed, dict(r.metrics or {}), r.trace_id)
                    self.case_runs += 1

    def _checkpoint(self) -> None:
        with session_scope(self.f) as s:
            ensure_owner(s)  # cooperative stop point before every case run
            j = s.get(AutopilotJob, self.job_id)
            if j is not None and j.cancel_requested_at is not None:
                raise _Cancelled()
            if j is not None:
                j.progress = {"case_runs": self.case_runs, "max_case_runs": self.budget["max_case_runs"],
                              "candidates": sum(1 for c in self.cands.values() if c["role"] == "candidate"),
                              "max_candidates": self.budget["max_candidates"], "reused_results": self.reused,
                              "updated_at": datetime.now(UTC).isoformat()}
        if self.case_runs >= self.budget["max_case_runs"]:
            raise _BudgetExhausted(f"case-run budget ({self.budget['max_case_runs']}) exhausted")
        if (datetime.now(UTC) - self.started).total_seconds() > self.budget["max_wall_clock_s"]:
            raise _BudgetExhausted(f"wall-clock budget ({self.budget['max_wall_clock_s']} s) exhausted")

    def evaluate(self, name: str, role: str, config: dict[str, Any], diff: dict[str, Any], partition: str,
                 keys: tuple[str, ...], rung: int) -> dict[str, Outcome] | None:
        try:
            cfg = self.model.model_validate(config).model_dump(mode="json")
        except ValidationError as exc:
            with session_scope(self.f) as s:
                s.execute(insert(AutopilotCandidate).values(
                    id=new_id(), job_id=self.job_id, name=name, role=role, config=config, config_hash=stable_hash(config),
                    diff=diff, status="invalid", validation_errors=exc.errors(include_url=False)[:5],
                    scores={}, created_at=datetime.now(UTC)).on_conflict_do_nothing())
            return None
        h = stable_hash(cfg)
        c = self.cands.get(h)
        if c is None:
            if role == "candidate" and sum(1 for x in self.cands.values() if x["role"] == "candidate") >= self.budget["max_candidates"]:
                return None
            c = {"id": new_id(), "config": cfg, "diff": diff, "role": role, "name": name, "results": {}}
            with session_scope(self.f) as s:
                s.execute(insert(AutopilotCandidate).values(
                    id=c["id"], job_id=self.job_id, name=name, role=role, config=cfg, config_hash=h, diff=diff,
                    status="evaluating", scores={}, validation_errors=[], created_at=datetime.now(UTC))
                    .on_conflict_do_nothing(index_elements=["job_id", "config_hash"]))
                c["id"] = s.scalar(select(AutopilotCandidate.id).where(AutopilotCandidate.job_id == self.job_id,
                                                                       AutopilotCandidate.config_hash == h))
            self.cands[h] = c
        out: dict[str, Outcome] = {}
        for k in keys:
            if (partition, k) in c["results"]:
                out[k] = c["results"][(partition, k)]
                self.reused += 1
                continue
            self._checkpoint()
            o = self.spec.run(self.f, k, cfg, job_id=self.job_id)
            with session_scope(self.f) as s:
                ensure_owner(s, honour_cancel=False)  # a measured result is kept while we still own the job
                s.execute(insert(AutopilotCaseResult).values(
                    id=new_id(), job_id=self.job_id, candidate_id=c["id"], case_key=k, partition=partition, rung=rung,
                    replay_mode="sandbox_full", trace_id=o.trace_id, execution_status="COMPLETED" if o.completed else "FAILED",
                    passed=o.passed, metrics=o.metrics, latency_ms=o.metrics.get("latency_ms"), created_at=datetime.now(UTC))
                    .on_conflict_do_nothing(index_elements=["candidate_id", "case_key", "partition"]))
            c["results"][(partition, k)] = o
            self.case_runs += 1
            out[k] = o
        return out


def _passes(r: dict[str, Outcome]) -> int:
    return sum(1 for o in r.values() if o.passed)


def run_job(factory: Any, job_id: str) -> str:
    """Queue handler. Safe to call again for the same job (resume): persisted results are reused."""
    from app.v3.adapters_install import install_all

    install_all()
    with session_scope(factory) as s:
        j = s.scalar(select(AutopilotJob).where(AutopilotJob.id == job_id).with_for_update())
        if j is None or j.status not in ("PENDING", "RUNNING"):
            return j.status if j else "MISSING"
        if j.cancel_requested_at is not None:
            j.status, j.stage, j.finished_at = "CANCELLED", "cancelled", datetime.now(UTC)
            return "CANCELLED"
        resumed = j.status == "RUNNING" or bool(j.started_at)
        j.status, j.started_at = "RUNNING", j.started_at or datetime.now(UTC)
        agent_id, base, base_vid, budget, started = (j.agent_id, dict(j.baseline_config), j.baseline_version_id,
                                                     dict(j.budget), j.started_at)
        owner = j.owner or "local-user"
    spec, cspec = get_spec(agent_id), configs.get(agent_id)
    if spec is None or cspec is None:
        return _finish_failed(factory, job_id, f"no trusted optimizer adapter for {agent_id}")
    srch = _Search(factory, job_id, spec, cspec.model, {**DEFAULT_BUDGET, **budget}, started)
    _event(factory, job_id, "job", "info", ("resumed: reusing " if resumed else "started: ") +
           f"{srch.case_runs} persisted case result(s)")
    try:
        decision = _run(factory, job_id, spec, srch, base, base_vid, owner)
    except _Cancelled:
        with session_scope(factory) as s:
            ensure_owner(s)
            j = s.get(AutopilotJob, job_id)
            assert j is not None
            j.status, j.stage, j.finished_at = "CANCELLED", "cancelled", datetime.now(UTC)
            j.recommendation = {"decision": None, "reasons": ["cancelled"], "progress": j.progress}
        _event(factory, job_id, "job", "warning", f"cancelled after {srch.case_runs} case run(s); nothing promoted")
        return "CANCELLED"
    except Exception as exc:  # recorded on the job; the queue entry is completed normally
        log.exception("v3 optimizer job failed", extra={"job_id": job_id})
        return _finish_failed(factory, job_id, f"{type(exc).__name__}: {exc}")
    return decision


def _finish_failed(factory: Any, job_id: str, message: str) -> str:
    with session_scope(factory) as s:
        ensure_owner(s)
        j = s.get(AutopilotJob, job_id)
        if j is not None:
            j.status, j.error_message, j.finished_at = "FAILED", message[:2000], datetime.now(UTC)
    _event(factory, job_id, "job", "error", message[:400])
    return "FAILED"


def mark_interrupted(factory: Any, job_id: str) -> None:
    """Interrupt handler (worker lease expired). Sandbox-only adapters resume automatically, bounded by the
    adapter's attempt limit; the traces of case runs cut off mid-way are marked interrupted, never completed."""
    from app.optimization import registry as adapters

    with session_scope(factory) as s:
        j = s.get(AutopilotJob, job_id)
        if j is None or j.status not in ("PENDING", "RUNNING"):
            return
        a = adapters.get(j.agent_id)
        q = s.scalar(select(Job).where(Job.kind == QUEUE_KIND, Job.ref_id == job_id))
        attempts = q.attempts if q else 0
        for t in s.scalars(select(Trace).where(Trace.status == "RUNNING",
                                               Trace.attributes["v3_optimizer_job"].as_string() == job_id)):
            t.status, t.error_category = "FAILED", "interrupted"
            t.error_message = "worker stopped during this sandbox case run; result discarded and re-run on resume"
        if a is not None and a.auto_resume and j.cancel_requested_at is None and attempts < a.max_attempts and q is not None:
            q.status, q.worker_id, q.lease_expires_at, q.error_message = "PENDING", None, None, None
            j.status = "PENDING"
            msg = f"worker interrupted; re-queued to resume (attempt {attempts + 1} of {a.max_attempts})"
            kind = "warning"
        else:
            j.status, j.finished_at = ("CANCELLED" if j.cancel_requested_at else "FAILED"), datetime.now(UTC)
            j.error_message = None if j.cancel_requested_at else f"interrupted {attempts} time(s); not resumed automatically"
            msg, kind = (j.error_message or "cancelled during interruption"), "error"
    _event(factory, job_id, "job", kind, msg)


def _run(factory: Any, job_id: str, spec: OptimizerSpec, srch: _Search, base: dict[str, Any], base_vid: str | None,
         actor: str) -> str:
    from app.optimization import registry as adapters
    from app.optimization import release
    from app.registry.service import register_version

    opt = spec.optimization
    _event(factory, job_id, "baseline", "stage_started", f"baseline on {len(opt)} optimization cases")
    b = srch.evaluate("baseline", "baseline", base, {}, "optimization", opt, 0)
    assert b is not None
    b_pass = _passes(b)
    budget_note: str | None = None
    best_cfg, best_pass, best_r = dict(base), b_pass, b
    best_diff: dict[str, Any] = {}
    try:
        _event(factory, job_id, "rung1", "stage_started", "single-knob candidates")
        singles: list[tuple[dict[str, Any], dict[str, Outcome]]] = []
        for knob, values in spec.knobs.items():
            for v in values:
                if base.get(knob) == v:
                    continue
                r = srch.evaluate(f"{knob}={v}", "candidate", {**base, knob: v}, {knob: {"from": base.get(knob), "to": v}},
                                  "optimization", opt, 1)
                if r is not None:
                    singles.append(({knob: v}, r))
        singles.sort(key=lambda x: (-_passes(x[1]), len(x[0])))
        kept = [x for x in singles[:halving_keep(len(singles))] if _passes(x[1]) >= b_pass]
        _event(factory, job_id, "rung1", "stage_completed", f"{len(singles)} single-knob candidates; {len(kept)} kept")
        _event(factory, job_id, "combine", "stage_started", "greedy and pairwise combinations")
        for change, _r in kept:
            trial = {**best_cfg, **change}
            if trial == best_cfg:
                continue
            d = {**best_diff, **change}
            rr = srch.evaluate("+".join(f"{k}={v}" for k, v in d.items()), "candidate", trial,
                               {k: {"from": base.get(k), "to": v} for k, v in d.items()}, "optimization", opt, 2)
            if rr is not None and _passes(rr) > best_pass:
                best_cfg, best_pass, best_r, best_diff = trial, _passes(rr), rr, d
        # pairwise interactions over every non-harmful single change (knobs that only help together)
        harmless = [c for c, r in singles if _passes(r) >= b_pass]
        rest = [c for c in harmless if not all(best_cfg.get(k) == v for k, v in c.items())]
        for a, c2 in itertools.combinations(rest, 2):
            if set(a) & set(c2):
                continue
            d = {**best_diff, **a, **c2}
            trial = {**best_cfg, **a, **c2}
            rr = srch.evaluate("+".join(f"{k}={v}" for k, v in d.items()), "candidate", trial,
                               {k: {"from": base.get(k), "to": v} for k, v in d.items()}, "optimization", opt, 3)
            if rr is not None and _passes(rr) > best_pass:
                best_cfg, best_pass, best_r, best_diff = trial, _passes(rr), rr, d
    except _BudgetExhausted as exc:
        budget_note = str(exc)
        _event(factory, job_id, "search", "warning", f"search stopped early: {exc}")
    best_cfg = srch.model.model_validate(best_cfg).model_dump(mode="json")
    _event(factory, job_id, "search", "stage_completed", f"finalist passes {best_pass}/{len(opt)} (baseline {b_pass})",
           {"finalist_diff": best_diff})

    hold: dict[str, Any] | None = None
    hb: dict[str, Outcome] = {}
    hc: dict[str, Outcome] = {}
    if best_diff and budget_note is None:
        _event(factory, job_id, "holdout", "stage_started", f"baseline and finalist on {len(spec.holdout)} holdout cases")
        try:
            hb = srch.evaluate("baseline", "baseline", base, {}, "holdout", spec.holdout, 4) or {}
            hc = srch.evaluate("finalist", "candidate", best_cfg, {k: {"from": base.get(k), "to": v} for k, v in best_diff.items()},
                               "holdout", spec.holdout, 4) or {}
            hold = paired_summary({k: _co(o) for k, o in hb.items()}, {k: _co(o) for k, o in hc.items()})
        except _BudgetExhausted as exc:
            budget_note = str(exc)

    # ---- release gates (fail closed) ---------------------------------------------------------------
    policy = adapters.release_policy(spec.agent_id) or release.ReleasePolicy(
        policy_id="undefined", version=1, invariants=[], require_invariants=True)
    ev = lambda part, rs: [release.CaseEvidence(o.case_key, part, o.completed, o.passed, o.metrics, o.trace_id)  # noqa: E731
                           for o in rs.values()]
    base_cases, cand_cases = ev("optimization", b) + ev("holdout", hb), ev("optimization", best_r) + ev("holdout", hc)
    result = release.evaluate(policy, baseline=base_cases, candidate=cand_cases,
                              optimization={"baseline": b_pass, "candidate": best_pass, "n": len(opt),
                                            "improved_count": best_pass - b_pass} if best_diff else None,
                              holdout=hold)
    if budget_note:
        result["deployment"], result["label"] = "BLOCKED", "INCONCLUSIVE"
        result["reasons"] = [f"search incomplete: {budget_note}", *result["reasons"]]
    decision = ("NEEDS_MORE_EVIDENCE" if budget_note else  # partial evidence never yields a verdict
                "RECOMMEND" if result["deployment"] == "ELIGIBLE" else
                "REJECT" if result["quality"] in ("NO_IMPROVEMENT", "REGRESSED") else
                "BLOCKED_UNSAFE" if result["safety"] == "VIOLATION" else "NEEDS_MORE_EVIDENCE")
    with session_scope(factory) as s:
        ensure_owner(s)  # version, release decision and recommendation commit only while this worker owns the job
        for c in srch.cands.values():
            row = s.get(AutopilotCandidate, c["id"])
            if row is not None:
                row.scores = {p: {"passed": sum(1 for (pp, _), o in c["results"].items() if pp == p and o.passed),
                                  "n": sum(1 for (pp, _) in c["results"] if pp == p)} for p in ("optimization", "holdout")}
                is_fin = c["config"] == best_cfg and c["role"] == "candidate"
                row.status = ("recommended" if decision == "RECOMMEND" and is_fin else "finalist" if is_fin else
                              "baseline" if c["role"] == "baseline" else "eliminated")
        version_id = None
        if decision == "RECOMMEND":
            v, _ = register_version(s, spec.agent_id, best_cfg, source="v3_optimizer", actor=actor, parent_id=base_vid,
                                    job_id=job_id, note="recommended by the optimizer; release gates ELIGIBLE; awaiting "
                                    "human approval", evaluation_refs={"job_id": job_id, "holdout": hold})
            version_id = v.id
        rel = release.record(s, policy=policy, result=result, agent_id=spec.agent_id, job_id=job_id,
                           candidate_config=best_cfg, candidate_version_id=version_id, baseline_version_id=base_vid,
                           cases=cand_cases)
        j = s.get(AutopilotJob, job_id)
        assert j is not None
        j.recommendation = {"decision": decision, "diff": {k: {"from": base.get(k), "to": v} for k, v in best_diff.items()},
                            "config": best_cfg, "version_id": version_id,
                            "release": release.decision_json(rel), "gates": result["gates"], "reasons": result["reasons"],
                            "holdout": hold, "optimization": {"baseline": b_pass, "finalist": best_pass, "n": len(opt)},
                            "candidates_evaluated": sum(1 for c in srch.cands.values() if c["role"] == "candidate"),
                            "budget_note": budget_note}
        j.decision = decision
        j.status = "AWAITING_REVIEW" if decision == "RECOMMEND" else "COMPLETED"
        j.stage, j.finished_at = "done", datetime.now(UTC)
        j.budget_used = {"candidates": j.recommendation["candidates_evaluated"], "case_runs": srch.case_runs,
                         "reused_results": srch.reused}
        j.progress = {**(j.progress or {}), "case_runs": srch.case_runs, "done": True}
    _event(factory, job_id, "decision", "stage_completed",
           f"{decision} ({result['label']}; quality {result['quality']}, safety {result['safety']}, "
           f"deployment {result['deployment']}): {'; '.join(result['reasons'])[:400]}")
    return decision
