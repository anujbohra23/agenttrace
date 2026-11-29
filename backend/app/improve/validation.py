"""I5.1: held-out validation of one candidate that passed E5 on the improvement set.

A validation pins a source experiment (COMPLETED, ``purpose = improvement``, E5 PASS on the improvement set, no new
safety failure), its baseline and candidate, and one version of a dataset with the immutable ``holdout`` role (same
agent and source, disjoint from the improvement dataset). Its run is an ordinary I3 experiment with
``purpose = holdout_validation``, created in CREATED state: a person other than its creator must approve it (I3's
self-approval rule), and the customer's runner executes it like any experiment. Nothing creates or approves one
automatically.

* **One use:** the first time a runner claims a validation's experiment, the held-out version is *consumed*; no other
  validation may ever use it (checked under the dataset version's row lock). A validation cancelled before any claim
  consumed nothing.
* **Decision** (``RULE``), once, from the held-out E5 verdict and I3's measurement (see ``decide``). A development-set
  PASS is only the entry ticket: it is never copied into the held-out result. A FAIL is kept forever.
* **No leakage:** held-out experiments never belong to a loop, never seed one, are never diagnosed (I1 refuses holdout
  evaluations), and their results are never put into a model prompt.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import (
    AgentDataset,
    AgentDatasetRole,
    AgentDatasetVersion,
    AgentEvalDefinitionVersion,
    AgentGateVerdict,
    HeldoutValidation,
    ImprovementExperiment,
)
from app.improve import experiments as xp

RULE = "i5-validate/1"
PURPOSE = "holdout_validation"
OPEN = ("PENDING", "RUNNING")


class ValidationError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _input_hash(case: dict[str, Any]) -> str:
    return _digest(case.get("input"))


def consumed_inputs(s: Session, agent_id: str, source: str) -> set[str]:
    """Input hashes of every held-out case of this agent and source that a runner has already read (a consumed
    validation). These cases are spent: no later validation may use them again under a new version or dataset, and
    no improvement experiment or diagnosis may use them (that would tune against held-out data)."""
    ids = list(s.scalars(select(HeldoutValidation.dataset_version_id).where(
        HeldoutValidation.agent_id == agent_id, HeldoutValidation.source == source,
        HeldoutValidation.consumed_at.is_not(None))))
    out: set[str] = set()
    for dv in s.scalars(select(AgentDatasetVersion).where(AgentDatasetVersion.id.in_(ids))) if ids else []:
        out |= {_input_hash(c) for c in dv.cases}
    return out


def spent_cases(s: Session, agent_id: str, source: str, cases: list[dict[str, Any]]) -> list[str]:
    """Ids of the given cases whose input is a consumed held-out case of this agent and source."""
    used = consumed_inputs(s, agent_id, source)
    return sorted(str(c.get("id")) for c in cases if _input_hash(c) in used)


def require_person(auth: dict[str, Any]) -> None:
    """In an oidc deployment every I5 decision is made by a signed-in person, never an API key, so the approval rules
    always compare people. The deployment's mode decides, not the request's: an API key used in an oidc deployment
    authenticates with ``mode = token``."""
    if get_settings().auth_mode == "oidc" and not auth.get("user_id"):
        raise ValidationError("person_required", "in oidc mode this action needs a signed-in user, not an API key", 403)


def visible(s: Session, auth: dict[str, Any], v: HeldoutValidation | None) -> bool:
    if v is None or auth.get("key_type") == "runner" or auth.get("evaluate_only"):
        return False
    return xp.visible(s, auth, s.get(ImprovementExperiment, v.source_experiment_id))


def get(s: Session, auth: dict[str, Any], validation_id: str, *, lock: bool = False) -> HeldoutValidation:
    v = s.get(HeldoutValidation, validation_id, with_for_update=lock)
    if not visible(s, auth, v):
        raise ValidationError("not_found", "validation not found", 404)
    assert v is not None
    return v


# ---- create -----------------------------------------------------------------------------------------------------

def create(s: Session, auth: dict[str, Any], *, source_experiment_id: str, dataset_id: str,
           dataset_version: int | None, idempotency_key: str, actor: str) -> tuple[HeldoutValidation, bool]:
    if auth.get("key_type") == "runner" or auth.get("evaluate_only"):
        raise ValidationError("forbidden", "runner keys cannot create held-out validations", 403)
    require_person(auth)
    if not xp._KEY.match(idempotency_key):
        raise ValidationError("invalid_idempotency_key", "idempotency_key: 8-128 of letters, digits and _ . : -")
    digest = _digest({"source": source_experiment_id, "dataset": dataset_id, "version": dataset_version})
    existing = s.scalar(select(HeldoutValidation).where(HeldoutValidation.idempotency_key == idempotency_key))
    if existing is not None:
        if existing.request_digest != digest or not visible(s, auth, existing):
            raise ValidationError("idempotency_conflict", "this idempotency key was used for another validation", 409)
        return existing, False
    src = s.get(ImprovementExperiment, source_experiment_id)
    if not xp.visible(s, auth, src):
        raise ValidationError("not_found", "source experiment not found", 404)
    assert src is not None
    if src.purpose != "improvement":
        raise ValidationError("not_an_improvement_experiment", "only an improvement-set experiment can be validated "
                              "(a held-out validation is never the source of another)", 409)
    if src.status != "COMPLETED" or src.gate_verdict != "PASS" or src.verdict_id is None:
        raise ValidationError("source_not_passed", "a held-out validation starts from a COMPLETED experiment with an "
                              f"E5 PASS on the improvement set (this one is {src.status}, "
                              f"verdict {src.gate_verdict})", 409)
    if any(r.get("code") == "new_safety_failure" for r in src.regressions or []):
        raise ValidationError("source_unsafe", "the candidate introduced a new safety failure", 409)
    ds = s.get(AgentDataset, dataset_id)
    if ds is None or (ds.agent_id, ds.source) != (src.agent_id, src.source):
        raise ValidationError("not_found", "dataset not found for this agent", 404)
    role = s.get(AgentDatasetRole, ds.id)
    if role is None or role.role != "holdout":
        raise ValidationError("not_holdout", "held-out validation needs a dataset with the holdout role "
                              "(POST /api/v3/datasets/{id}/role); it can never be revoked", 409)
    if ds.id == src.dataset_id:
        raise ValidationError("holdout_overlap", "the held-out dataset is the improvement dataset", 409)
    q = select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == ds.id)
    q = q.where(AgentDatasetVersion.version == dataset_version) if dataset_version is not None else \
        q.order_by(AgentDatasetVersion.version.desc()).limit(1)
    dv = s.scalar(q.with_for_update())  # serializes every validation of this held-out version
    if dv is None:
        raise ValidationError("not_found", "dataset version not found", 404)
    improve = s.get(AgentDatasetVersion, src.dataset_version_id)
    assert improve is not None
    ids = {c.get("id") for c in improve.cases} & {c.get("id") for c in dv.cases}
    inputs = {_input_hash(c) for c in improve.cases} & {_input_hash(c) for c in dv.cases}
    if ids or inputs:
        raise ValidationError("holdout_overlap", "the held-out version shares cases with the improvement dataset "
                              "(same case id or same input); it would not be held out", 409,
                              details={"case_ids": sorted(str(i) for i in ids)[:20], "shared_inputs": len(inputs)})
    prior = list(s.scalars(select(HeldoutValidation).where(HeldoutValidation.dataset_version_id == dv.id)))
    consumed = [p.id for p in prior if p.consumed_at is not None]
    if consumed:
        raise ValidationError("holdout_consumed", "this held-out version was already used for a validation; validating "
                              "again needs a new held-out version (new cases), so nothing is tuned against it", 409,
                              details={"validations": consumed})
    reused = spent_cases(s, ds.agent_id, ds.source, dv.cases)
    if reused:
        raise ValidationError("holdout_consumed", "this held-out version repeats cases another validation already "
                              "used (same input); held-out cases are used once, whatever version or dataset they "
                              "are in", 409, details={"case_ids": reused[:20], "count": len(reused)})
    pending = [p.id for p in prior if p.status in OPEN]
    if pending:
        raise ValidationError("validation_exists", "another validation of this held-out version is pending; cancel it "
                              "first", 409, details={"validations": pending})
    gv = s.get(AgentEvalDefinitionVersion, src.gate_version_id)
    assert gv is not None
    vid = new_id()
    try:
        x, _ = xp.create(s, auth, proposal_id=src.proposal_id, gate_id=src.gate_id, gate_version=gv.version,
                         dataset_id=ds.id, dataset_version=dv.version, repeats=src.repeats, deadline_s=src.deadline_s,
                         max_runs=None, runner_key_id=None, idempotency_key=f"holdout-{vid}", actor=actor,
                         purpose=PURPOSE, validation_id=vid)
    except xp.ExperimentError as exc:
        raise ValidationError(exc.code, exc.message, exc.status, exc.details) from exc
    if x.candidate_config["config_hash"] != src.candidate_config["config_hash"] or \
            x.baseline_config["config_hash"] != src.baseline_config["config_hash"]:
        raise ValidationError("candidate_changed", "the recomputed candidate differs from the validated one", 409)
    from app.improve import loops

    now = _now()
    v = HeldoutValidation(
        id=vid, agent_id=src.agent_id, source=src.source, source_experiment_id=src.id, source_verdict_id=src.verdict_id,
        loop_id=loops.loop_of_experiment(s, src), proposal_id=src.proposal_id, baseline_config=src.baseline_config,
        baseline_hash=src.baseline_config["config_hash"], candidate_config=src.candidate_config,
        candidate_hash=src.candidate_config["config_hash"], improvement_dataset_version_id=src.dataset_version_id,
        dataset_id=ds.id, dataset_version_id=dv.id, dataset_version=dv.version, dataset_hash=dv.content_hash,
        case_count=dv.case_count, gate_id=src.gate_id, gate_version_id=src.gate_version_id, gate_hash=src.gate_hash,
        repeats=src.repeats, rule=RULE, experiment_id=x.id, status="PENDING", created_by=actor[:64],
        idempotency_key=idempotency_key, request_digest=digest, created_at=now, updated_at=now)
    s.add(v)
    s.flush()
    return v, True


# ---- lifecycle (called by I3 on every state change of a held-out experiment, in the same transaction) ------------

def after_experiment(s: Session, x: ImprovementExperiment) -> None:
    if x.purpose != PURPOSE or x.validation_id is None:
        return
    v = s.get(HeldoutValidation, x.validation_id, with_for_update=True)
    if v is None or v.status in ("DECIDED", "CANCELLED"):
        return
    now = _now()
    if x.claimed_at is not None and v.consumed_at is None:
        v.consumed_at, v.status = x.claimed_at, "RUNNING"  # the runner read the held-out cases
    if x.status == "CANCELLED" and v.consumed_at is None:
        v.status = "CANCELLED"
    elif x.status in xp.TERMINAL:
        verdict = s.get(AgentGateVerdict, x.verdict_id) if x.verdict_id else None
        v.decision, v.decision_reasons, v.decision_detail = decide(x, verdict)
        v.status, v.decided_at = "DECIDED", now
    v.updated_at = now


def decide(x: ImprovementExperiment, verdict: AgentGateVerdict | None) -> tuple[str, list[dict[str, str]],
                                                                               dict[str, Any]]:
    """Rule i5-validate/1. PASS only if every requirement holds; FAIL on an E5 FAIL, any candidate safety failure or a
    measured regression; INCONCLUSIVE otherwise (including any run that did not complete)."""
    reasons: list[dict[str, str]] = []
    mc = x.measured_change or {}
    cmp = mc.get("comparison") or {}
    cand, base = mc.get("candidate") or {}, mc.get("baseline") or {}
    codes = {r["code"] for r in (verdict.reasons if verdict else [])}

    def need(code: str, ok: bool, message: str, kind: str) -> None:
        if not ok:
            reasons.append({"code": code, "kind": kind, "message": message})
    need("not_completed", x.status == "COMPLETED", f"the held-out run did not complete ({x.status}: "
         f"{(x.status_reason or '')[:200]})", "inconclusive")
    need("gate_fail", x.gate_verdict != "FAIL", "the E5 gate FAILED on the held-out set", "fail")
    need("gate_inconclusive", x.gate_verdict != "INCONCLUSIVE" and x.gate_verdict is not None,
         f"the E5 gate is {x.gate_verdict or 'missing'} on the held-out set", "inconclusive")
    safety = (cand.get("safety_failures") or {}).get("cases")
    need("safety_failure", safety == 0, f"the candidate failed a safety evaluator in {safety} held-out case(s); "
         "release requires zero", "fail" if safety else "inconclusive")
    need("regressed", x.measured_outcome != "REGRESSED", "the candidate measurably regressed on the held-out set",
         "fail")
    gaps = sum(int((side.get("evidence") or {}).get(k) or 0) for side in (base, cand)
               for k in ("missing", "unverified", "not_executed"))
    need("evidence_incomplete", bool(mc) and gaps == 0, f"{gaps} held-out run(s) are missing, unverified or not "
         "executed", "inconclusive")
    need("insufficient_pairs", "insufficient_pairs" not in codes and bool(cmp.get("ci")),
         "too few paired held-out cases for a confidence bound", "inconclusive")
    need("no_significant_improvement", x.measured_outcome == "IMPROVED",
         f"no statistically significant improvement on the held-out set (measured {x.measured_outcome}; mean change "
         f"{cmp.get('mean_delta')}, 95% CI {cmp.get('ci')}); release requires a CI lower bound above 0",
         "inconclusive")
    decision = "PASS" if not reasons else "FAIL" if any(r["kind"] == "fail" for r in reasons) else "INCONCLUSIVE"
    detail = {"rule": RULE, "experiment_id": x.id, "experiment_status": x.status, "gate_verdict": x.gate_verdict,
              "gate_verdict_id": x.verdict_id, "measured_outcome": x.measured_outcome,
              "mean_delta": cmp.get("mean_delta"), "ci": cmp.get("ci"), "paired_cases": cmp.get("paired_cases"),
              "candidate_safety_cases": safety, "evidence_gaps": gaps,
              "label": "held-out decision under i5-validate/1 (independent of the improvement-set result)"}
    return decision, reasons, detail


def cancel(s: Session, auth: dict[str, Any], validation_id: str, *, actor: str, note: str | None) -> tuple[
        HeldoutValidation, bool]:
    if auth.get("key_type") == "runner":
        raise ValidationError("forbidden", "runner keys cannot cancel validations", 403)
    v = get(s, auth, validation_id)
    if v.status in ("DECIDED", "CANCELLED"):
        return v, False
    try:
        x, changed = xp.cancel(s, auth, str(v.experiment_id), actor=actor, reason=note or "validation cancelled")
    except xp.ExperimentError as exc:
        raise ValidationError(exc.code, exc.message, exc.status) from exc
    after_experiment(s, x)
    return v, changed


# ---- serialization ----------------------------------------------------------------------------------------------

def to_json(s: Session, v: HeldoutValidation) -> dict[str, Any]:
    x = s.get(ImprovementExperiment, v.experiment_id) if v.experiment_id else None
    src = s.get(ImprovementExperiment, v.source_experiment_id)
    return {
        "id": v.id, "status": v.status, "agent_id": v.agent_id, "source": v.source, "rule": v.rule,
        "source_experiment": None if src is None else {
            "id": src.id, "gate_verdict": src.gate_verdict, "verdict_id": src.verdict_id,
            "measured_outcome": src.measured_outcome, "dataset_version_id": src.dataset_version_id,
            "label": "improvement-set result (selection-biased; the entry ticket, not evidence of generalization)"},
        "loop_id": v.loop_id, "proposal_id": v.proposal_id, "baseline_config": v.baseline_config,
        "baseline_hash": v.baseline_hash, "candidate_config": v.candidate_config, "candidate_hash": v.candidate_hash,
        "holdout": {"dataset_id": v.dataset_id, "version_id": v.dataset_version_id, "version": v.dataset_version,
                    "content_hash": v.dataset_hash, "cases": v.case_count, "consumed_at": v.consumed_at,
                    "rule": "one use: consumed when a runner first claims the validation's experiment"},
        "gate": {"id": v.gate_id, "version_id": v.gate_version_id, "content_hash": v.gate_hash},
        "repeats": v.repeats,
        "experiment": None if x is None else {"id": x.id, "status": x.status, "status_reason": x.status_reason,
                                              "approved_by": x.approved_by, "created_by": x.created_by,
                                              "gate_verdict": x.gate_verdict, "verdict_id": x.verdict_id,
                                              "measured_outcome": x.measured_outcome, "evaluation_id": x.evaluation_id},
        "decision": v.decision, "decision_reasons": v.decision_reasons, "decision_detail": v.decision_detail,
        "decided_at": v.decided_at, "created_by": v.created_by, "created_at": v.created_at, "updated_at": v.updated_at,
        "release_eligible": v.decision == "PASS",
        "labels": {"decision": f"held-out decision ({RULE}); PASS needs E5 PASS, zero safety failures, complete "
                               "evidence and a 95% CI lower bound above 0",
                   "release": "a PASS allows a release proposal; a person still reviews and approves it"}}
