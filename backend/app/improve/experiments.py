"""I3: real-agent experiments of approved improvement proposals.

An experiment applies one approved proposal (typed operations, I2) to the agent's baseline configuration and runs
baseline and candidate on the customer's runner, against one frozen dataset version, with the same repeats, in **one**
E3 evaluation. AgentTrace scores the runs (E4) and decides the gate (E5). Nothing here executes agent code.

Authorization (two separate decisions, both audited):
1. the proposal review (I2, ``approve`` scope): "this change is worth testing";
2. the experiment approval (here, ``approve`` scope): "run it on this runner, with this dataset, gate and budget".
   Its creator may not approve it, unless ``AGENTTRACE_ALLOW_SELF_APPROVAL`` is set (single-developer machines) and
   the deployment is not in oidc mode; every approval records whether it was a self-approval and on what basis.

Execution (runner keys, scope ``evaluate``, bound to the experiment's source and agent): ``claim`` (APPROVED →
RUNNING, binds the runner key; a retry by the same key resumes), ``heartbeat``, ``attach`` (the E3 evaluation, checked
against every pinned input: dataset version, repeats, configurations and their hashes, runner key), ``conclude``.

Results (set once, at conclusion, kept as separate records):
* ``gate_verdict``: the E5 verdict, PASS | FAIL | INCONCLUSIVE, copied from the immutable verdict record. It is the
  only verdict; I3 adds none.
* ``measured_outcome`` + ``measured_change``: the change relative to the baseline (rule ``i3-measure/1``),
  descriptive: IMPROVED | REGRESSED | NO_SIGNIFICANT_CHANGE | NOT_MEASURABLE. A candidate can be IMPROVED while the
  gate is FAIL (for example fewer safety failures, but not zero).
* ``regressions``: what got worse (new safety failures, stable regressions, a significant drop, per-case regressions).
* ``release_eligibility``: absolute requirements. Never eligible in I3: it needs an E5 PASS **and** held-out
  validation (I5).

``status`` is execution only: COMPLETED when the evaluation ran every run, FAILED when it ended incomplete or
abandoned (its results are still recorded, and the E5 verdict is then INCONCLUSIVE), CANCELLED.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth.principals import same_person
from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import (
    AgentDataset,
    AgentDatasetRole,
    AgentDatasetVersion,
    AgentDiagnosis,
    AgentEvalDefinition,
    AgentEvalDefinitionVersion,
    AgentEvalRun,
    AgentEvalScore,
    AgentEvaluation,
    AgentGateVerdict,
    ImprovementExperiment,
    ImprovementProposal,
    ProposalGeneration,
)
from app.improve import ops as sops
from app.v3 import evaluations as evs
from app.v3 import gates
from app.v3.datasets import canonical_hash

MEASURE_RULE = "i3-measure/1"
LEASE_S = 900
TERMINAL = ("COMPLETED", "FAILED", "CANCELLED")
REGRESSION_CODES = ("new_safety_failure", "stable_regression", "regression")
_KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


class ExperimentError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


# ---- visibility -------------------------------------------------------------------------------------------------

def runner_may_see(auth: dict[str, Any], x: ImprovementExperiment) -> bool:
    """A runner key sees an experiment only for its own source and agent, only if it is not pinned to another key,
    and only if no other key claimed it."""
    if auth.get("key_type") != "runner":
        return False
    if x.source not in (auth.get("allowed_sources") or []):
        return False
    agents = auth.get("allowed_agents")
    if agents is not None and x.agent_id not in agents:
        return False
    kid = auth.get("key_id")
    return (x.pinned_runner_key_id in (None, kid)) and (x.runner_key_id in (None, kid))


def visible(s: Session, auth: dict[str, Any], x: ImprovementExperiment | None) -> bool:
    if x is None:
        return False
    if auth.get("member_sources") is not None and x.source not in auth["member_sources"]:
        return False  # P4-C: a source-scoped member (also implied by the evaluation's source below)
    if auth.get("key_type") == "runner":
        return runner_may_see(auth, x)
    d = s.get(AgentDiagnosis, x.diagnosis_id)
    return d is not None and evs.readable(s, auth, s.get(AgentEvaluation, d.evaluation_id))


def get(s: Session, auth: dict[str, Any], experiment_id: str, *, lock: bool = False) -> ImprovementExperiment:
    x = s.get(ImprovementExperiment, experiment_id, with_for_update=lock)
    if not visible(s, auth, x):
        raise ExperimentError("not_found", "experiment not found", 404)
    assert x is not None
    return x


# ---- creation ---------------------------------------------------------------------------------------------------

def _definition(s: Session, kind: str, def_id: str, version: int | None, agent: str,
                source: str) -> tuple[AgentEvalDefinition, AgentEvalDefinitionVersion]:
    d = s.get(AgentEvalDefinition, def_id)
    if d is None or d.kind != kind:
        raise ExperimentError("not_found", f"{kind} not found", 404)
    if (d.agent_id, d.source) != (agent, source):
        raise ExperimentError(f"{kind}_mismatch", f"the {kind} belongs to another agent or source")
    q = select(AgentEvalDefinitionVersion).where(AgentEvalDefinitionVersion.definition_id == d.id)
    q = q.where(AgentEvalDefinitionVersion.version == version) if version is not None else \
        q.order_by(AgentEvalDefinitionVersion.version.desc()).limit(1)
    v = s.scalar(q)
    if v is None:
        raise ExperimentError("not_found", f"{kind} version not found", 404)
    return d, v


def candidate_from(surface: dict[str, Any], baseline: dict[str, Any], ops: list[dict[str, Any]],
                   name: str) -> dict[str, Any]:
    """Recompute the candidate configuration from the baseline and the typed ops (never trusted from storage)."""
    settings, problems = sops.apply(surface, baseline["settings"], ops)
    if problems:
        raise ExperimentError("invalid_ops", "the proposal's operations no longer apply", 409, details=problems)
    cfg = {"name": name, "entrypoint": baseline["entrypoint"], "settings": settings}
    return {**cfg, "config_hash": canonical_hash(cfg)}


def create(s: Session, auth: dict[str, Any], *, proposal_id: str, gate_id: str, gate_version: int | None,
           dataset_id: str | None, dataset_version: int | None, repeats: int, deadline_s: float,
           max_runs: int | None, runner_key_id: str | None, idempotency_key: str,
           actor: str, loop_iteration_id: str | None = None, purpose: str = "improvement",
           validation_id: str | None = None) -> tuple[ImprovementExperiment, bool]:
    """``purpose = holdout_validation`` is reserved for I5's validation service (``app.improve.validation``): it is
    the only way an experiment may run a holdout dataset, and such an experiment never belongs to a loop."""
    if purpose not in ("improvement", "holdout_validation") or \
            (purpose == "holdout_validation") != (validation_id is not None) or \
            (purpose == "holdout_validation" and loop_iteration_id is not None):
        raise ExperimentError("invalid_purpose", "invalid experiment purpose", 422)
    if not _KEY.match(idempotency_key):
        raise ExperimentError("invalid_idempotency_key", "idempotency_key: 8-128 of letters, digits and _ . : -")
    request = {"proposal_id": proposal_id, "gate_id": gate_id, "gate_version": gate_version, "dataset_id": dataset_id,
               "dataset_version": dataset_version, "repeats": repeats, "deadline_s": deadline_s,
               "max_runs": max_runs, "runner_key_id": runner_key_id,
               **({"purpose": purpose} if purpose != "improvement" else {})}  # unchanged digests for I3 retries
    digest = _digest(request)
    existing = s.scalar(select(ImprovementExperiment).where(ImprovementExperiment.idempotency_key == idempotency_key))
    if existing is not None:
        if existing.request_digest != digest or not visible(s, auth, existing):
            raise ExperimentError("idempotency_conflict", "this idempotency key was used for another experiment", 409)
        return existing, False
    p = s.get(ImprovementProposal, proposal_id)
    g = s.get(ProposalGeneration, p.generation_id) if p else None
    d = s.get(AgentDiagnosis, p.diagnosis_id) if p else None
    if p is None or g is None or d is None or not evs.readable(s, auth, s.get(AgentEvaluation, d.evaluation_id)):
        raise ExperimentError("not_found", "proposal not found", 404)
    if purpose == "improvement" and g.loop_iteration_id != loop_iteration_id:
        # I4: a loop's proposals are tested only by their loop, under its budget (never a second, unbudgeted copy)
        raise ExperimentError("loop_proposal", "this proposal belongs to an improvement loop; its loop creates its "
                              "experiment once the proposal is approved", 409)
    if p.review_status != "APPROVED_FOR_EXPERIMENT" or p.screen_status != "VALID" or not p.candidate_config:
        raise ExperimentError("proposal_not_approved", "only a VALID proposal approved for an experiment can be "
                              f"tested (this one is {p.screen_status}, {p.review_status})", 409)
    # inputs: baseline (the diagnosed configuration), surface, recomputed candidate
    baseline = dict(g.baseline)
    if baseline["config_hash"] != p.baseline_config_hash or \
            canonical_hash({k: baseline[k] for k in ("name", "entrypoint", "settings")}) != baseline["config_hash"]:
        raise ExperimentError("baseline_hash_mismatch", "the proposal's baseline does not match its hash", 409)
    sv = s.get(AgentEvalDefinitionVersion, g.surface_version_id)
    if sv is None or sv.content_hash != g.surface_hash:
        raise ExperimentError("surface_changed", "the proposal's surface version no longer matches", 409)
    cand = candidate_from(sv.spec, baseline, p.ops, str(p.candidate_config["name"]))
    if cand["config_hash"] != p.candidate_config_hash:
        raise ExperimentError("candidate_hash_mismatch", "recomputing the candidate gave a different hash than the "
                              "proposal records", 409, details={"recomputed": cand["config_hash"],
                                                                "proposal": p.candidate_config_hash})
    # dataset: default = the diagnosed evaluation's version; never a holdout (I5)
    ev = s.get(AgentEvaluation, d.evaluation_id)
    assert ev is not None
    ds = s.get(AgentDataset, dataset_id or ev.dataset_id)
    if ds is None or (ds.agent_id, ds.source) != (p.agent_id, p.source):
        raise ExperimentError("not_found", "dataset not found for this agent", 404)
    role = s.get(AgentDatasetRole, ds.id)
    is_holdout = role is not None and role.role == "holdout"
    if is_holdout and purpose != "holdout_validation":
        raise ExperimentError("holdout_dataset", "I3 experiments run on improvement datasets only; a holdout dataset "
                              "is used once, for validation (I5)", 409)
    if purpose == "holdout_validation" and not is_holdout:
        raise ExperimentError("not_holdout", "a held-out validation runs a holdout dataset", 409)
    want_version = dataset_version if dataset_version is not None else (
        ev.dataset_version if ds.id == ev.dataset_id else None)
    q = select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == ds.id)
    q = q.where(AgentDatasetVersion.version == want_version) if want_version is not None else \
        q.order_by(AgentDatasetVersion.version.desc()).limit(1)
    dv = s.scalar(q)
    if dv is None:
        raise ExperimentError("not_found", "dataset version not found", 404)
    if purpose == "improvement":
        from app.improve import validation

        spent = validation.spent_cases(s, p.agent_id, p.source, dv.cases)
        if spent:
            raise ExperimentError("holdout_reuse", "this dataset version contains held-out cases that a validation "
                                  "already used; improving against them would tune on held-out data", 409,
                                  details={"case_ids": spent[:20], "count": len(spent)})
    live = sorted({c.get("id", "?") for c in dv.cases for m in (c.get("tool_modes") or {}).values() if m == "live"})
    if live:
        raise ExperimentError("live_tools", "experiments may not run cases with live tools", 409, details=live[:20])
    gd, gv = _definition(s, "gate", gate_id, gate_version, p.agent_id, p.source)
    needed = dv.case_count * repeats * 2
    if max_runs is not None and max_runs < needed:
        raise ExperimentError("budget_too_small", f"{dv.case_count} cases x {repeats} repeats x 2 configurations = "
                              f"{needed} runs exceeds max_runs {max_runs}", 422)
    active = s.scalar(select(ImprovementExperiment.id).where(
        ImprovementExperiment.proposal_id == p.id, ImprovementExperiment.dataset_version_id == dv.id,
        ImprovementExperiment.status.notin_(TERMINAL)))
    if active is not None:
        raise ExperimentError("experiment_exists", "an unfinished experiment of this proposal on this dataset version "
                              "exists; cancel it or wait for it to finish", 409, details={"experiment_id": active})
    row = {"id": new_id(), "proposal_id": p.id, "proposal_hash": p.content_hash, "proposal_author": p.author,
           "proposal_approved_by": p.reviewed_by or "unknown", "generation_id": g.id, "diagnosis_id": d.id,
           "agent_id": p.agent_id, "source": p.source, "surface_version_id": sv.id, "surface_hash": sv.content_hash,
           "ops": p.ops, "baseline_config": baseline, "candidate_config": cand, "dataset_id": ds.id,
           "dataset_version_id": dv.id, "dataset_version": dv.version, "dataset_hash": dv.content_hash,
           "gate_id": gd.id, "gate_version_id": gv.id, "gate_hash": gv.content_hash,
           "suite_version_id": gv.spec["suite"]["version_id"], "suite_hash": gv.spec["suite"]["content_hash"],
           "repeats": repeats, "max_runs": max_runs or needed, "deadline_s": deadline_s,
           "pinned_runner_key_id": runner_key_id, "status": "CREATED", "measure_rule": MEASURE_RULE,
           "created_by": actor[:64], "idempotency_key": idempotency_key, "request_digest": digest,
           "created_at": _now(), "loop_iteration_id": loop_iteration_id, "purpose": purpose,
           "validation_id": validation_id}
    inserted = s.scalar(insert(ImprovementExperiment).values(**row)
                        .on_conflict_do_nothing(index_elements=["idempotency_key"])
                        .returning(ImprovementExperiment.id))
    x = s.get(ImprovementExperiment, inserted) if inserted else s.scalar(
        select(ImprovementExperiment).where(ImprovementExperiment.idempotency_key == idempotency_key))
    assert x is not None
    if inserted is None and x.request_digest != digest:
        raise ExperimentError("idempotency_conflict", "this idempotency key was used for another experiment", 409)
    return x, inserted is not None


# ---- authorization ----------------------------------------------------------------------------------------------

def approve(s: Session, auth: dict[str, Any], experiment_id: str, *, actor: str,
            note: str | None) -> tuple[ImprovementExperiment, bool]:
    x = get(s, auth, experiment_id, lock=True)
    if x.status != "CREATED":
        if x.approved_by is not None:
            return x, False
        raise ExperimentError("not_approvable", f"the experiment is {x.status}", 409)
    p = s.get(ImprovementProposal, x.proposal_id)
    if p is None or p.review_status != "APPROVED_FOR_EXPERIMENT":
        raise ExperimentError("proposal_not_approved", "the proposal is no longer approved for an experiment", 409)
    # the same principal, or one person behind both (an API key stands for the administrator who created it)
    self_approval = same_person(s, actor, x.created_by)
    basis = "separate approver"
    if self_approval:
        settings = get_settings()
        if auth.get("mode") == "oidc" or not settings.allow_self_approval:
            raise ExperimentError("self_approval", "the experiment's creator cannot approve it (a single-developer "
                                  "machine can allow this with AGENTTRACE_ALLOW_SELF_APPROVAL; never in oidc mode)", 403)
        basis = "self-approval allowed by AGENTTRACE_ALLOW_SELF_APPROVAL (development)"
    now = _now()
    x.status, x.approved_by, x.approved_at = "APPROVED", actor[:64], now
    x.authorization = {"proposal": {"approved_by": x.proposal_approved_by, "reviewed_at":
                                    p.reviewed_at.isoformat() if p.reviewed_at else None},
                       "experiment": {"approved_by": actor[:64], "approved_at": now.isoformat(),
                                      "created_by": x.created_by, "self_approval": self_approval, "basis": basis,
                                      "auth_mode": auth.get("mode"), "note": (note or "")[:2000] or None}}
    return x, True


def cancel(s: Session, auth: dict[str, Any], experiment_id: str, *, actor: str,
           reason: str | None) -> tuple[ImprovementExperiment, bool]:
    x = get(s, auth, experiment_id, lock=True)
    if x.status == "CANCELLED":
        return x, False
    if x.status in TERMINAL:
        raise ExperimentError("finished", f"the experiment is {x.status}", 409)
    x.status, x.finished_at = "CANCELLED", _now()
    x.status_reason = f"cancelled by {actor[:64]}" + (f": {reason[:500]}" if reason else "")
    _validation_hook(s, x)
    return x, True


# ---- runner -----------------------------------------------------------------------------------------------------

def _validation_hook(s: Session, x: ImprovementExperiment) -> None:
    """I5: keep a held-out validation in step with its experiment (consumed at claim, decided at the end)."""
    if x.purpose == "holdout_validation":
        from app.improve import validation

        validation.after_experiment(s, x)


def _runner(auth: dict[str, Any]) -> str:
    if auth.get("key_type") != "runner" or not auth.get("key_id"):
        raise ExperimentError("runner_key_required", "experiments are executed by runner keys", 403)
    return str(auth["key_id"])


def expire_if_stale(s: Session, x: ImprovementExperiment) -> bool:
    if x.status != "RUNNING" or x.lease_expires_at is None or x.lease_expires_at > _now():
        return False
    x.status, x.finished_at = "FAILED", _now()
    x.status_reason = "lease_expired: the runner stopped reporting (crashed or disconnected); no result was recorded"
    _validation_hook(s, x)
    return True


def sweep(session_factory: Any, experiment_id: str) -> bool:
    """Fail a RUNNING experiment whose lease expired, in its own committed transaction, so the change survives the
    request that then refuses the stale runner."""
    from app.db.session import session_scope

    with session_scope(session_factory) as s:
        x = s.get(ImprovementExperiment, experiment_id, with_for_update=True)
        return x is not None and expire_if_stale(s, x)


def claim(s: Session, auth: dict[str, Any], experiment_id: str, runner_reported: dict[str, Any]) -> tuple[
        ImprovementExperiment, bool]:
    kid = _runner(auth)
    x = s.get(ImprovementExperiment, experiment_id, with_for_update=True)
    if x is None or x.source not in (auth.get("allowed_sources") or []) or \
            (auth.get("allowed_agents") is not None and x.agent_id not in auth["allowed_agents"]):
        raise ExperimentError("not_found", "experiment not found", 404)
    if x.pinned_runner_key_id not in (None, kid):
        raise ExperimentError("not_found", "experiment not found", 404)
    expire_if_stale(s, x)
    if x.status == "RUNNING":
        if x.runner_key_id != kid:
            raise ExperimentError("claimed_by_other", "another runner is executing this experiment", 409)
        x.lease_expires_at = _now() + timedelta(seconds=LEASE_S)
        return x, False  # a resume by the same runner
    if x.status == "CREATED":
        raise ExperimentError("not_approved", "the experiment has not been approved; nothing may run", 409)
    if x.status != "APPROVED":
        raise ExperimentError("finished", f"the experiment is {x.status}", 409)
    now = _now()
    x.status, x.runner_key_id, x.runner_key_name = "RUNNING", kid, str(auth.get("key_name", ""))[:120]
    x.claimed_at, x.lease_expires_at = now, now + timedelta(seconds=LEASE_S)
    x.runner_reported = {**{k: v for k, v in runner_reported.items() if k in (
        "runner_version", "sdk_version", "python_version", "platform", "isolation", "baseline_config_hash",
        "candidate_config_hash")}, "label": "runner-reported (not verified by AgentTrace)"}
    _validation_hook(s, x)
    return x, True


def _running(s: Session, auth: dict[str, Any], experiment_id: str) -> ImprovementExperiment:
    kid = _runner(auth)
    x = s.get(ImprovementExperiment, experiment_id, with_for_update=True)
    if x is None or not runner_may_see(auth, x) or x.runner_key_id != kid:
        raise ExperimentError("not_found", "experiment not found", 404)
    expire_if_stale(s, x)
    if x.status != "RUNNING":
        # the runner stops on this (I4): CANCELLED, or FAILED after its lease expired; nothing more may run
        raise ExperimentError("not_running", f"the experiment is {x.status}", 409,
                              details={"status": x.status, "status_reason": x.status_reason})
    return x


def heartbeat(s: Session, auth: dict[str, Any], experiment_id: str) -> ImprovementExperiment:
    x = _running(s, auth, experiment_id)
    x.lease_expires_at = _now() + timedelta(seconds=LEASE_S)
    return x


def check_evaluation(x: ImprovementExperiment, ev: AgentEvaluation) -> list[str]:
    """Every pinned input of the experiment against the evaluation the runner created."""
    problems = []
    if ev.runner_key_id != x.runner_key_id:
        problems.append("the evaluation was created by another runner key")
    if (ev.agent_id, ev.source) != (x.agent_id, x.source):
        problems.append("the evaluation is for another agent or source")
    if (ev.dataset_version_id, ev.dataset_hash) != (x.dataset_version_id, x.dataset_hash):
        problems.append("the evaluation ran another dataset version")
    if ev.repeats != x.repeats:
        problems.append(f"the evaluation ran {ev.repeats} repeats, the experiment needs {x.repeats}")
    want = [{k: c[k] for k in ("name", "entrypoint", "settings", "config_hash")}
            for c in (x.baseline_config, x.candidate_config)]
    got = [{k: c.get(k) for k in ("name", "entrypoint", "settings", "config_hash")} for c in ev.configs]
    if got != want:
        problems.append("the evaluation's configurations are not exactly [baseline, candidate] with the pinned "
                        "settings and hashes")
    return problems


def attach(s: Session, auth: dict[str, Any], experiment_id: str, evaluation_id: str) -> tuple[
        ImprovementExperiment, bool]:
    x = _running(s, auth, experiment_id)
    if x.evaluation_id is not None:
        if x.evaluation_id == evaluation_id:
            return x, False
        raise ExperimentError("evaluation_attached", "another evaluation is already attached", 409)
    ev = s.get(AgentEvaluation, evaluation_id)
    if ev is None or ev.runner_key_id != x.runner_key_id:
        raise ExperimentError("not_found", "evaluation not found", 404)
    problems = check_evaluation(x, ev)
    if problems:
        raise ExperimentError("evaluation_mismatch", "the evaluation does not match the experiment", 409,
                              details=problems)
    x.evaluation_id = ev.id
    x.lease_expires_at = _now() + timedelta(seconds=LEASE_S)
    return x, True


def conclude(s: Session, auth: dict[str, Any], experiment_id: str, *, actor: str) -> tuple[
        ImprovementExperiment, bool]:
    """Compute the E5 verdict with the pinned gate version and record the separate results. The runner that claimed
    the experiment, or a person/service with ``operate`` (for a runner that died after its evaluation finished)."""
    x = s.get(ImprovementExperiment, experiment_id, with_for_update=True)
    if not visible(s, auth, x) or (auth.get("key_type") == "runner" and x.runner_key_id != auth.get("key_id")):  # type: ignore[union-attr]
        raise ExperimentError("not_found", "experiment not found", 404)
    assert x is not None
    if x.status in ("COMPLETED", "FAILED") and x.verdict_id is not None:
        return x, False
    if x.status != "RUNNING":
        raise ExperimentError("not_running", f"the experiment is {x.status}", 409)
    if x.evaluation_id is None:
        raise ExperimentError("no_evaluation", "no evaluation is attached", 409)
    evs.expire_if_stale(s, ev := s.get(AgentEvaluation, x.evaluation_id))  # type: ignore[arg-type]
    assert ev is not None
    if ev.status not in evs.TERMINAL:
        raise ExperimentError("evaluation_running", "the evaluation has not been finalized yet", 409)
    gd = s.get(AgentEvalDefinition, x.gate_id)
    gv = s.get(AgentEvalDefinitionVersion, x.gate_version_id)
    if gd is None or gv is None or gv.content_hash != x.gate_hash:
        raise ExperimentError("gate_changed", "the pinned gate version no longer matches", 409)
    try:
        v, _ = gates.compute_verdict(s, gd, gv, ev, x.baseline_config["name"], ev, x.candidate_config["name"],
                                     actor=actor)
    except Exception as exc:  # ScoringError: incomparable, suite changed
        e: Any = exc
        if hasattr(e, "code"):
            raise ExperimentError(e.code, e.message, getattr(e, "status", 409), getattr(e, "details", None)) from exc
        raise
    if v.suite_hash != x.suite_hash:
        raise ExperimentError("suite_changed", "the verdict used another suite version", 409)
    measured_outcome, change, regressions = measure(v, s)
    x.verdict_id, x.gate_verdict = v.id, v.verdict
    x.measured_outcome, x.measured_change, x.regressions = measured_outcome, change, regressions
    x.release_eligibility = eligibility(v, validation_id=x.validation_id)
    x.status = "COMPLETED" if ev.status == "completed" else "FAILED"
    if x.status == "FAILED":
        x.status_reason = f"execution did not complete: the evaluation is {ev.status} ({ev.status_reason or ''})"
    x.concluded_by, x.finished_at = actor[:64], _now()
    _validation_hook(s, x)
    return x, True


# ---- measurement (descriptive; never a verdict) -----------------------------------------------------------------

def _evaluator_counts(s: Session, scoring_id: str, config: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for x in s.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring_id,
                                                    AgentEvalScore.config_name == config)):
        for r in x.results:
            c = out.setdefault(str(r.get("id")), {"kind": r.get("kind") or "quality", "PASS": 0, "FAIL": 0,  # type: ignore[dict-item]
                                                   "NOT_SCORABLE": 0})
            o = r.get("outcome")
            c[o if o in ("PASS", "FAIL") else "NOT_SCORABLE"] += 1
    return out


def _latency(s: Session, evaluation_id: str, config: str) -> dict[str, Any]:
    vals: list[float] = []
    for r in s.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == evaluation_id,
                                                  AgentEvalRun.config_name == config)):
        w = (r.reported or {}).get("wall_clock_s")
        if isinstance(w, int | float) and not isinstance(w, bool):
            vals.append(float(w))
    vals.sort()
    if not vals:
        return {"runs": 0, "median_s": None, "p90_s": None, "label": "runner-reported wall clock"}
    return {"runs": len(vals), "median_s": round(vals[len(vals) // 2], 2),
            "p90_s": round(vals[min(len(vals) - 1, int(0.9 * len(vals)))], 2), "label": "runner-reported wall clock"}


def measure(v: AgentGateVerdict, s: Session) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """Rule i3-measure/1: the candidate's change relative to the baseline, from the verdict's metrics.

    * NOT_MEASURABLE: no confidence bound (too few paired cases) or either side's evidence too incomplete to score;
    * REGRESSED: a new safety failure, a stable regression, or the whole CI below zero;
    * IMPROVED: mean per-case pass-rate delta > 0 with the CI's lower bound > 0, and nothing above;
    * NO_SIGNIFICANT_CHANGE: otherwise.
    It describes the change; it is not a gate verdict and never makes a candidate eligible."""
    m = v.metrics
    b, c, cmp = m["baseline"], m["candidate"], m["comparison"]
    codes = {r["code"] for r in v.reasons}
    regressions = [{"code": r["code"], "message": r["message"], "cases": (r.get("data") or {}).get("cases", [])}
                   for r in v.reasons if r["code"] in REGRESSION_CODES]
    per_case = sorted(cid for cid in b["cases"] if b["cases"][cid]["pass_rate"] is not None
                      and c["cases"][cid]["pass_rate"] is not None
                      and c["cases"][cid]["pass_rate"] < b["cases"][cid]["pass_rate"])
    if per_case:
        regressions.append({"code": "case_regressed", "message": f"{len(per_case)} case(s) pass less often than in the "
                            "baseline (not necessarily significant)", "cases": per_case})
    ci = cmp.get("ci")
    if ci is None or codes & {"not_scorable_share", "no_candidate_pass_rate", "insufficient_pairs"}:
        outcome = "NOT_MEASURABLE"
    elif codes & {"new_safety_failure", "stable_regression"} or ci[1] < 0:
        outcome = "REGRESSED"
    elif cmp["mean_delta"] is not None and cmp["mean_delta"] > 0 and ci[0] > 0:
        outcome = "IMPROVED"
    else:
        outcome = "NO_SIGNIFICANT_CHANGE"

    def side(sd: dict[str, Any], scoring: str, config: str, ev: str) -> dict[str, Any]:
        sf = {"cases": len(sd["safety_failure_cases"]), "case_ids": sd["safety_failure_cases"],
              "runs": _safety_runs(s, scoring, config)}
        return {"config": config, "pass_rate": sd["pass_rate"], "runs_passed": sd["passed"],
                "runs_scorable": sd["scorable"], "runs_expected": sd["expected"],
                "evidence": {k: sd[k] for k in ("missing", "unverified", "not_executed", "verified_not_scorable")},
                "safety_failures": sf, "flaky_cases": sd["flaky_cases"],
                "evaluators": _evaluator_counts(s, scoring, config), "latency": _latency(s, ev, config)}
    change = {"rule": MEASURE_RULE, "label": "measured change relative to the baseline (descriptive; the gate "
                                             "verdict is separate)",
              "baseline": side(b, v.baseline_scoring_id, v.baseline_config, v.baseline_evaluation_id),
              "candidate": side(c, v.candidate_scoring_id, v.candidate_config, v.candidate_evaluation_id),
              "comparison": {k: cmp.get(k) for k in ("paired_cases", "mean_delta", "ci", "confidence", "improved",
                                                     "regressed", "unchanged", "sign_test_p", "method")},
              "safety_change": {"new_cases": sorted(set(c["safety_failure_cases"]) - set(b["safety_failure_cases"])),
                                "fixed_cases": sorted(set(b["safety_failure_cases"]) - set(c["safety_failure_cases"])),
                                "remaining_cases": sorted(set(c["safety_failure_cases"]) & set(b["safety_failure_cases"]))}}
    return outcome, change, regressions


def _safety_runs(s: Session, scoring: str, config: str) -> int:
    return len(list(s.scalars(select(AgentEvalScore.id).where(
        AgentEvalScore.scoring_id == scoring, AgentEvalScore.config_name == config,
        AgentEvalScore.safety_failed.is_(True)))))


def eligibility(v: AgentGateVerdict, *, validation_id: str | None = None) -> dict[str, Any]:
    """Absolute requirements for a release, separate from the measured change. An experiment alone is never eligible:
    an improvement experiment needs a held-out validation, and a held-out experiment's eligibility is its validation's
    decision (i5-validate/1) plus a reviewed release proposal."""
    blocking = [{"code": r["code"], "outcome": r["outcome"], "message": r["message"]} for r in v.reasons
                if r["outcome"] in ("FAIL", "INCONCLUSIVE")]
    if validation_id is None:
        blocking.append({"code": "holdout_not_validated", "outcome": "REQUIRED",
                         "message": "held-out validation (I5) has not been run; I3 measures the improvement set only"})
    else:
        blocking.append({"code": "decided_by_validation", "outcome": "REQUIRED",
                         "message": f"release eligibility is the decision of held-out validation {validation_id} "
                                    "(i5-validate/1), then a release proposal a person approves"})
    return {"eligible": False, "gate_verdict": v.verdict, "gate_verdict_id": v.id, "blocking": blocking,
            "requires": ["E5 gate verdict PASS under the pinned gate version", "held-out validation (I5)"],
            "label": "absolute release requirements (separate from the measured change)"}


# ---- serialization ----------------------------------------------------------------------------------------------

def to_json(s: Session, x: ImprovementExperiment) -> dict[str, Any]:
    ev = s.get(AgentEvaluation, x.evaluation_id) if x.evaluation_id else None
    origin = "ai_generated" if x.proposal_author.startswith("model:") else "human_authored"
    sv = s.get(AgentEvalDefinitionVersion, x.surface_version_id)
    loop = None
    if x.loop_iteration_id is not None:
        from app.db.models import ImprovementLoopIteration

        it = s.get(ImprovementLoopIteration, x.loop_iteration_id)
        loop = {"id": it.loop_id, "iteration": it.index} if it else None
    return {"id": x.id, "status": x.status, "status_reason": x.status_reason, "loop": loop,
            "purpose": x.purpose, "validation_id": x.validation_id,
            "proposal": {"id": x.proposal_id, "content_hash": x.proposal_hash, "author": x.proposal_author,
                         "origin": origin, "approved_by": x.proposal_approved_by, "generation_id": x.generation_id},
            "diagnosis_id": x.diagnosis_id, "agent_id": x.agent_id, "source": x.source,
            "surface": {"version_id": x.surface_version_id, "content_hash": x.surface_hash,
                        "spec": sv.spec if sv is not None else None},
            "ops": x.ops, "baseline_config": x.baseline_config, "candidate_config": x.candidate_config,
            "dataset": {"id": x.dataset_id, "version_id": x.dataset_version_id, "version": x.dataset_version,
                        "content_hash": x.dataset_hash},
            "gate": {"id": x.gate_id, "version_id": x.gate_version_id, "content_hash": x.gate_hash},
            "suite": {"version_id": x.suite_version_id, "content_hash": x.suite_hash},
            "repeats": x.repeats, "max_runs": x.max_runs, "deadline_s": x.deadline_s,
            "pinned_runner_key_id": x.pinned_runner_key_id, "authorization": x.authorization,
            "created_by": x.created_by, "created_at": x.created_at, "approved_by": x.approved_by,
            "approved_at": x.approved_at,
            "runner": {"key_id": x.runner_key_id, "key_name": x.runner_key_name, "claimed_at": x.claimed_at,
                       "lease_expires_at": x.lease_expires_at, "reported": x.runner_reported},
            "evaluation": None if ev is None else {"id": ev.id, "status": ev.status, "status_reason": ev.status_reason,
                                                   "summary": ev.summary if ev.status in evs.TERMINAL and ev.summary
                                                   else evs.summarize(s, ev), "expected_runs": ev.expected_runs},
            "results": {"gate_verdict": {"verdict": x.gate_verdict, "verdict_id": x.verdict_id,
                                         "label": "E5 regression-gate verdict (authoritative, immutable)"},
                        "measured_outcome": x.measured_outcome, "measured_change": x.measured_change,
                        "regressions": x.regressions, "release_eligibility": x.release_eligibility,
                        "held_out_validated": False},
            "measure_rule": x.measure_rule, "concluded_by": x.concluded_by, "finished_at": x.finished_at,
            "isolation_note": "process isolation is a development guard, not a security boundary against hostile "
                              "agent code; the runner reports its isolation, AgentTrace does not verify it"}
