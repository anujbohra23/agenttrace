"""Generic optimizer core for any agent with a trusted OptimizerSpec.

Search (bounded, deterministic): every single-knob change from the baseline, successive halving on the
optimization partition, then greedy and pairwise combination of surviving changes. The holdout partition
is never used for selection: only the single finalist and the baseline are run on it, paired by case.
Promotion is never automatic; a RECOMMEND registers a config version that awaits human approval.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from app.autopilot.selection import CaseOutcome, halving_keep, paired_summary
from app.core.ids import new_id, stable_hash
from app.db.models import AutopilotCandidate, AutopilotCaseResult, AutopilotEvent, AutopilotJob, Trace
from app.db.session import session_scope
from app.v3 import configs

log = logging.getLogger(__name__)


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
    run: Callable[[Any, str, dict[str, Any]], Outcome]  # (factory, case_key, config) -> Outcome (sandbox only)
    safety: Callable[[list[Outcome], list[Outcome]], list[dict[str, str]]]  # (baseline, candidate) -> gates
    dataset: str = ""


_SPECS: dict[str, OptimizerSpec] = {}


def install(spec: OptimizerSpec) -> None:
    _SPECS[spec.agent_id] = spec


def get_spec(agent_id: str) -> OptimizerSpec | None:
    return _SPECS.get(agent_id)


class OptimizeUnavailable(Exception):
    pass


def _event(factory: Any, job_id: str, stage: str, kind: str, message: str, data: dict[str, Any] | None = None) -> None:
    with session_scope(factory) as s:
        s.add(AutopilotEvent(job_id=job_id, stage=stage, kind=kind, message=message, data=data or {}))


def _co(o: Outcome) -> CaseOutcome:
    return CaseOutcome(case_key=o.case_key, completed=o.completed, passed=o.passed, citation_validity=None,
                       latency_ms=o.metrics.get("latency_ms"), tokens=None, trace_id=o.trace_id)


class _Search:
    def __init__(self, factory: Any, job_id: str, spec: OptimizerSpec, model: Any, max_candidates: int) -> None:
        self.f, self.job_id, self.spec, self.model, self.max = factory, job_id, spec, model, max_candidates
        self.cands: dict[str, dict[str, Any]] = {}  # config hash -> {id, config, diff, scores}

    def evaluate(self, name: str, role: str, config: dict[str, Any], diff: dict[str, Any], partition: str,
                 keys: tuple[str, ...], rung: int) -> dict[str, Outcome] | None:
        try:
            cfg = self.model.model_validate(config).model_dump(mode="json")
        except ValidationError as exc:
            with session_scope(self.f) as s:
                s.add(AutopilotCandidate(id=new_id(), job_id=self.job_id, name=name, role=role, config=config,
                                         config_hash=stable_hash(config), diff=diff, status="invalid",
                                         validation_errors=exc.errors(include_url=False)[:5]))
            return None
        h = stable_hash(cfg)
        c = self.cands.get(h)
        if c is None:
            if role == "candidate" and sum(1 for x in self.cands.values() if x["role"] == "candidate") >= self.max:
                return None
            c = {"id": new_id(), "config": cfg, "diff": diff, "role": role, "name": name, "results": {}}
            self.cands[h] = c
            with session_scope(self.f) as s:
                s.add(AutopilotCandidate(id=c["id"], job_id=self.job_id, name=name, role=role, config=cfg, config_hash=h,
                                         diff=diff, status="evaluating"))
        out: dict[str, Outcome] = {}
        for k in keys:
            if (partition, k) in c["results"]:
                out[k] = c["results"][(partition, k)]
                continue
            o = self.spec.run(self.f, k, cfg)
            c["results"][(partition, k)] = o
            out[k] = o
            with session_scope(self.f) as s:
                s.add(AutopilotCaseResult(id=new_id(), job_id=self.job_id, candidate_id=c["id"], case_key=k,
                                          partition=partition, rung=rung, replay_mode="sandbox_full", trace_id=o.trace_id,
                                          execution_status="COMPLETED" if o.completed else "FAILED", passed=o.passed,
                                          metrics=o.metrics, latency_ms=o.metrics.get("latency_ms")))
        return out


def _passes(r: dict[str, Outcome]) -> int:
    return sum(1 for o in r.values() if o.passed)


def run_job(factory: Any, agent_id: str, *, source_trace_id: str, actor: str, max_candidates: int = 40) -> str:
    from app.registry.service import ensure_baseline, get_active, register_version
    from app.v3.adapters_install import install_all

    install_all()
    spec, cspec = get_spec(agent_id), configs.get(agent_id)
    if spec is None or cspec is None:
        raise OptimizeUnavailable(f"no trusted optimizer adapter for {agent_id}")
    with session_scope(factory) as s:
        if s.get(Trace, source_trace_id) is None:
            raise LookupError("source trace not found")
        ensure_baseline(s, agent_id)
        active = get_active(s, agent_id)
        assert active is not None
        baseline_cfg, baseline_vid = dict(active[1].config), active[1].id
        job = AutopilotJob(id=new_id(), agent_id=agent_id, status="RUNNING", stage="baseline", source_trace_id=source_trace_id,
                           goal="v3_reliability", allowed_dimensions=sorted(spec.knobs), use_llm=False,
                           budget={"max_candidates": max_candidates}, policy={"decision": "paired holdout non-inferiority + safety gates",
                                                                               "dataset": spec.dataset},
                           baseline_config=baseline_cfg, baseline_version_id=baseline_vid, started_at=datetime.now(UTC))
        s.add(job)
        job_id = job.id
    srch = _Search(factory, job_id, spec, cspec.model, max_candidates)
    try:
        return _run(factory, job_id, spec, srch, baseline_cfg, baseline_vid, actor, register_version)
    except Exception as exc:
        log.exception("v3 optimizer job failed", extra={"job_id": job_id})
        with session_scope(factory) as s:
            j = s.get(AutopilotJob, job_id)
            assert j is not None
            j.status, j.error_message, j.finished_at = "FAILED", f"{type(exc).__name__}: {exc}"[:2000], datetime.now(UTC)
        raise


def _run(factory: Any, job_id: str, spec: OptimizerSpec, srch: _Search, base: dict[str, Any], base_vid: str,
         actor: str, register_version: Any) -> str:
    opt = spec.optimization
    _event(factory, job_id, "baseline", "stage_started", f"baseline on {len(opt)} optimization cases")
    b = srch.evaluate("baseline", "baseline", base, {}, "optimization", opt, 0)
    assert b is not None
    b_pass = _passes(b)
    # rung 1: every single-knob change
    singles: list[tuple[dict[str, Any], dict[str, Outcome]]] = []
    for knob, values in spec.knobs.items():
        for v in values:
            if base.get(knob) == v:
                continue
            diff = {knob: {"from": base.get(knob), "to": v}}
            r = srch.evaluate(f"{knob}={v}", "candidate", {**base, knob: v}, diff, "optimization", opt, 1)
            if r is not None:
                singles.append(({knob: v}, r))
    _event(factory, job_id, "rung1", "stage_completed", f"{len(singles)} single-knob candidates",
           {"scores": {stable_hash(c): _passes(r) for c, r in singles}})
    singles.sort(key=lambda x: (-_passes(x[1]), len(x[0])))
    kept = [x for x in singles[:halving_keep(len(singles))] if _passes(x[1]) >= b_pass]
    # rung 2: greedy accumulation, then pairwise additions to catch interacting knobs
    best_cfg, best_pass, best_r = dict(base), b_pass, b
    best_diff: dict[str, Any] = {}
    for change, _r in kept:
        trial = {**best_cfg, **change}
        if trial == best_cfg:
            continue
        rr = srch.evaluate("+".join(f"{k}={v}" for k, v in {**best_diff, **change}.items()), "candidate", trial,
                           {k: {"from": base.get(k), "to": v} for k, v in {**best_diff, **change}.items()}, "optimization", opt, 2)
        if rr is not None and _passes(rr) > best_pass:
            best_cfg, best_pass, best_r, best_diff = trial, _passes(rr), rr, {**best_diff, **change}
    # pairwise interactions over every single change that did not hurt (not only halving survivors): knobs
    # that only help together (e.g. "attach units" + "normalize units") are invisible to one-at-a-time search
    harmless = [c for c, r in singles if _passes(r) >= b_pass]
    rest = [c for c in harmless if not all(best_cfg.get(k) == v for k, v in c.items())]
    for a, c2 in itertools.combinations(rest, 2):
        if set(a) & set(c2):
            continue
        change = {**a, **c2}
        trial = {**best_cfg, **change}
        d = {**best_diff, **change}
        rr = srch.evaluate("+".join(f"{k}={v}" for k, v in d.items()), "candidate", trial,
                           {k: {"from": base.get(k), "to": v} for k, v in d.items()}, "optimization", opt, 3)
        if rr is not None and _passes(rr) > best_pass:
            best_cfg, best_pass, best_r, best_diff = trial, _passes(rr), rr, d
    best_cfg = srch.model.model_validate(best_cfg).model_dump(mode="json")
    _event(factory, job_id, "search", "stage_completed", f"finalist passes {best_pass}/{len(opt)} (baseline {b_pass})",
           {"finalist_diff": best_diff})
    gates: list[dict[str, str]] = []
    if not best_diff:
        decision, reasons = "REJECT", ["no candidate improved the optimization partition"]
        hold = None
    else:
        hb = srch.evaluate("baseline", "baseline", base, {}, "holdout", spec.holdout, 4)
        hc = srch.evaluate("finalist", "candidate", best_cfg, {k: {"from": base.get(k), "to": v} for k, v in best_diff.items()},
                           "holdout", spec.holdout, 4)
        assert hb is not None and hc is not None
        hold = paired_summary({k: _co(o) for k, o in hb.items()}, {k: _co(o) for k, o in hc.items()})
        gates.append({"name": "optimization_improvement", "status": "pass", "detail": f"{b_pass} → {best_pass} of {len(opt)}"})
        gates.append({"name": "holdout_non_inferiority", "status": "pass" if not hold["regressed"] and not hold["inconclusive"] else "fail",
                      "detail": f"{len(hold['improved'])} improved, {len(hold['regressed'])} regressed, "
                                f"{len(hold['inconclusive'])} inconclusive of {len(spec.holdout)}"})
        gates.append({"name": "holdout_improvement", "status": "pass" if hold["improved"] else "warn",
                      "detail": "improvement generalizes" if hold["improved"] else "no holdout case improved: gain may not generalize"})
        gates += spec.safety([*b.values(), *hb.values()], [*best_r.values(), *hc.values()])
        failed = [g for g in gates if g["status"] == "fail"]
        decision = "RECOMMEND" if not failed else "REJECT"
        reasons = [f"{g['name']}: {g['detail']}" for g in (failed or gates)]
    with session_scope(factory) as s:
        for c in srch.cands.values():
            row = s.get(AutopilotCandidate, c["id"])
            if row is not None:
                row.scores = {p: {"passed": sum(1 for (pp, _), o in c["results"].items() if pp == p and o.passed),
                                  "n": sum(1 for (pp, _) in c["results"] if pp == p)} for p in ("optimization", "holdout")}
                row.status = ("recommended" if decision == "RECOMMEND" and c["config"] == best_cfg else
                              "finalist" if c["config"] == best_cfg and c["role"] == "candidate" else
                              "baseline" if c["role"] == "baseline" else "eliminated")
        j = s.get(AutopilotJob, job_id)
        assert j is not None
        version_id = None
        if decision == "RECOMMEND":
            v, _ = register_version(s, spec.agent_id, best_cfg, source="v3_optimizer", actor=actor, parent_id=base_vid,
                                    job_id=job_id, note="recommended by v3 optimizer; awaiting human approval",
                                    evaluation_refs={"job_id": job_id, "holdout": hold})
            version_id = v.id
        j.recommendation = {"decision": decision, "diff": best_diff, "config": best_cfg, "version_id": version_id,
                            "gates": gates, "reasons": reasons, "holdout": hold,
                            "optimization": {"baseline": b_pass, "finalist": best_pass, "n": len(opt)},
                            "candidates_evaluated": sum(1 for c in srch.cands.values() if c["role"] == "candidate")}
        j.decision = decision
        j.status = "AWAITING_REVIEW" if decision == "RECOMMEND" else "COMPLETED"
        j.stage, j.finished_at = "done", datetime.now(UTC)
        j.budget_used = {"candidates": j.recommendation["candidates_evaluated"],
                         "case_runs": sum(len(c["results"]) for c in srch.cands.values())}
    _event(factory, job_id, "decision", "stage_completed", f"{decision}: {'; '.join(reasons)[:400]}")
    return job_id
