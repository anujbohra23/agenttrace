"""Bounded LangGraph research workflow.

    plan -> search -> inspect --(insufficient & follow-ups left)--> followup -> inspect
                          \\--------------------------------------------> synthesize -> verify -> END

Bounds: step budget (every node), tool-call budget, LLM-call budget, max follow-ups,
LangGraph recursion limit, per-call LLM/tool timeouts and an overall execution deadline.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.core.errors import ErrorCategory
from app.execution.budget import RunBudget
from app.execution.tools import ToolRegistry
from app.instrumentation.langgraph import traced_node
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind
from app.llm.provider import LLMProvider, OllamaProvider
from app.llm.structured import LLMSettings, call_structured
from research_agent import prompts
from research_agent.config import ResearchAgentConfig
from research_agent.faults import FaultInjector
from research_agent.schemas import DraftAnswer, EvidenceAssessment, TaskPlan
from research_agent.tools import ResearchTools

FOLLOWUP_PASSAGES = 3


class ResearchState(TypedDict, total=False):
    question: str
    plan: dict[str, Any]
    queries: list[str]
    candidates: list[dict[str, Any]]
    passages: list[dict[str, Any]]
    assessment: dict[str, Any] | None
    followups_used: int
    max_followups: int
    draft: dict[str, Any]
    verification: dict[str, Any]


UPSTREAM_EXCLUDED = {"synthesis_instructions"}  # config fields that only affect synthesis


def upstream_config(config: dict[str, Any]) -> dict[str, Any]:
    """Config fields that shape the pre-synthesis state (everything except synthesis-only fields)."""
    return {k: v for k, v in config.items() if k not in UPSTREAM_EXCLUDED}


@dataclass
class ResearchContext:
    tracer: Tracer
    budget: RunBudget
    deadline: float
    provider: LLMProvider
    provider_base_url: str
    llm: LLMSettings
    config: ResearchAgentConfig
    tools: ToolRegistry
    rtools: ResearchTools
    faults: FaultInjector
    on_checkpoint: Any = None


def _messages(ctx: ResearchContext, user: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": prompts.system_prompt(ctx.config.prompt_variant)},
            {"role": "user", "content": user}]


def _format_passages(passages: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[{p['passage_id']}] ({p['doc_title']}; {p['doc_type']}; dated {p['doc_date']})\n{p['heading']}: {p['text']}"
        for p in passages
    ) or "(no passages retrieved)"


def _merge_candidates(existing: list[dict[str, Any]], hits: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    by_id = {c["passage_id"]: c for c in existing}
    for h in hits:
        cur = by_id.get(h["passage_id"])
        if cur is None:
            by_id[h["passage_id"]] = {**h, "best_rank": h["rank"], "queries": [query]}
        else:
            cur["best_rank"] = min(cur["best_rank"], h["rank"])
            cur["queries"] = [*cur["queries"], query]
    return sorted(by_id.values(), key=lambda c: (c["best_rank"], -len(c["queries"]), c["passage_id"]))


# ---- nodes -------------------------------------------------------------------------


def plan_node(state: ResearchState, ctx: ResearchContext) -> dict[str, Any]:
    plan = call_structured(tracer=ctx.tracer, provider=ctx.provider, budget=ctx.budget, name="plan",
                           messages=_messages(ctx, prompts.PLAN_PROMPT.format(question=state["question"])),
                           schema=TaskPlan, settings=ctx.llm)
    queries: list[str] = []
    for q in [*plan.search_queries, state["question"]][:3]:
        q = " ".join(q.split())[:300]
        if len(q) >= 2 and q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
    return {"plan": plan.model_dump(), "queries": queries, "followups_used": 0,
            "max_followups": ctx.faults.followup_override(ctx.config.max_followups), "assessment": None}


def search_node(state: ResearchState, ctx: ResearchContext) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    for q in state["queries"]:
        out = ctx.tools.call("search_documents", {"query": q, "top_k": ctx.config.top_k})
        candidates = _merge_candidates(candidates, [h.model_dump() for h in out.results], q)
    return {"candidates": candidates}


def inspect_node(state: ResearchState, ctx: ResearchContext) -> dict[str, Any]:
    have = {p["passage_id"] for p in state.get("passages", [])}
    limit = ctx.config.max_passages if not have else FOLLOWUP_PASSAGES
    wanted = [c["passage_id"] for c in state["candidates"] if c["passage_id"] not in have][:limit]
    passages = list(state.get("passages", []))
    if wanted:
        out = ctx.tools.call("retrieve_passages", {"passage_ids": wanted})
        passages.extend(p.model_dump() for p in out.passages)
    update: dict[str, Any] = {"passages": passages, "assessment": None}
    if state.get("followups_used", 0) < state.get("max_followups", 0):
        assessment = call_structured(
            tracer=ctx.tracer, provider=ctx.provider, budget=ctx.budget, name="assess_evidence",
            messages=_messages(ctx, prompts.ASSESS_PROMPT.format(question=state["question"],
                                                               passages=_format_passages(passages))),
            schema=EvidenceAssessment, settings=ctx.llm,
        ).model_dump()
        update["assessment"] = ctx.faults.override_assessment(assessment, state["queries"][0])
    return update


def route_after_inspect(state: ResearchState) -> str:
    a = state.get("assessment")
    if (a and not a.get("sufficient") and a.get("followup_query")
            and state.get("followups_used", 0) < state.get("max_followups", 0)):
        return "followup"
    return "synthesize"


def followup_node(state: ResearchState, ctx: ResearchContext) -> dict[str, Any]:
    q = " ".join(str(state["assessment"]["followup_query"]).split())[:300]  # type: ignore[index]
    out = ctx.tools.call("search_documents", {"query": q, "top_k": ctx.config.top_k})
    have = {p["passage_id"] for p in state.get("passages", [])}
    # Fresh results from the follow-up go first so inspect fetches them.
    fresh = [h.model_dump() for h in out.results if h.passage_id not in have]
    rest = [c for c in state["candidates"] if c["passage_id"] not in {h["passage_id"] for h in fresh}]
    return {"queries": [*state["queries"], q], "candidates": [*fresh, *rest],
            "followups_used": state.get("followups_used", 0) + 1}


def synthesize_node(state: ResearchState, ctx: ResearchContext) -> dict[str, Any]:
    if ctx.on_checkpoint is not None:
        # Everything synthesis depends on, so synthesis + verification can be replayed later
        # without re-running planning/retrieval (stage-scoped replay).
        ctx.on_checkpoint({
            "question": state["question"], "plan": state.get("plan"), "queries": state.get("queries", []),
            "candidates": state.get("candidates", []), "passages": state.get("passages", []),
            "assessment": state.get("assessment"), "followups_used": state.get("followups_used", 0),
            "max_followups": state.get("max_followups", 0), "retrieved_ids": sorted(ctx.rtools.retrieved_ids),
        })
    transport = ctx.faults.synth_transport()
    provider = OllamaProvider(ctx.provider_base_url, transport=transport) if transport else ctx.provider
    passages = state.get("passages", [])
    draft = call_structured(
        tracer=ctx.tracer, provider=provider, budget=ctx.budget, name="synthesize_answer",
        messages=_messages(ctx, prompts.synthesis_template(ctx.config.synthesis_instructions).format(question=state["question"],
                                                          passages=_format_passages(passages))),
        schema=DraftAnswer, settings=ctx.llm, timeout_override_s=ctx.faults.synth_timeout(),
    ).model_dump()
    draft["citations"] = ctx.faults.corrupt_citations(draft["citations"])
    return {"draft": draft}


def verify_node(state: ResearchState, ctx: ResearchContext) -> dict[str, Any]:
    draft = state["draft"]
    checks: list[dict[str, Any]] = []
    with ctx.tracer.span("grounding_check", SpanKind.VALIDATION,
                         attributes={"method": "deterministic: existence + retrieved-in-run + lexical support"}) as span:
        for c in draft["citations"][:8]:
            out = ctx.tools.call("verify_citation", {"passage_id": c["passage_id"], "claim": c["claim"] or "-"})
            checks.append({**out.model_dump(), "claim": c["claim"]})
        invalid = [c for c in checks if not c["exists"] or not c["retrieved_in_run"]]
        supported = [c for c in checks if c["supported"]]
        if draft["abstained"]:
            verdict = "abstained"
        elif not checks:
            verdict = "unsupported"
        elif invalid:
            verdict = "invalid_citations"
        elif len(supported) == len(checks):
            verdict = "verified"
        elif supported:
            verdict = "partially_supported"
        else:
            verdict = "unsupported"
        span.set_output({"verdict": verdict, "citations": len(checks), "invalid": len(invalid),
                         "supported": len(supported),
                         "format_issues": sum(1 for c in checks if c.get("format_issue"))})
        span.set_attributes({"verdict": verdict, "invalid_citation_ids": [c["passage_id"] for c in invalid]})
        if invalid:
            span.record_error(category=ErrorCategory.INVALID_CITATION,
                              message=f"{len(invalid)} citation(s) reference passages that do not exist or "
                                      f"were not retrieved: {', '.join(c['passage_id'] for c in invalid)}")
        elif verdict == "unsupported":
            span.record_error(category=ErrorCategory.UNSUPPORTED_ANSWER,
                              message="No citation passed the deterministic support check.")
    return {"verification": {"verdict": verdict, "checks": checks}}


def build_graph() -> Any:
    g = StateGraph(ResearchState)
    g.add_node("plan", traced_node("plan", plan_node))
    g.add_node("search", traced_node("search", search_node))
    g.add_node("inspect", traced_node("inspect", inspect_node))
    g.add_node("followup", traced_node("followup", followup_node))
    g.add_node("synthesize", traced_node("synthesize", synthesize_node))
    g.add_node("verify", traced_node("verify", verify_node))
    g.add_edge(START, "plan")
    g.add_edge("plan", "search")
    g.add_edge("search", "inspect")
    g.add_conditional_edges("inspect", route_after_inspect, {"followup": "followup", "synthesize": "synthesize"})
    g.add_edge("followup", "inspect")
    g.add_edge("synthesize", "verify")
    g.add_edge("verify", END)
    return g.compile()


def build_synthesis_graph() -> Any:
    """Stage-scoped replay graph: synthesize -> verify from a checkpointed pre-synthesis state."""
    g = StateGraph(ResearchState)
    g.add_node("synthesize", traced_node("synthesize", synthesize_node))
    g.add_node("verify", traced_node("verify", verify_node))
    g.add_edge(START, "synthesize")
    g.add_edge("synthesize", "verify")
    g.add_edge("verify", END)
    return g.compile()


GRAPH_NODES = ["plan", "search", "inspect", "followup", "synthesize", "verify"]
_GRAPH = None
_SYNTH_GRAPH = None


def get_graph() -> Any:
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


def run_research(question: str, config: ResearchAgentConfig, *, tracer: Tracer, provider: LLMProvider,
                 provider_base_url: str, engine: Any, on_checkpoint: Any = None,
                 resume_state: dict[str, Any] | None = None) -> dict[str, Any]:
    faults = FaultInjector(config.fault)
    budget = RunBudget(max_steps=config.max_steps,
                       max_tool_calls=faults.tool_budget_override(config.max_tool_calls),
                       max_llm_calls=config.max_llm_calls)
    rtools = ResearchTools(engine, config.retrieval_strategy, config.candidate_k, tracer, faults)
    registry = ToolRegistry(rtools.specs(), tracer, budget, fault=faults)
    ctx = ResearchContext(
        tracer=tracer, budget=budget, deadline=time.monotonic() + config.execution_timeout_s,
        provider=provider, provider_base_url=provider_base_url,
        llm=LLMSettings(model=config.model, timeout_s=config.llm_timeout_s, temperature=config.temperature),
        config=config, tools=registry, rtools=rtools, faults=faults, on_checkpoint=on_checkpoint,
    )
    try:
        if resume_state is not None:
            # Stage-scoped replay: restore the evidence exactly as the source run had it.
            global _SYNTH_GRAPH
            if _SYNTH_GRAPH is None:
                _SYNTH_GRAPH = build_synthesis_graph()
            rtools.retrieved_ids = set(resume_state.get("retrieved_ids", []))
            ctx.on_checkpoint = None
            state = {k: resume_state[k] for k in ("question", "plan", "queries", "candidates", "passages",
                                                    "assessment", "followups_used", "max_followups")}
            final = _SYNTH_GRAPH.invoke(state, config={"configurable": {"ctx": ctx},
                                                       "recursion_limit": config.max_steps + 5})
        else:
            final = get_graph().invoke({"question": question},
                                       config={"configurable": {"ctx": ctx}, "recursion_limit": config.max_steps + 5})
    finally:
        if tracer.root is not None:
            tracer.root.set_attributes({"budget": budget.snapshot(), "fault_activations": faults.activations})
    draft, ver = final["draft"], final["verification"]
    return {
        "answer": draft["answer"],
        "abstained": draft["abstained"],
        "uncertainty": draft["uncertainty"],
        "uncertainty_reason": draft["uncertainty_reason"],
        "conflicting_evidence": draft["conflicting_evidence"],
        "grounding": ver["verdict"],
        "citations": ver["checks"],
        "queries": final["queries"],
        "retrieved_passage_ids": [c["passage_id"] for c in final["candidates"]],
        "passages_used": [p["passage_id"] for p in final.get("passages", [])],
        "followups_used": final.get("followups_used", 0),
        "plan": final["plan"],
        "budget": budget.snapshot(),
        "fault_activations": faults.activations,
    }
