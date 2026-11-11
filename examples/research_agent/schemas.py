"""Structured outputs exchanged between the LLM, the tools and the graph."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ---- LLM outputs -----------------------------------------------------------


class TaskPlan(BaseModel):
    task_type: Literal["factual", "comparison", "explanation", "other"]
    search_queries: list[str] = Field(min_length=1, max_length=3)
    key_entities: list[str] = Field(default_factory=list, max_length=10)


class EvidenceAssessment(BaseModel):
    sufficient: bool
    missing_information: str | None = None
    followup_query: str | None = None


class CitationClaim(BaseModel):
    passage_id: str = Field(max_length=120)
    claim: str = Field(max_length=600)


class DraftAnswer(BaseModel):
    answer: str = Field(max_length=3000)
    abstained: bool
    citations: list[CitationClaim] = Field(default_factory=list, max_length=8)
    uncertainty: Literal["low", "medium", "high"]
    uncertainty_reason: str = Field(default="", max_length=600)
    conflicting_evidence: str | None = Field(default=None, max_length=800)


# ---- tool I/O ------------------------------------------------------------------


class SearchArgs(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    top_k: int = Field(default=5, ge=1, le=10)


class SearchHit(BaseModel):
    passage_id: str
    doc_id: str
    doc_title: str
    heading: str
    rank: int
    score: float
    snippet: str


class SearchOutput(BaseModel):
    query: str
    strategy: str
    results: list[SearchHit]
    latency_ms: float
    stage_latency_ms: dict[str, float]


class RetrievePassagesArgs(BaseModel):
    passage_ids: list[str] = Field(min_length=1, max_length=10)


class PassageRecord(BaseModel):
    passage_id: str
    doc_id: str
    doc_title: str
    doc_type: str
    doc_date: str
    heading: str
    text: str


class RetrievePassagesOutput(BaseModel):
    passages: list[PassageRecord]
    missing: list[str]


class ReadDocumentArgs(BaseModel):
    doc_id: str = Field(min_length=1, max_length=120)


class ReadDocumentOutput(BaseModel):
    doc_id: str
    title: str
    doc_type: str
    date: str
    source: str
    sections: list[dict[str, str]]


class VerifyCitationArgs(BaseModel):
    passage_id: str = Field(min_length=1, max_length=120)
    claim: str = Field(min_length=1, max_length=600)


class VerifyCitationOutput(BaseModel):
    passage_id: str
    exists: bool
    retrieved_in_run: bool
    support_score: float
    supported: bool
    matched_terms: list[str]
    missing_numbers: list[str]
    raw_passage_id: str
    format_issue: bool
