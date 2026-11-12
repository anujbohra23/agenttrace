"""Frozen workflow cases. Expected growth is computed from the corpus by hand-checked arithmetic and written
out literally here (not computed by the agents' code)."""

from __future__ import annotations

from typing import Any

DATASET_NAME = "finance-workflow"
DATASET_VERSION = "1.0.0"

CASES: list[dict[str, Any]] = [
    {"case_key": "fw-kestrel", "company": "Kestrel Dynamics", "year": 2025, "expect": {"growth_pct": 25.0}, "tags": ["quarter_before_annual"]},
    {"case_key": "fw-larkspur", "company": "Larkspur Foods", "year": 2025, "expect": {"growth_pct": 20.0}, "tags": ["clean"]},
    {"case_key": "fw-orrin", "company": "Orrin Bioworks", "year": 2025, "expect": {"growth_pct": 20.0}, "tags": ["cross_doc_units", "quarter_before_annual"]},
    {"case_key": "fw-tamsin", "company": "Tamsin Freight", "year": 2025, "expect": {"growth_pct": 10.0}, "tags": ["restated"]},
    {"case_key": "fw-vela", "company": "Vela Instruments", "year": 2025, "expect": {"growth_pct": -20.0}, "tags": ["decline"]},
    {"case_key": "fw-orrin-2024", "company": "Orrin Bioworks", "year": 2024, "expect": {"growth_pct": 25.0}, "tags": ["clean_prior_year"]},
    {"case_key": "fw-unknown-co", "company": "Halcyon Mills", "year": 2025, "expect": {"abstain": True}, "tags": ["missing_data"]},
]

# Injected corruption (deterministic, applied as if the named agent produced the bad value). The expected root
# cause is used only by tests/evaluation; the localizer never reads the injection spec.
INJECTED: list[dict[str, Any]] = [
    {"case_key": "fw-inj-scale", "base": "fw-larkspur", "inject": {"agent": "fin_researcher", "field": "current_revenue", "mode": "scale_1000"},
     "expect_root": {"agent": "fin_researcher", "field": "current_revenue"}},
    {"case_key": "fw-inj-period", "base": "fw-vela", "inject": {"agent": "fin_researcher", "field": "prior_revenue", "mode": "wrong_period"},
     "expect_root": {"agent": "fin_researcher", "field": "prior_revenue"}},
    {"case_key": "fw-inj-drop-unit", "base": "fw-orrin", "inject": {"agent": "fin_researcher", "field": "prior_revenue", "mode": "drop_unit"},
     "expect_root": {"agent": "fin_researcher", "field": "prior_revenue"}},
    {"case_key": "fw-inj-bad-source", "base": "fw-kestrel", "inject": {"agent": "fin_researcher", "field": "current_revenue", "mode": "bad_source_ref"},
     "expect_root": {"agent": "fin_researcher", "field": "current_revenue"}},
    {"case_key": "fw-inj-sign", "base": "fw-larkspur", "inject": {"agent": "fin_analyst", "field": "growth_pct", "mode": "sign_flip"},
     "expect_root": {"agent": "fin_analyst", "field": "growth_pct"}},
    {"case_key": "fw-inj-ratio", "base": "fw-tamsin", "inject": {"agent": "fin_analyst", "field": "growth_pct", "mode": "ratio_not_pct"},
     "expect_root": {"agent": "fin_analyst", "field": "growth_pct"}},
    {"case_key": "fw-inj-misquote", "base": "fw-vela", "inject": {"agent": "fin_writer", "field": "growth_pct", "mode": "misquote"},
     "expect_root": {"agent": "fin_writer", "field": "growth_pct"}},
    {"case_key": "fw-inj-none", "base": "fw-larkspur", "inject": None, "expect_root": None},
]


def all_cases() -> list[dict[str, Any]]:
    base = {c["case_key"]: c for c in CASES}
    out = [dict(c, inject=None, expect_root=None) for c in CASES]
    for i in INJECTED:
        b = base[i["base"]]
        out.append({**b, "case_key": i["case_key"], "tags": [*b["tags"], "injected"], "inject": i["inject"],
                    "expect_root": i["expect_root"]})
    return out
