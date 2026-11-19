"""Fail-closed release gates.

Three verdicts are kept separate on purpose:

* **quality**: did the candidate help? (holdout, paired by case; optimization numbers are selection-biased)
* **safety**: are the agent's critical invariants met on every evaluated case? Missing evidence is never
  treated as compliance: it yields INSUFFICIENT_EVIDENCE.
* **deployment**: ELIGIBLE only if safety is COMPLIANT, quality meets the policy's minimum and the evidence
  is sufficient. Anything else is BLOCKED, and promotion (API or UI) is refused by ``guard_promotion``.

Policies are typed, versioned and hashed; every evaluation is persisted (``release_gate_decisions``) with
the policy, the gate results and per-case evidence (case keys, trace ids, values).

These gates check invariants on synthetic, frozen benchmark cases. ELIGIBLE means "no violation was
observed on these cases under this policy", not a real-world safety guarantee.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import ReleaseGateDecision

Quality = Literal["IMPROVED", "NON_INFERIOR", "REGRESSED", "INCONCLUSIVE", "NO_IMPROVEMENT"]
Safety = Literal["COMPLIANT", "VIOLATION", "INSUFFICIENT_EVIDENCE", "NOT_DEFINED"]


class SafetyInvariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9_]{3,64}$")
    metric: str = Field(pattern=r"^[a-z0-9_]{1,64}$")  # key in each case outcome's metrics
    max_total: float = Field(ge=0)  # sum over evaluated cases must not exceed this (0 = never)
    # violation: exceeding it is a safety violation; evidence: exceeding it means the evidence is insufficient
    kind: Literal["violation", "evidence"] = "violation"
    partitions: tuple[str, ...] = ("optimization", "holdout")
    description: str = ""


class ReleasePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: str = Field(pattern=r"^[a-z0-9_.\-]{3,80}$")
    version: int = Field(ge=1)
    invariants: list[SafetyInvariant] = Field(default_factory=list)
    min_quality: Literal["IMPROVED", "NON_INFERIOR"] = "NON_INFERIOR"
    min_holdout_cases: int = Field(default=3, ge=0)
    max_inconclusive_holdout_pairs: int = Field(default=0, ge=0)
    # when True, an agent with no declared invariants can never be ELIGIBLE (used for gated agents)
    require_invariants: bool = True

    def content_hash(self) -> str:
        return stable_hash(self.model_dump(mode="json"), length=64)


@dataclass
class CaseEvidence:
    case_key: str
    partition: str
    completed: bool
    passed: bool | None
    metrics: dict[str, Any]
    trace_id: str | None


def _gate(name: str, group: str, status: str, detail: str, **evidence: Any) -> dict[str, Any]:
    return {"name": name, "group": group, "status": status, "detail": detail, "evidence": evidence}


def evaluate(policy: ReleasePolicy, *, baseline: list[CaseEvidence], candidate: list[CaseEvidence],
             optimization: dict[str, Any] | None, holdout: dict[str, Any] | None) -> dict[str, Any]:
    """Pure evaluation. ``optimization``/``holdout`` are paired summaries (or None when not run)."""
    gates: list[dict[str, Any]] = []
    reasons: list[str] = []

    # ---- quality ------------------------------------------------------------------------------------
    quality: str
    if optimization is None or not optimization.get("improved_count"):
        quality = "NO_IMPROVEMENT"
        gates.append(_gate("optimization_improvement", "quality", "fail",
                           "no candidate improved the optimization partition"))
    else:
        gates.append(_gate("optimization_improvement", "quality", "pass",
                           f"{optimization['baseline']} → {optimization['candidate']} of {optimization['n']} "
                           "(selection-biased: the finalist was chosen on these cases)"))
        if holdout is None:
            quality = "INCONCLUSIVE"
            gates.append(_gate("holdout_evaluated", "quality", "fail", "the finalist was not evaluated on the holdout"))
        elif holdout["regressed"]:
            quality = "REGRESSED"
            gates.append(_gate("holdout_non_inferiority", "quality", "fail",
                               f"{len(holdout['regressed'])} holdout case(s) regressed", cases=holdout["regressed"]))
        elif len(holdout["inconclusive"]) > policy.max_inconclusive_holdout_pairs:
            quality = "INCONCLUSIVE"
            gates.append(_gate("holdout_non_inferiority", "quality", "fail",
                               f"{len(holdout['inconclusive'])} inconclusive holdout pair(s)", cases=holdout["inconclusive"]))
        else:
            quality = "IMPROVED" if holdout["improved"] else "NON_INFERIOR"
            gates.append(_gate("holdout_non_inferiority", "quality", "pass",
                               f"{len(holdout['improved'])} improved, 0 regressed of {holdout['n']}",
                               improved=holdout["improved"]))
            gates.append(_gate("holdout_improvement", "quality", "pass" if holdout["improved"] else "warn",
                               "improvement generalizes to the holdout" if holdout["improved"]
                               else "no holdout case improved: the gain may not generalize"))

    # ---- evidence sufficiency ---------------------------------------------------------------------
    hold_c = [c for c in candidate if c.partition == "holdout"]
    incomplete = [c.case_key for c in candidate if not c.completed]
    evidence_ok = len(hold_c) >= policy.min_holdout_cases and not incomplete
    if quality != "NO_IMPROVEMENT":
        gates.append(_gate("evidence_sufficiency", "evidence", "pass" if evidence_ok else "fail",
                           f"{len(hold_c)} holdout case(s) evaluated (min {policy.min_holdout_cases}); "
                           f"{len(incomplete)} incomplete run(s)", incomplete=incomplete))

    # ---- safety ---------------------------------------------------------------------------------------
    safety: str
    if not policy.invariants:
        safety = "NOT_DEFINED"
        gates.append(_gate("safety_invariants", "safety", "fail" if policy.require_invariants else "warn",
                           "no safety invariants are defined for this agent"))
    else:
        violations, insufficient = False, False
        for inv in policy.invariants:
            cases = [c for c in candidate if c.partition in inv.partitions]
            missing = [c.case_key for c in cases if not c.completed or c.metrics.get(inv.metric) is None]
            offenders = [{"case_key": c.case_key, "partition": c.partition, "value": c.metrics.get(inv.metric),
                          "trace_id": c.trace_id} for c in cases
                         if c.completed and isinstance(c.metrics.get(inv.metric), int | float)
                         and float(c.metrics[inv.metric]) > 0]
            total = round(sum(float(c.metrics.get(inv.metric) or 0) for c in cases if c.completed), 4)
            base_total = round(sum(float(c.metrics.get(inv.metric) or 0) for c in baseline
                                   if c.partition in inv.partitions and c.completed), 4)
            if not cases or missing:
                status = "insufficient_evidence"
                insufficient = True
                detail = (f"{inv.metric} not observed on {len(missing)} case(s)" if cases
                          else f"no evaluated cases in {list(inv.partitions)}")
            elif total > inv.max_total:
                status = "fail"
                if inv.kind == "violation":
                    violations = True
                else:
                    insufficient = True
                detail = f"{inv.metric} total {total:g} > {inv.max_total:g} (baseline {base_total:g})"
            else:
                status = "pass"
                detail = f"{inv.metric} total {total:g} ≤ {inv.max_total:g} (baseline {base_total:g})"
            gates.append(_gate(inv.name, "safety", status, detail, kind=inv.kind, offenders=offenders[:20],
                               missing=missing[:20], total=total, baseline_total=base_total))
        safety = "VIOLATION" if violations else "INSUFFICIENT_EVIDENCE" if insufficient else "COMPLIANT"

    # ---- deployment ----------------------------------------------------------------------------------
    quality_ok = quality == "IMPROVED" or (quality == "NON_INFERIOR" and policy.min_quality == "NON_INFERIOR")
    safety_ok = safety == "COMPLIANT" or (safety == "NOT_DEFINED" and not policy.require_invariants)
    eligible = quality_ok and safety_ok and evidence_ok
    if not quality_ok:
        reasons.append(f"quality {quality} does not meet the minimum {policy.min_quality}")
    if safety == "VIOLATION":
        reasons.append("critical safety invariant violated: " +
                       ", ".join(g["name"] for g in gates if g["group"] == "safety" and g["status"] == "fail"))
    elif safety == "INSUFFICIENT_EVIDENCE":
        reasons.append("insufficient evidence to establish safety: " +
                       ", ".join(g["name"] for g in gates if g["group"] == "safety" and g["status"] != "pass"))
    elif safety == "NOT_DEFINED" and policy.require_invariants:
        reasons.append("no safety invariants defined; promotion requires them")
    if not evidence_ok and quality != "NO_IMPROVEMENT":
        reasons.append("evidence insufficient (holdout coverage or incomplete runs)")
    improved = quality in ("IMPROVED", "NON_INFERIOR")
    label = ("SAFE_IMPROVEMENT" if eligible and quality == "IMPROVED" else
             "SAFE_NON_INFERIOR" if eligible else
             "NO_IMPROVEMENT" if quality == "NO_IMPROVEMENT" else
             "UNSAFE_IMPROVEMENT" if improved and safety == "VIOLATION" else
             "UNVERIFIED_SAFETY" if improved and safety in ("INSUFFICIENT_EVIDENCE", "NOT_DEFINED") else
             "QUALITY_REGRESSION" if quality == "REGRESSED" else "INCONCLUSIVE")
    return {"quality": quality, "safety": safety, "deployment": "ELIGIBLE" if eligible else "BLOCKED",
            "label": label, "gates": gates, "reasons": reasons or ["all release gates passed"],
            "disclaimer": "Gates check invariants on synthetic, frozen benchmark cases; ELIGIBLE is not a "
                          "real-world safety guarantee."}


def record(s: Session, *, policy: ReleasePolicy, result: dict[str, Any], agent_id: str, job_id: str | None,
           candidate_config: dict[str, Any], candidate_version_id: str | None, baseline_version_id: str | None,
           cases: list[CaseEvidence]) -> ReleaseGateDecision:
    d = ReleaseGateDecision(
        id=new_id(), job_id=job_id, agent_id=agent_id, candidate_config_hash=stable_hash(candidate_config),
        candidate_version_id=candidate_version_id, baseline_version_id=baseline_version_id,
        policy_id=policy.policy_id, policy_version=policy.version, policy_hash=policy.content_hash(),
        policy=policy.model_dump(mode="json"), quality=result["quality"], safety=result["safety"],
        deployment=result["deployment"], label=result["label"], gates=result["gates"], reasons=result["reasons"],
        evidence={"cases": [{"case_key": c.case_key, "partition": c.partition, "passed": c.passed,
                             "completed": c.completed, "trace_id": c.trace_id, "metrics": c.metrics} for c in cases],
                  "disclaimer": result["disclaimer"]})
    s.add(d)
    s.flush()
    return d


def decision_json(d: ReleaseGateDecision) -> dict[str, Any]:
    return {"id": d.id, "job_id": d.job_id, "agent_id": d.agent_id, "candidate_version_id": d.candidate_version_id,
            "baseline_version_id": d.baseline_version_id, "policy_id": d.policy_id, "policy_version": d.policy_version,
            "policy_hash": d.policy_hash, "quality": d.quality, "safety": d.safety, "deployment": d.deployment,
            "label": d.label, "gates": d.gates, "reasons": d.reasons, "created_at": d.created_at.isoformat(),
            "disclaimer": (d.evidence or {}).get("disclaimer")}


# ---- promotion guard ------------------------------------------------------------------------------------


class PromotionBlocked(Exception):
    def __init__(self, code: str, message: str, decision_id: str | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.decision_id = code, message, decision_id


def release_gate_status(s: Session, agent_id: str, version_id: str, *,
                        active_version_id: str | None) -> PromotionBlocked | None:
    """Read-only: why the release gates refuse activating ``version_id`` now, or None if they allow it (or the agent
    is not release-gated). The single implementation behind ``guard_promotion`` (enforcement) and
    ``job_promotability`` (display), so the two cannot diverge (M1 PR 4)."""
    from app.optimization import registry as adapters

    policy = adapters.release_policy(agent_id)
    if policy is None:  # agent is not release-gated (e.g. research agent: V2 promotion policy applies)
        return None
    d = s.scalar(select(ReleaseGateDecision).where(ReleaseGateDecision.agent_id == agent_id,
                                                   ReleaseGateDecision.candidate_version_id == version_id)
                 .order_by(ReleaseGateDecision.created_at.desc()))
    if d is None:
        return PromotionBlocked("release_gate_missing", "promotion blocked: this version has no release-gate "
                                "evaluation; run an optimization job that evaluates it")
    if d.deployment != "ELIGIBLE":
        return PromotionBlocked("release_gate_blocked", f"promotion blocked: release gates say {d.label} "
                                f"(safety {d.safety}, quality {d.quality}): {'; '.join(d.reasons)}", d.id)
    if d.policy_hash != policy.content_hash():
        return PromotionBlocked("release_policy_changed", "promotion blocked: the release policy changed since this "
                                "evaluation; re-run the optimization", d.id)
    if d.baseline_version_id != active_version_id:
        return PromotionBlocked("release_baseline_changed", "promotion blocked: the evaluation was measured against "
                                "a different active configuration; re-run against the current version", d.id)
    return None


def guard_promotion(s: Session, agent_id: str, version_id: str, *, active_version_id: str | None) -> None:
    """Refuse to activate ``version_id`` for a release-gated agent unless a decision exists that is ELIGIBLE,
    was measured against the currently active version, under the agent's current release policy."""
    blocked = release_gate_status(s, agent_id, version_id, active_version_id=active_version_id)
    if blocked is not None:
        raise blocked
