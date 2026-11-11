"""Registry of agents that AgentTrace can execute and observe."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings
from app.core.ids import stable_hash
from app.execution.runtime import get_provider, get_retrieval_engine
from app.instrumentation.tracer import Tracer
from app.retrieval.pipeline import RetrievalStrategy

Runner = Callable[[dict[str, Any], BaseModel, Tracer], dict[str, Any]]


class QuestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=3, max_length=1000)


@dataclass(frozen=True)
class AgentDefinition:
    id: str
    name: str
    description: str
    version: str
    config_model: type[BaseModel]
    input_model: type[BaseModel]
    runner: Runner
    graph_nodes: list[str] = field(default_factory=list)
    uses_llm: bool = True
    user_runnable: bool = True
    provenance: Callable[[BaseModel], dict[str, Any]] | None = None

    def model_name(self, config: BaseModel) -> str | None:
        return getattr(config, "model", None) if self.uses_llm else None


# ---- research agent ----------------------------------------------------------------


def _run_research(inp: dict[str, Any], config: BaseModel, tracer: Tracer) -> dict[str, Any]:
    from app.execution.context import current_execution
    from research_agent.graph import run_research, upstream_config

    ectx = current_execution.get()
    on_checkpoint = None
    if ectx is not None and ectx.save_checkpoint is not None:
        save = ectx.save_checkpoint
        upstream = stable_hash(upstream_config(config.model_dump(mode="json")))

        def on_checkpoint(state: dict[str, Any]) -> None:
            save("pre_synthesis", state, upstream)
    return run_research(inp["question"], config, tracer=tracer, provider=get_provider(),  # type: ignore[arg-type]
                        provider_base_url=get_settings().ollama_base_url, engine=get_retrieval_engine(),
                        on_checkpoint=on_checkpoint, resume_state=ectx.resume_state if ectx else None)


def research_provenance(config: BaseModel) -> dict[str, Any]:
    from research_agent.config import AGENT_VERSION
    from research_agent.prompts import prompt_versions

    s = get_settings()
    return {"agent_version": AGENT_VERSION, "corpus_hash": get_retrieval_engine().corpus.content_hash,
            "embedding_model": s.embedding_model, "reranker_model": s.reranker_model,
            "llm_provider": "ollama", "llm_model": getattr(config, "model", None),
            "prompt_hashes": prompt_versions(getattr(config, "prompt_variant", "v1"),
                                             getattr(config, "synthesis_instructions", []))}


# ---- retrieval probe ---------------------------------------------------------------------


class RetrievalProbeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retrieval_strategy: RetrievalStrategy = RetrievalStrategy.HYBRID_RERANK
    top_k: int = Field(default=10, ge=1, le=20)
    candidate_k: int = Field(default=20, ge=5, le=50)


def _run_probe(inp: dict[str, Any], config: BaseModel, tracer: Tracer) -> dict[str, Any]:
    assert isinstance(config, RetrievalProbeConfig)
    engine = get_retrieval_engine()
    result = engine.search(inp["question"], config.retrieval_strategy, top_k=config.top_k,
                           candidate_k=config.candidate_k, tracer=tracer)
    return {
        "ranked_passage_ids": result.passage_ids,
        "hits": [{"passage_id": h.passage_id, "doc_id": h.doc_id, "rank": h.rank, "score": h.score,
                  "stage_scores": h.stage_scores} for h in result.hits],
        "stage_latency_ms": result.stage_latency_ms,
        "retrieval_latency_ms": result.total_latency_ms,
    }


def _build_registry() -> dict[str, AgentDefinition]:
    from research_agent.config import AGENT_ID, AGENT_VERSION, ResearchAgentConfig
    from research_agent.graph import GRAPH_NODES

    return {
        AGENT_ID: AgentDefinition(
            id=AGENT_ID, name="Research Agent", version=AGENT_VERSION,
            description="LangGraph agent that plans searches, retrieves passages from the Kestrel Island "
                        "corpus, synthesises a cited answer with a local LLM and deterministically verifies "
                        "its citations.",
            config_model=ResearchAgentConfig, input_model=QuestionInput, runner=_run_research,
            graph_nodes=GRAPH_NODES, provenance=research_provenance,
        ),
        "retrieval_probe": AgentDefinition(
            id="retrieval_probe", name="Retrieval Probe", version="1.0.0",
            description="Runs only the research agent's retrieval pipeline (no LLM). Used for fast, "
                        "reproducible IR benchmarking of retrieval strategies.",
            config_model=RetrievalProbeConfig, input_model=QuestionInput, runner=_run_probe,
            graph_nodes=["retrieve"], uses_llm=False,
        ),
    }


_REGISTRY: dict[str, AgentDefinition] | None = None


def get_agent_registry() -> dict[str, AgentDefinition]:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _build_registry()
    return _REGISTRY


def get_agent(agent_id: str) -> AgentDefinition | None:
    return get_agent_registry().get(agent_id)
