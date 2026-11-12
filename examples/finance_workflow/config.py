"""Typed knobs for the Researcher -> Analyst -> Writer workflow."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WORKFLOW_ID = "finance_report_workflow"
AGENTS = ("fin_researcher", "fin_analyst", "fin_writer")
VERSION = "1.0.0"


class FinanceWorkflowConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_match: Literal["loose", "strict"] = Field(
        default="loose", description="loose: first line mentioning the year and 'revenue'; strict: exact FY label")
    unit_mode: Literal["omit", "attach"] = Field(default="omit", description="whether the researcher hands units downstream")
    prefer_latest_source: bool = Field(default=False, description="prefer the newest (restated) document for each figure")
    unit_handling: Literal["assume_same", "normalize"] = "assume_same"
    abstain_on_missing_units: bool = False
    writer_precision: int = Field(default=1, ge=0, le=2)
