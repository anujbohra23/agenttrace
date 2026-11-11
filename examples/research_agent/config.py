"""Research agent configuration. Every field is part of the config hash used for versioning."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.retrieval.pipeline import RetrievalStrategy

AGENT_ID = "research_agent"
AGENT_VERSION = "1.1.0"  # 1.1.0: citation ids canonicalised ([id] -> id), format issues flagged


class FaultType(StrEnum):
    """Deterministic, synthetic failure scenarios. Traces are labelled when one is active."""

    TOOL_TIMEOUT = "tool_timeout"
    MALFORMED_TOOL_RESPONSE = "malformed_tool_response"
    RETRIEVAL_MISS = "retrieval_miss"
    UNSUPPORTED_CITATION = "unsupported_citation"
    REPEATED_TOOL_CALL = "repeated_tool_call"
    BUDGET_EXHAUSTION = "budget_exhaustion"
    PROVIDER_TIMEOUT = "provider_timeout"
    RATE_LIMIT = "rate_limit"


FAULT_DESCRIPTIONS: dict[FaultType, str] = {
    FaultType.TOOL_TIMEOUT: "search_documents sleeps past its 10 s timeout on the first call.",
    FaultType.MALFORMED_TOOL_RESPONSE: "retrieve_passages returns records missing required fields.",
    FaultType.RETRIEVAL_MISS: "Search runs against a stale index missing the most query-relevant documents.",
    FaultType.UNSUPPORTED_CITATION: "A citation to a passage that was never retrieved is appended to the answer.",
    FaultType.REPEATED_TOOL_CALL: "The evidence assessor keeps requesting the same search (looping planner).",
    FaultType.BUDGET_EXHAUSTION: "The tool-call budget is cut to 2 calls.",
    FaultType.PROVIDER_TIMEOUT: "The synthesis LLM call gets a 0.05 s timeout (a real HTTP timeout).",
    FaultType.RATE_LIMIT: "The synthesis LLM call is routed to a local stub transport answering HTTP 429.",
}


class ResearchAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="qwen2.5:7b-instruct", min_length=1, max_length=100)
    retrieval_strategy: RetrievalStrategy = RetrievalStrategy.HYBRID_RERANK
    top_k: int = Field(default=5, ge=1, le=10)
    candidate_k: int = Field(default=20, ge=5, le=50)
    max_passages: int = Field(default=6, ge=1, le=10, description="passages given to the synthesizer")
    max_followups: int = Field(default=1, ge=0, le=2)
    prompt_variant: str = Field(default="v1", pattern="^(v1|v2)$")
    temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_timeout_s: float = Field(default=90.0, gt=0, le=300)
    max_steps: int = Field(default=12, ge=3, le=30)
    max_tool_calls: int = Field(default=12, ge=1, le=40)
    max_llm_calls: int = Field(default=6, ge=1, le=12)
    execution_timeout_s: float = Field(default=300.0, gt=0, le=900)
    fault: FaultType | None = None
