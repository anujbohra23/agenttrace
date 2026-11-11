"""Diagnosis contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.core.errors import ErrorCategory

Severity = Literal["critical", "high", "medium", "low"]
Method = Literal["deterministic", "model_inferred"]


class Finding(BaseModel):
    category: ErrorCategory
    title: str
    observed: str = Field(description="What the records show (fact)")
    hypothesis: str = Field(description="Proposed root cause (interpretation)")
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    method: Method
    rule_id: str | None = None
    evidence_span_ids: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    verification: str
    remediation: str
    validated: bool = False  # True only if a follow-up experiment actually confirmed it
    contradicted_by: str | None = None  # set when recorded evidence contradicts a model hypothesis


# ---- LLM output -------------------------------------------------------------------------


class LLMHypothesis(BaseModel):
    category: str
    hypothesis: str = Field(max_length=800)
    supporting_span_ids: list[str] = Field(default_factory=list, max_length=8)
    supporting_evidence: str = Field(max_length=800)
    confidence: float = Field(ge=0, le=1)
    alternative_explanations: list[str] = Field(default_factory=list, max_length=4)
    verification_step: str = Field(max_length=500)
    remediation: str = Field(max_length=500)


class LLMDiagnosis(BaseModel):
    summary: str = Field(max_length=800)
    hypotheses: list[LLMHypothesis] = Field(min_length=1, max_length=3)
