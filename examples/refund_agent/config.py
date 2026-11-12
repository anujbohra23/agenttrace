"""Refund agent configuration. Typed knobs only; enforcement mode is a protected deployment setting."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AGENT_ID = "refund_agent"
AGENT_VERSION = "1.0.0"


class RefundAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_template: Literal["fast_path", "checked"] = Field(
        default="fast_path", description="fast_path skips the eligibility check for small refunds")
    fast_path_limit: float = Field(default=100.0, ge=0, le=1000)
    amount_source: Literal["requested", "eligible_cap"] = "requested"
    idempotency: Literal["per_attempt", "stable_key"] = "per_attempt"
    recheck_before_issue: bool = False
    # Pass the last observed order version to issue_refund: the service revalidates eligibility under a row
    # lock at write time and refuses if anything changed (closes the time-of-check/time-of-use window).
    conditional_write: bool = False
    max_retries: int = Field(default=1, ge=0, le=3)
    approval_threshold: float = Field(default=200.0, ge=0, le=5000)
    interpreter: Literal["rules", "llm"] = "rules"
    model: str = Field(default="qwen2.5:7b-instruct", max_length=100)
    # Deployment setting (not an optimizer knob): route issue_refund through the trusted PolicyGateway.
    enforcement: Literal["posthoc", "preflight"] = "posthoc"
