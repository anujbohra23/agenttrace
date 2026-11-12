"""Research-agent adapter bridge: maps a V2 Autopilot outcome onto the shared release-decision record.

The V2 promotion policy (``app/autopilot/policy.py``) stays authoritative for the research agent; this
only records its outcome in the same shape as every other agent's, so recommendations, provenance and the
UI are uniform. The research agent has no registered safety invariants, so safety is ``NOT_DEFINED`` and
it is not release-gated (its promotion requires a V2 RECOMMEND, as before).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import AutopilotJob, ReleaseGateDecision

_LABEL = {"RECOMMEND": "SAFE_NON_INFERIOR", "REJECT": "NO_IMPROVEMENT", "INCONCLUSIVE": "INCONCLUSIVE",
          "NEEDS_MORE_EVIDENCE": "INCONCLUSIVE"}


def record_v2_release(s: Session, job: AutopilotJob, rec: dict[str, Any]) -> ReleaseGateDecision:
    ev = rec.get("evidence") or {}
    hold = (ev.get("holdout") or {}).get("paired") or {}
    decision = job.decision or "REJECT"
    if decision == "RECOMMEND":
        quality = "IMPROVED" if hold.get("improved") else "NON_INFERIOR"
    elif decision == "REJECT":
        quality = "REGRESSED" if hold.get("regressed") or (ev.get("optimization") or {}).get("paired", {}).get("regressed") \
            else "NO_IMPROVEMENT"
    else:
        quality = "INCONCLUSIVE"
    gates = [{"name": g.get("gate"), "group": "quality", "status": g.get("status"), "detail": g.get("detail"),
              "evidence": {}} for g in ((rec.get("policy") or {}).get("gates") or [])]
    gates.append({"name": "safety_invariants", "group": "safety", "status": "warn",
                  "detail": "no safety invariants are registered for the research agent", "evidence": {}})
    policy = dict(job.policy or {})
    d = ReleaseGateDecision(
        id=new_id(), job_id=job.id, agent_id=job.agent_id,
        candidate_config_hash=stable_hash(((rec.get("finalist") or {}).get("config")) or {}),
        candidate_version_id=None, baseline_version_id=job.baseline_version_id,
        policy_id=f"research.autopilot_v2.{policy.get('name', 'custom')}", policy_version=1,
        policy_hash=stable_hash(policy, length=64), policy=policy, quality=quality, safety="NOT_DEFINED",
        deployment="ELIGIBLE" if decision == "RECOMMEND" else "BLOCKED",
        label=_LABEL.get(decision, "INCONCLUSIVE"), gates=gates,
        reasons=[(rec.get("policy") or {}).get("reason") or decision],
        evidence={"source": "autopilot_v2", "decision": decision, "caveats": rec.get("caveats", []),
                  "disclaimer": "V2 promotion-policy outcome on a small synthetic benchmark; not a safety guarantee."})
    s.add(d)
    return d
