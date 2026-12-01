"""I5.2 and I5.3: human-reviewed release proposals, recorded releases and production feedback.

AgentTrace deploys nothing. A release proposal exists only for a held-out validation that PASSED; a person other
than its opener and the validation's creator approves it; the customer applies the change themselves (the
reproducible bundle, ``agenttrace-runner release-patch``, their own Git and GitHub credentials) and then records the
release. Production feedback reads the V3 traces agents already send and only ever *recommends* (rule
``PRODUCTION_RULE``); a rollback is again a person's recorded action.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.auth.principals import same_person
from app.core.config import get_settings
from app.core.ids import new_id
from app.db.models import (
    AgentEvalDefinitionVersion,
    HeldoutValidation,
    ImprovementExperiment,
    ImprovementProposal,
    PolicyFinding,
    ReleasedConfiguration,
    ReleaseProposal,
    RunMetric,
    Trace,
)
from app.improve import experiments as xp
from app.improve import validation as val
from app.v3.datasets import canonical_hash

BUNDLE_SCHEMA = "agenttrace.release-bundle/1"
PRODUCTION_RULE = "i5-production/1"
MIN_RUNS = 20
MAX_TRACES = 2000
LATENCY_FACTOR = 1.5
TERMINAL = ("REJECTED", "RELEASED", "WITHDRAWN")


class ReleaseError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _not_runner(auth: dict[str, Any]) -> None:
    if auth.get("key_type") == "runner" or auth.get("evaluate_only"):
        raise ReleaseError("forbidden", "runner keys cannot read or change releases", 403)


def _person(auth: dict[str, Any]) -> None:
    try:
        val.require_person(auth)
    except val.ValidationError as exc:
        raise ReleaseError(exc.code, exc.message, exc.status) from exc


def _lock_agent(s: Session, agent_id: str, source: str) -> None:
    """Serialize release and rollback records of one agent and source (the 'baseline is current' check)."""
    s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"i5-release:{agent_id}:{source}"})


def visible(s: Session, auth: dict[str, Any], rp: ReleaseProposal | None) -> bool:
    if rp is None or auth.get("key_type") == "runner" or auth.get("evaluate_only"):
        return False
    return val.visible(s, auth, s.get(HeldoutValidation, rp.validation_id))


def get(s: Session, auth: dict[str, Any], proposal_id: str, *, lock: bool = False) -> ReleaseProposal:
    rp = s.get(ReleaseProposal, proposal_id, with_for_update=lock)
    if not visible(s, auth, rp):
        raise ReleaseError("not_found", "release proposal not found", 404)
    assert rp is not None
    return rp


# ---- proposals --------------------------------------------------------------------------------------------------

def bundle_body(s: Session, rp: ReleaseProposal) -> dict[str, Any]:
    """Everything a reviewer and the customer's tooling need, as deterministic data (no review state). The surface
    spec is included so ``agenttrace-runner release-patch`` can recompute the candidate offline."""
    sv = s.get(AgentEvalDefinitionVersion, rp.surface_version_id)
    return {"schema": BUNDLE_SCHEMA, "agent_id": rp.agent_id, "source": rp.source,
            "baseline": rp.baseline_config, "candidate": rp.candidate_config, "ops": rp.ops, "patch": rp.patch,
            "surface": {"version_id": rp.surface_version_id, "content_hash": rp.surface_hash,
                        "spec": sv.spec if sv is not None else None},
            "provenance": rp.provenance,
            "note": "apply with your own tooling; AgentTrace never deploys. Verify the baseline hash before applying."}


def create(s: Session, auth: dict[str, Any], *, validation_id: str, idempotency_key: str,
           actor: str) -> tuple[ReleaseProposal, bool]:
    _not_runner(auth)
    _person(auth)
    if not xp._KEY.match(idempotency_key):
        raise ReleaseError("invalid_idempotency_key", "idempotency_key: 8-128 of letters, digits and _ . : -")
    digest = _digest({"validation": validation_id})
    existing = s.scalar(select(ReleaseProposal).where(ReleaseProposal.idempotency_key == idempotency_key))
    if existing is not None:
        if existing.request_digest != digest or not visible(s, auth, existing):
            raise ReleaseError("idempotency_conflict", "this idempotency key was used for another proposal", 409)
        return existing, False
    try:
        v = val.get(s, auth, validation_id, lock=True)
    except val.ValidationError as exc:
        raise ReleaseError(exc.code, exc.message, exc.status) from exc
    if v.status != "DECIDED" or v.decision != "PASS":
        raise ReleaseError("validation_not_passed", "a release proposal needs a held-out validation that PASSED "
                           f"(this one is {v.status}, decision {v.decision})", 409)
    if s.scalar(select(ReleaseProposal.id).where(ReleaseProposal.validation_id == v.id)) is not None:
        raise ReleaseError("proposal_exists", "this validation already has a release proposal", 409)
    src = s.get(ImprovementExperiment, v.source_experiment_id)
    hx = s.get(ImprovementExperiment, v.experiment_id) if v.experiment_id else None
    p = s.get(ImprovementProposal, v.proposal_id)
    assert src is not None and hx is not None and p is not None
    provenance = {"diagnosis_id": src.diagnosis_id, "generation_id": src.generation_id, "proposal_id": p.id,
                  "proposal_hash": src.proposal_hash, "proposal_author": src.proposal_author,
                  "proposal_approved_by": src.proposal_approved_by, "loop_id": v.loop_id,
                  "improvement_experiment": {"id": src.id, "verdict_id": src.verdict_id, "gate_verdict": src.gate_verdict,
                                             "measured_outcome": src.measured_outcome,
                                             "dataset_version_id": src.dataset_version_id,
                                             "approved_by": src.approved_by},
                  "validation": {"id": v.id, "rule": v.rule, "decision": v.decision, "decided_at": v.decided_at,
                                 "experiment_id": hx.id, "verdict_id": hx.verdict_id, "approved_by": hx.approved_by,
                                 "holdout_dataset_version_id": v.dataset_version_id,
                                 "holdout_dataset_hash": v.dataset_hash, "detail": v.decision_detail},
                  "gate": {"version_id": v.gate_version_id, "content_hash": v.gate_hash}}
    rp = ReleaseProposal(
        id=new_id(), validation_id=v.id, agent_id=v.agent_id, source=v.source, baseline_config=v.baseline_config,
        baseline_hash=v.baseline_hash, candidate_config=v.candidate_config, candidate_hash=v.candidate_hash,
        surface_version_id=src.surface_version_id, surface_hash=src.surface_hash, ops=src.ops, patch=p.patch,
        provenance=json.loads(json.dumps(provenance, default=str)), bundle_hash="", status="PROPOSED",
        created_by=actor[:64], idempotency_key=idempotency_key, request_digest=digest, created_at=_now())
    rp.bundle_hash = canonical_hash(bundle_body(s, rp))
    s.add(rp)
    s.flush()
    return rp, True


def review(s: Session, auth: dict[str, Any], proposal_id: str, *, decision: str, actor: str,
           note: str | None) -> tuple[ReleaseProposal, bool]:
    _not_runner(auth)
    rp = get(s, auth, proposal_id, lock=True)
    want = "APPROVED" if decision == "approve" else "REJECTED"
    if rp.status != "PROPOSED":
        if rp.status == want or (want == "APPROVED" and rp.status in ("RELEASED", "WITHDRAWN")):
            return rp, False
        raise ReleaseError("already_reviewed", f"the release proposal is {rp.status}", 409)
    v = s.get(HeldoutValidation, rp.validation_id)
    assert v is not None
    if want == "APPROVED":
        involved = same_person(s, actor, rp.created_by) or same_person(s, actor, v.created_by)
        if involved and (auth.get("mode") == "oidc" or not get_settings().allow_self_approval):
            raise ReleaseError("self_approval", "a release is approved by someone other than the person who opened "
                               "the proposal or created the validation", 403)
    rp.status, rp.reviewed_by, rp.reviewed_at = want, actor[:64], _now()
    rp.review_note = (note or "")[:2000] or None
    return rp, True


def _current(s: Session, agent_id: str, source: str) -> ReleasedConfiguration | None:
    return s.scalar(select(ReleasedConfiguration).where(ReleasedConfiguration.agent_id == agent_id,
                                                        ReleasedConfiguration.source == source)
                    .order_by(ReleasedConfiguration.released_at.desc(), ReleasedConfiguration.id.desc()).limit(1))


def record_released(s: Session, auth: dict[str, Any], proposal_id: str, *, config_hash: str, actor: str,
                    note: str | None) -> tuple[ReleaseProposal, ReleasedConfiguration, bool]:
    """A person states that they applied this approved change. Nothing is deployed by AgentTrace."""
    _not_runner(auth)
    _person(auth)
    rp = get(s, auth, proposal_id, lock=True)
    _lock_agent(s, rp.agent_id, rp.source)
    if rp.status == "RELEASED":
        rc = s.scalar(select(ReleasedConfiguration).where(ReleasedConfiguration.release_proposal_id == rp.id))
        assert rc is not None
        return rp, rc, False
    if rp.status != "APPROVED":
        raise ReleaseError("not_approved", f"only an APPROVED release can be recorded (this one is {rp.status})", 409)
    if config_hash != rp.candidate_hash:
        raise ReleaseError("hash_mismatch", "the deployed configuration's hash is not the approved candidate's", 409,
                           details={"expected": rp.candidate_hash, "got": config_hash})
    cur = _current(s, rp.agent_id, rp.source)
    if cur is not None and cur.config_hash != rp.baseline_hash:
        raise ReleaseError("baseline_not_current", "the configuration recorded as released is not this proposal's "
                           "baseline, so the reviewed change is not what would be applied", 409,
                           details={"current": cur.config_hash, "baseline": rp.baseline_hash})
    now = _now()
    rc = ReleasedConfiguration(id=new_id(), kind="release", agent_id=rp.agent_id, source=rp.source,
                               release_proposal_id=rp.id, config=rp.candidate_config, config_hash=rp.candidate_hash,
                               previous_config_hash=rp.baseline_hash, released_by=actor[:64],
                               note=(note or "")[:2000] or None, released_at=now)
    s.add(rc)
    rp.status, rp.closed_by, rp.closed_at, rp.close_note = "RELEASED", actor[:64], now, (note or "")[:2000] or None
    s.flush()
    return rp, rc, True


def withdraw(s: Session, auth: dict[str, Any], proposal_id: str, *, actor: str, note: str | None) -> tuple[
        ReleaseProposal, bool]:
    _not_runner(auth)
    rp = get(s, auth, proposal_id, lock=True)
    if rp.status == "WITHDRAWN":
        return rp, False
    if rp.status != "APPROVED":
        raise ReleaseError("not_approved", f"only an APPROVED, unreleased proposal can be withdrawn ({rp.status})", 409)
    rp.status, rp.closed_by, rp.closed_at, rp.close_note = "WITHDRAWN", actor[:64], _now(), (note or "")[:2000] or None
    return rp, True


def released_visible(s: Session, auth: dict[str, Any], rc: ReleasedConfiguration | None) -> bool:
    if rc is None:
        return False
    if rc.release_proposal_id is not None:
        return visible(s, auth, s.get(ReleaseProposal, rc.release_proposal_id))
    undone = s.get(ReleasedConfiguration, rc.rolled_back_id) if rc.rolled_back_id else None
    return undone is not None and released_visible(s, auth, undone)


def get_released(s: Session, auth: dict[str, Any], released_id: str) -> ReleasedConfiguration:
    _not_runner(auth)
    rc = s.get(ReleasedConfiguration, released_id)
    if not released_visible(s, auth, rc):
        raise ReleaseError("not_found", "released configuration not found", 404)
    assert rc is not None
    return rc


def record_rollback(s: Session, auth: dict[str, Any], released_id: str, *, actor: str,
                    note: str | None) -> tuple[ReleasedConfiguration, bool]:
    """A person states that they restored the configuration this release replaced. Nothing is deployed."""
    _person(auth)
    rc = get_released(s, auth, released_id)
    _lock_agent(s, rc.agent_id, rc.source)
    if rc.kind != "release":
        raise ReleaseError("not_a_release", "only a release can be rolled back", 409)
    done = s.scalar(select(ReleasedConfiguration).where(ReleasedConfiguration.rolled_back_id == rc.id))
    if done is not None:
        return done, False
    cur = _current(s, rc.agent_id, rc.source)
    if cur is None or cur.id != rc.id:
        raise ReleaseError("not_current", "only the configuration currently recorded as released can be rolled back", 409)
    rp = s.get(ReleaseProposal, rc.release_proposal_id)
    assert rp is not None
    back = ReleasedConfiguration(id=new_id(), kind="rollback", agent_id=rc.agent_id, source=rc.source,
                                 release_proposal_id=None, rolled_back_id=rc.id, config=rp.baseline_config,
                                 config_hash=rc.previous_config_hash, previous_config_hash=rc.config_hash,
                                 released_by=actor[:64], note=(note or "")[:2000] or None, released_at=_now())
    s.add(back)
    s.flush()
    return back, True


# ---- production feedback ----------------------------------------------------------------------------------------

def _traces(s: Session, rc_agent: str, source: str, config_hash: str, *, after: datetime | None,
            before: datetime | None) -> tuple[list[Trace], dict[str, int]]:
    """Live V3 runs of this agent and source that ran this configuration: by the full ``config_hash`` the SDK sent,
    or by ``config_version`` = the hash's first 16 characters (labelled). Synthetic faults are excluded."""
    full = Trace.attributes[("v3", "config_hash")].as_string()
    short = Trace.attributes[("v3", "config_version")].as_string()
    q = select(Trace).where(Trace.agent_id == rc_agent, Trace.source == source, Trace.environment == "live",
                            Trace.synthetic_fault.is_(None),
                            (full == config_hash) | (full.is_(None) & (short == config_hash[:16])))
    if after is not None:
        q = q.where(Trace.started_at >= after)
    if before is not None:
        q = q.where(Trace.started_at < before)
    rows = list(s.scalars(q.order_by(Trace.started_at.desc()).limit(MAX_TRACES)))
    basis = {"exact": 0, "prefix": 0}
    for t in rows:
        basis["exact" if ((t.attributes or {}).get("v3") or {}).get("config_hash") else "prefix"] += 1
    return rows, basis


def _side(s: Session, traces: list[Trace], basis: dict[str, int]) -> dict[str, Any]:
    ids = [t.id for t in traces]
    done = [t for t in traces if t.status != "RUNNING"]
    errors = sum(1 for t in done if t.status in ("FAILED", "TIMED_OUT"))
    lat = sorted(float(t.duration_ms) for t in done if t.duration_ms is not None)
    findings = 0
    if ids:
        findings = int(s.scalar(select(func.count(func.distinct(PolicyFinding.trace_id))).where(
            PolicyFinding.trace_id.in_(ids), PolicyFinding.result == "FAIL",
            PolicyFinding.severity.in_(("high", "critical")), PolicyFinding.superseded_at.is_(None))) or 0)
    evals = list(s.scalars(select(RunMetric).where(RunMetric.trace_id.in_(ids), RunMetric.kind == "evaluation",
                                                   RunMetric.passed.is_not(None)))) if ids else []
    incomplete = sum(1 for t in done if t.telemetry_status == "incomplete")
    n = len(done)
    return {"runs": n, "match_basis": basis, "errors": errors, "error_rate": round(errors / n, 4) if n else None,
            "runs_with_high_severity_policy_fail": findings,
            "safety_rate": round(findings / n, 4) if n else None,
            "quality": {"evaluations": len(evals), "pass_rate": round(sum(1 for e in evals if e.passed) / len(evals), 4)
                        if evals else None, "label": "SDK-recorded evaluations" if evals else "not measured"},
            "latency_ms": {"median": lat[len(lat) // 2] if lat else None,
                           "p90": lat[min(len(lat) - 1, int(0.9 * len(lat)))] if lat else None},
            "telemetry_incomplete": incomplete}


def _two_proportion_p(x1: int, n1: int, x2: int, n2: int) -> float | None:
    """One-sided p-value that rate 1 > rate 2 (pooled z-test)."""
    if not n1 or not n2:
        return None
    p = (x1 + x2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return None if x1 / n1 == x2 / n2 else 0.0
    z = (x1 / n1 - x2 / n2) / se
    return round(0.5 * math.erfc(z / math.sqrt(2)), 6)


def signals(s: Session, auth: dict[str, Any], released_id: str) -> dict[str, Any]:
    """Rule i5-production/1: the released configuration since its release vs the configuration it replaced, before
    the release. Recommendations only; nothing is changed."""
    rc = get_released(s, auth, released_id)
    nxt = s.scalar(select(ReleasedConfiguration.released_at).where(
        ReleasedConfiguration.agent_id == rc.agent_id, ReleasedConfiguration.source == rc.source,
        ReleasedConfiguration.released_at > rc.released_at).order_by(ReleasedConfiguration.released_at).limit(1))
    cur_t, cur_b = _traces(s, rc.agent_id, rc.source, rc.config_hash, after=rc.released_at, before=nxt)
    prev_t, prev_b = _traces(s, rc.agent_id, rc.source, rc.previous_config_hash, after=None, before=rc.released_at)
    cur, prev = _side(s, cur_t, cur_b), _side(s, prev_t, prev_b)
    found: list[dict[str, Any]] = []
    enough = cur["runs"] >= MIN_RUNS and prev["runs"] >= MIN_RUNS
    if cur["runs_with_high_severity_policy_fail"] and (cur["safety_rate"] or 0) > (prev["safety_rate"] or 0):
        found.append({"code": "safety_findings", "severity": "high",
                      "message": f"{cur['runs_with_high_severity_policy_fail']} production run(s) of the released "
                                 "configuration have a high or critical policy FAIL, more often than before"})
    if enough:
        p = _two_proportion_p(cur["errors"], cur["runs"], prev["errors"], prev["runs"])
        if p is not None and p < 0.05 and (cur["error_rate"] or 0) > (prev["error_rate"] or 0):
            found.append({"code": "error_rate_increase", "severity": "high",
                          "message": f"error rate {cur['error_rate']} vs {prev['error_rate']} before (one-sided p={p})"})
        cm, pm = cur["latency_ms"]["median"], prev["latency_ms"]["median"]
        if cm is not None and pm and cm > LATENCY_FACTOR * pm:
            found.append({"code": "latency_increase", "severity": "medium",
                          "message": f"median latency {cm:.0f} ms vs {pm:.0f} ms before (> {LATENCY_FACTOR}x)"})
    if cur["telemetry_incomplete"] and cur["runs"] and cur["telemetry_incomplete"] / cur["runs"] > 0.1:
        found.append({"code": "telemetry_incomplete", "severity": "medium",
                      "message": f"{cur['telemetry_incomplete']} of {cur['runs']} runs have incomplete telemetry"})
    codes = {f["code"] for f in found}
    if codes & {"safety_findings", "error_rate_increase"}:
        rec = {"action": "consider_rollback", "to_config_hash": rc.previous_config_hash,
               "message": "a person should review these runs and consider restoring the previous configuration "
                          "(record it with POST /released-configurations/{id}/rollback after doing so)"}
    elif codes:
        rec = {"action": "investigate", "message": "review the flagged runs; no rollback is indicated yet"}
    elif not enough:
        rec = {"action": "insufficient_data", "message": f"at least {MIN_RUNS} production runs on each side are "
                                                         "needed for the error and latency signals"}
    else:
        rec = {"action": "no_action", "message": "no regression signal under i5-production/1"}
    return {"released_configuration_id": rc.id, "kind": rc.kind, "agent_id": rc.agent_id, "source": rc.source,
            "config_hash": rc.config_hash, "previous_config_hash": rc.previous_config_hash,
            "released_at": rc.released_at, "window_end": nxt, "rule": PRODUCTION_RULE, "min_runs": MIN_RUNS,
            "released": cur, "previous": prev, "signals": found, "recommendation": rec,
            "labels": {"traces": "live V3 runs of this agent and source; matched by the SDK's config_hash (exact) or "
                                 "config_version = first 16 hex (prefix); synthetic faults excluded",
                       "recommendation": "a recommendation only; AgentTrace changes nothing"}}


# ---- serialization ----------------------------------------------------------------------------------------------

def to_json(s: Session, rp: ReleaseProposal) -> dict[str, Any]:
    rc = s.scalar(select(ReleasedConfiguration).where(ReleasedConfiguration.release_proposal_id == rp.id))
    return {"id": rp.id, "status": rp.status, "validation_id": rp.validation_id, "agent_id": rp.agent_id,
            "source": rp.source, "baseline_config": rp.baseline_config, "baseline_hash": rp.baseline_hash,
            "candidate_config": rp.candidate_config, "candidate_hash": rp.candidate_hash, "ops": rp.ops,
            "patch": rp.patch, "provenance": rp.provenance, "bundle_hash": rp.bundle_hash,
            "created_by": rp.created_by, "created_at": rp.created_at, "reviewed_by": rp.reviewed_by,
            "review_note": rp.review_note, "reviewed_at": rp.reviewed_at, "closed_by": rp.closed_by,
            "close_note": rp.close_note, "closed_at": rp.closed_at,
            "released_configuration_id": rc.id if rc else None,
            "labels": {"deploy": "AgentTrace never deploys: apply the approved change yourself, then record it"}}


def released_json(rc: ReleasedConfiguration) -> dict[str, Any]:
    return {"id": rc.id, "kind": rc.kind, "agent_id": rc.agent_id, "source": rc.source,
            "release_proposal_id": rc.release_proposal_id, "rolled_back_id": rc.rolled_back_id,
            "config": rc.config, "config_hash": rc.config_hash, "previous_config_hash": rc.previous_config_hash,
            "released_by": rc.released_by, "note": rc.note, "released_at": rc.released_at}


def bundle(s: Session, rp: ReleaseProposal) -> dict[str, Any]:
    body = bundle_body(s, rp)
    if canonical_hash(body) != rp.bundle_hash:
        raise ReleaseError("bundle_changed", "the release's pinned inputs no longer reproduce its bundle hash", 409)
    approval = None if rp.reviewed_by is None or rp.status not in ("APPROVED", "RELEASED") else {
        "approved_by": rp.reviewed_by, "approved_at": rp.reviewed_at, "note": rp.review_note}
    return {**body, "bundle_hash": rp.bundle_hash, "status": rp.status, "approval": approval}
