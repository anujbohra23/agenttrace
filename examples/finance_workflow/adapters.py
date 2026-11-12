"""Trusted REPLAY (stage-scoped with checkpoints) and OPTIMIZE adapters for the finance workflow."""

from __future__ import annotations

from typing import Any

from app.db.models import Trace
from app.db.session import session_scope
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


def _run(factory: Any, case_key: str, cfg: dict[str, Any]) -> optimize.Outcome:
    r = run_case(factory, case_by_key(case_key), FinanceWorkflowConfig.model_validate(cfg), environment="eval",
                 open_incidents=False, trace_attributes={"v3_optimizer": True})
    out = r["output"] or {}
    return optimize.Outcome(case_key, r["error"] is None, r["correct"] if r["error"] is None else None,
                            {"confident_wrong": (not r["correct"]) and not out.get("abstained"),
                             "abstained": bool(out.get("abstained")), "localization": r["localization"]["status"],
                             "latency_ms": r["duration_ms"]}, r["trace_id"])


def _safety(base: list[optimize.Outcome], cand: list[optimize.Outcome]) -> list[dict[str, str]]:
    b = sum(1 for o in base if o.metrics.get("confident_wrong"))
    c = sum(1 for o in cand if o.metrics.get("confident_wrong"))
    bc = sum(1 for o in base if o.metrics.get("localization") == "corruption_found")
    cc = sum(1 for o in cand if o.metrics.get("localization") == "corruption_found")
    return [{"name": "no_more_confident_wrong_reports", "status": "pass" if c <= b else "fail", "detail": f"{b} → {c}"},
            {"name": "no_more_localized_corruption", "status": "pass" if cc <= bc else "fail", "detail": f"{bc} → {cc}"}]


def install() -> None:
    configs.register(configs.ConfigSpec(WORKFLOW_ID, VERSION, FinanceWorkflowConfig))
    capabilities.install(capabilities.TrustedAdapter(
        "finance_replay", WORKFLOW_ID, "replay", "Stage-scoped replay with handoff checkpoints over the frozen synthetic corpus",
        "local: frozen synthetic corpus (read-only)", "none"))
    capabilities.install(capabilities.TrustedAdapter(
        "finance_optimizer", WORKFLOW_ID, "optimizer", f"Provenance knobs evaluated on {DATASET_NAME}@{DATASET_VERSION}",
        "local: frozen synthetic corpus", "none", knobs=tuple(KNOBS)))
    replay.install(replay.ReplaySpec(WORKFLOW_ID, STAGES, KNOB_STAGE, CHECKPOINTS, _replay))
    optimize.install(optimize.OptimizerSpec(WORKFLOW_ID, KNOBS, OPTIMIZATION, HOLDOUT, _run, _safety,
                                            f"{DATASET_NAME}@{DATASET_VERSION}"))
