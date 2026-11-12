"""Synthetic financial corpus: fictional companies, invented numbers. Not real filings, not advice.

Documents deliberately vary how they state units (header default vs inline) and list quarterly figures
before annual ones, the two classic sources of silent unit/period corruption in multi-agent pipelines.
"""

from __future__ import annotations

from typing import Any

CORPUS_VERSION = "1.0.0"

UNIT_SCALE = {"USD_thousands": 1_000.0, "USD_millions": 1_000_000.0}

DOCS: dict[str, dict[str, Any]] = {
    "kestrel-ar-2025": {"company": "Kestrel Dynamics", "title": "Kestrel Dynamics Annual Report FY2025", "default_unit": "USD_thousands",
                        "lines": ["All figures in USD thousands unless stated otherwise.",
                                  "Q3 2025 revenue: 410", "FY2025 revenue: 1,250", "FY2024 revenue: 1,000",
                                  "FY2025 operating income: 140"]},
    "larkspur-ar-2025": {"company": "Larkspur Foods", "title": "Larkspur Foods Annual Report FY2025", "default_unit": "USD_millions",
                         "lines": ["Figures in USD millions.", "FY2025 revenue: 3.6", "FY2024 revenue: 3.0",
                                   "Q4 2025 revenue: 1.1"]},
    "orrin-ar-2025": {"company": "Orrin Bioworks", "title": "Orrin Bioworks Annual Report FY2025", "default_unit": "USD_millions",
                      "lines": ["Figures in USD millions.", "Q2 2025 revenue: 0.9", "FY2025 revenue: 2.4"]},
    "orrin-ar-2024": {"company": "Orrin Bioworks", "title": "Orrin Bioworks Annual Report FY2024", "default_unit": "USD_thousands",
                      "lines": ["All figures in USD thousands.", "FY2024 revenue: 2,000", "FY2023 revenue: 1,600"]},
    "tamsin-ar-2025": {"company": "Tamsin Freight", "title": "Tamsin Freight Annual Report FY2025", "default_unit": "USD_thousands",
                       "lines": ["All figures in USD thousands.", "FY2025 revenue: 8,800", "Q1 2025 revenue: 2,100",
                                 "FY2024 revenue: 8,000 (restated)"]},
    "tamsin-ar-2024": {"company": "Tamsin Freight", "title": "Tamsin Freight Annual Report FY2024 (superseded)", "default_unit": "USD_thousands",
                       "superseded_by": "tamsin-ar-2025",
                       "lines": ["All figures in USD thousands.", "FY2024 revenue: 8,400", "FY2023 revenue: 7,000"]},
    "vela-ar-2025": {"company": "Vela Instruments", "title": "Vela Instruments Annual Report FY2025", "default_unit": "USD_millions",
                     "lines": ["Figures in USD millions.", "FY2025 revenue: 12.0", "FY2024 revenue: 15.0",
                               "Note: FY2025 revenue fell due to a divestiture."]},
}


def company_docs(company: str) -> list[str]:
    return [k for k, d in DOCS.items() if d["company"] == company]


def resolve(ref: str) -> tuple[dict[str, Any], str] | None:
    """`doc_id#line_no` -> (doc, line). Read-only lookup in the trusted local corpus."""
    try:
        doc_id, n = ref.split("#", 1)
        doc = DOCS[doc_id]
        return doc, doc["lines"][int(n)]
    except (KeyError, ValueError, IndexError):
        return None
