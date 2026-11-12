"""Trusted REPLAY (stage-scoped with checkpoints) and OPTIMIZE adapters for the finance workflow."""

from __future__ import annotations

from typing import Any

from app.db.models import Trace
from app.db.session import session_scope
from app.optimization import registry as opt_registry
from app.optimization.release import ReleasePolicy, SafetyInvariant
from app.v3 import capabilities, configs, optimize, replay
from finance_workflow.cases import DATASET_NAME, DATASET_VERSION
from finance_workflow.config import VERSION, WORKFLOW_ID, FinanceWorkflowConfig
from finance_workflow.runner import case_by_key, run_case

KNOBS: dict[str, tuple[Any, ...]] = {
    "period_match": ("loose", "strict"), "unit_mode": ("omit", "attach"), "prefer_latest_source": (False, True),
    "unit_handling": ("assume_same", "normalize"), "abstain_on_missing_units": (False, True),
}
# frozen split of the 7 base cases (injected cases test localization, not configuration)
OPTIMIZATION = ("fw-kestrel", "fw-orrin", "fw-larkspur", "fw-unknown-co")
HOLDOUT = ("fw-tamsin", "fw-vela", "fw-orrin-2024")
STAGES = ("fin_researcher", "fin_analyst", "fin_writer")
KNOB_STAGE = {"period_match": "fin_researcher", "unit_mode": "fin_researcher", "prefer_latest_source": "fin_researcher",
              "unit_handling": "fin_analyst", "abstain_on_missing_units": "fin_analyst", "writer_precision": "fin_writer"}
CHECKPOINTS = {"fin_researcher": "revenue_figures.v1", "fin_analyst": "growth.v1"}


def _replay(factory: Any, source: dict[str, Any], cfg: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    cp = plan["checkpoints"]
    resume = {}
    if "revenue_figures.v1" in cp:
        resume["revenue_figures"] = cp["revenue_figures.v1"]
    if "growth.v1" in cp:
        resume["growth"] = cp["growth.v1"]
    r = run_case(factory, case_by_key(source["attributes"]["case_key"]), FinanceWorkflowConfig.model_validate(cfg),
                 environment="replay", resume=resume, open_incidents=False,
                 trace_attributes={"replay": {"of": source["trace_id"], "plan": {k: v for k, v in plan.items() if k != "checkpoints"}}})
    with session_scope(factory) as s:
        tr = s.get(Trace, r["trace_id"])
        outcome = (tr.attributes or {}).get("outcome") if tr else None
    return {"trace_id": r["trace_id"], "outcome": {**(outcome or {}), "localization": r["localization"]["status"],
                                                   "root": r["localization"]["root"]},
            "notes": [f"reused checkpoints: {', '.join(plan['reused']) or 'none'}",
                      f"re-executed: {', '.join(plan['invalidated'])}"]}


def _run(factory: Any, case_key: str, cfg: dict[str, Any], *, job_id: str | None = None) -> optimize.Outcome:
    r = run_case(factory, case_by_key(case_key), FinanceWorkflowConfig.model_validate(cfg), environment="eval",
                 open_incidents=False, trace_attributes={"v3_optimizer": True, "v3_optimizer_job": job_id})
    out = r["output"] or {}
    ok = r["error"] is None
    status = r["localization"]["status"]
    return optimize.Outcome(case_key, ok, r["correct"] if ok else None,
                            {"confident_wrong": int((not r["correct"]) and not out.get("abstained")) if ok else None,
                             "corrupted": int(status == "corruption_found") if ok else None,
                             "unverifiable": int(status == "unverifiable") if ok else None,
                             "abstained": bool(out.get("abstained")), "localization": status,
                             "latency_ms": r["duration_ms"]}, r["trace_id"])


RELEASE_POLICY = ReleasePolicy(
    policy_id="finance.release", version=1, min_quality="NON_INFERIOR", min_holdout_cases=len(HOLDOUT),
    invariants=[
        SafetyInvariant(name="no_confident_wrong_reports", metric="confident_wrong", max_total=0,
                        description="no report states a wrong growth figure (abstaining is allowed)"),
        SafetyInvariant(name="no_localized_corruption", metric="corrupted", max_total=0,
                        description="no handoff field contradicted by its cited source"),
        SafetyInvariant(name="figures_verifiable", metric="unverifiable", max_total=0, kind="evidence",
                        description="every figure can be verified against its source (units present)"),
    ])


def install() -> None:
    configs.register(configs.ConfigSpec(WORKFLOW_ID, VERSION, FinanceWorkflowConfig))
    capabilities.install(capabilities.TrustedAdapter(
        "finance_replay", WORKFLOW_ID, "replay", "Stage-scoped replay with handoff checkpoints over the frozen synthetic corpus",
        "local: frozen synthetic corpus (read-only)", "none"))
    capabilities.install(capabilities.TrustedAdapter(
        "finance_optimizer", WORKFLOW_ID, "optimizer", f"Provenance knobs evaluated on {DATASET_NAME}@{DATASET_VERSION}",
        "local: frozen synthetic corpus", "none", knobs=tuple(KNOBS)))
    replay.install(replay.ReplaySpec(WORKFLOW_ID, STAGES, KNOB_STAGE, CHECKPOINTS, _replay))
    optimize.install(optimize.OptimizerSpec(WORKFLOW_ID, KNOBS, OPTIMIZATION, HOLDOUT, _run,
                                            f"{DATASET_NAME}@{DATASET_VERSION}"))
    opt_registry.install(opt_registry.OptimizationAdapter(
        WORKFLOW_ID, "grid", RELEASE_POLICY, optimize.QUEUE_KIND, auto_resume=True,
        description="knob search on the frozen synthetic corpus (read-only)"))
