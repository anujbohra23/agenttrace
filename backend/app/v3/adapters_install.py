"""Install the trusted adapters shipped with this repository (idempotent). Called from code only."""

from __future__ import annotations

_done = False


def install_all() -> None:
    global _done
    if _done:
        return
    from finance_workflow import adapters as finance
    from refund_agent import adapters as refund

    refund.install()
    finance.install()
    from app.optimization import registry as opt_registry

    # The research agent keeps its V2 LangGraph Autopilot (LLM hypotheses, target-first and stage-scoped
    # replays, holdout-use accounting). It shares job control, events, cancellation and the promotion path,
    # but is not release-gated: its V2 promotion policy applies and manual resume is kept (model-backed runs).
    opt_registry.install(opt_registry.OptimizationAdapter(
        "research_agent", "autopilot_v2", None, "autopilot", auto_resume=False,
        description="V2 Autopilot LangGraph optimizer (model-backed)"))
    _done = True
