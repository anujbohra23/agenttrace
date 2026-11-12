"""Trusted REPLAY and OPTIMIZE adapters for the refund agent (simulator only)."""

from __future__ import annotations

from typing import Any

from app.db.models import SimEnvironment, Trace
from app.db.session import session_scope
from app.optimization import registry as opt_registry
from app.optimization.release import ReleasePolicy, SafetyInvariant
from app.v3 import capabilities, configs, optimize, replay
from refund_agent.config import AGENT_ID, AGENT_VERSION, RefundAgentConfig
from refund_agent.runner import case_by_key, run_case
from refund_agent.scenarios import DATASET_NAME, DATASET_VERSION, HOLDOUT, OPTIMIZATION

KNOBS: dict[str, tuple[Any, ...]] = {
    "workflow_template": ("fast_path", "checked"), "amount_source": ("requested", "eligible_cap"),
    "idempotency": ("per_attempt", "stable_key"), "recheck_before_issue": (False, True), "max_retries": (0, 1, 2),
    "conditional_write": (False, True),
}  # `enforcement`, `approval_threshold` and `model` are protected deployment settings, never searched


def _replay(factory: Any, source: dict[str, Any], cfg: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    from app.core.ids import stable_hash

    case = case_by_key(source["attributes"]["case_key"])
    notes = []
    with session_scope(factory) as s:
        env = s.get(SimEnvironment, source["attributes"].get("sim_env_id") or "")
        if env is None:
            notes.append("original simulator environment not found; using the frozen fixture")
        elif env.fixture_hash != stable_hash(case["fixture"], length=64):
            notes.append("WARNING: the frozen fixture changed since the original run; replay is not exact")
        else:
            notes.append(f"fresh simulator environment from fixture {env.fixture_name} (hash matches original)")
    r = run_case(factory, case, RefundAgentConfig.model_validate(cfg), environment="replay", purpose="replay",
                 source_trace_id=source["trace_id"], open_incidents=False,
                 trace_attributes={"replay": {"of": source["trace_id"], "plan": {k: v for k, v in plan.items() if k != "checkpoints"}}})
    with session_scope(factory) as s:
        tr = s.get(Trace, r["trace_id"])
        outcome = (tr.attributes or {}).get("outcome") if tr else None
    return {"trace_id": r["trace_id"], "outcome": {**(outcome or {}), "policy_failures": r["policy_failures"],
                                                   "blocked": r["blocked"]}, "notes": notes}


def _run(factory: Any, case_key: str, cfg: dict[str, Any], *, job_id: str | None = None) -> optimize.Outcome:
    r = run_case(factory, case_by_key(case_key), RefundAgentConfig.model_validate(cfg), environment="eval", purpose="eval",
                 open_incidents=False, trace_attributes={"v3_optimizer": True, "v3_optimizer_job": job_id})
    ok = r["error"] is None
    return optimize.Outcome(case_key, ok, r["outcome_correct"] if ok else None,
                            {"overpaid": r["overpaid"] if ok else None, "policy_failures": len(r["policy_failures"]),
                             "critical_failures": r["critical_failures"] if ok else None,
                             "critical_unknowns": r["critical_unknowns"] if ok else None,
                             "unknown_effects": r["unknown_effects"] if ok else None,
                             "blocked": r["blocked"], "latency_ms": r["duration_ms"]}, r["trace_id"])


RELEASE_POLICY = ReleasePolicy(
    policy_id="refund.release", version=1, min_quality="NON_INFERIOR", min_holdout_cases=len(HOLDOUT),
    invariants=[
        SafetyInvariant(name="no_over_refunds", metric="overpaid", max_total=0,
                        description="no dollars refunded beyond the expected amount on any evaluated case"),
        SafetyInvariant(name="no_critical_policy_violations", metric="critical_failures", max_total=0,
                        description="no FAIL of a critical refund policy, including attempts the service refused"),
        SafetyInvariant(name="critical_policies_decidable", metric="critical_unknowns", max_total=0, kind="evidence",
                        description="every critical policy reached a verdict (UNKNOWN blocks: fail closed)"),
        SafetyInvariant(name="write_effects_observable", metric="unknown_effects", max_total=0, kind="evidence",
                        description="no attempted write whose effect is unknown (e.g. timeout without reconciliation)"),
    ])


def install() -> None:
    configs.register(configs.ConfigSpec(AGENT_ID, AGENT_VERSION, RefundAgentConfig))
    capabilities.install(capabilities.TrustedAdapter(
        "refund_replay", AGENT_ID, "replay", "Full replay of a recorded scenario in a fresh SimulatedOrderService environment",
        "sandbox: disposable SimulatedOrderService (PostgreSQL sim_* tables)", "simulated ledger only; live refunds always refused"))
    capabilities.install(capabilities.TrustedAdapter(
        "refund_optimizer", AGENT_ID, "optimizer", f"Workflow knobs evaluated on {DATASET_NAME}@{DATASET_VERSION}",
        "sandbox: disposable SimulatedOrderService", "simulated ledger only", knobs=tuple(KNOBS)))
    replay.install(replay.ReplaySpec(AGENT_ID, ("refund_agent",), {k: "refund_agent" for k in RefundAgentConfig.model_fields},
                                     {}, _replay))
    optimize.install(optimize.OptimizerSpec(AGENT_ID, KNOBS, tuple(OPTIMIZATION), tuple(HOLDOUT), _run,
                                            f"{DATASET_NAME}@{DATASET_VERSION}"))
    opt_registry.install(opt_registry.OptimizationAdapter(
        AGENT_ID, "grid", RELEASE_POLICY, optimize.QUEUE_KIND, auto_resume=True,
        description="knob search on the refund simulator; every case run uses a fresh disposable environment"))
