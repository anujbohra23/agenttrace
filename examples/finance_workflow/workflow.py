"""Researcher -> Analyst -> Writer over the synthetic corpus. Deterministic (no model calls): the
reliability questions here are about data provenance across handoffs, not language generation."""

from __future__ import annotations

import copy
import re
from typing import Any

from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind
from app.v3.recorder import Recorder
from finance_workflow.config import FinanceWorkflowConfig
from finance_workflow.corpus import DOCS, UNIT_SCALE, company_docs

NUM = re.compile(r":\s*([\d,]+(?:\.\d+)?)")


class Abstain(Exception):
    pass


def _doc_year(doc_id: str) -> int:
    return int(doc_id.rsplit("-", 1)[-1])


def find_figure(company: str, year: int, cfg: FinanceWorkflowConfig) -> dict[str, Any] | None:
    docs = company_docs(company)
    if cfg.prefer_latest_source:
        docs = sorted(docs, key=_doc_year, reverse=True)
    else:  # natural default: the figure for year Y comes from the year-Y report first
        docs = sorted(docs, key=lambda d: (_doc_year(d) != year, -_doc_year(d)))
    for doc_id in docs:
        doc = DOCS[doc_id]
        for i, line in enumerate(doc["lines"]):
            low = line.lower()
            if "revenue" not in low:
                continue
            hit = line.startswith(f"FY{year} revenue") if cfg.period_match == "strict" else str(year) in line
            m = NUM.search(line)
            if hit and m:
                return {"value": float(m.group(1).replace(",", "")), "unit": doc["default_unit"],
                        "source_ref": f"{doc_id}#{i}", "period_label": line.split(" revenue")[0]}
    return None


def _inject(field: dict[str, Any], mode: str) -> None:
    if mode == "scale_1000":
        field["value"] = field["value"] * 1000
    elif mode == "wrong_period":
        field["value"] = round(field["value"] * 0.37, 3)
        field["period"] = field["period"]  # label unchanged: the classic silent swap
    elif mode == "drop_unit":
        field["unit"] = None
    elif mode == "bad_source_ref":
        doc_id = field["source_ref"].split("#")[0]
        field["source_ref"] = f"{doc_id}#1"  # cites a different line than the one the value came from


class FinanceWorkflow:
    def __init__(self, *, tracer: Tracer, recorder: Recorder, config: FinanceWorkflowConfig,
                 inject: dict[str, Any] | None = None, resume: dict[str, Any] | None = None) -> None:
        self.t, self.rec, self.cfg, self.inject = tracer, recorder, config, copy.deepcopy(inject)
        # checkpoints from a recorded run: {"revenue_figures": handoff, "growth": handoff} (stage-scoped replay)
        self.resume = resume or {}

    def _maybe(self, agent: str, fields: dict[str, dict[str, Any]]) -> None:
        inj = self.inject
        if inj and inj["agent"] == agent and inj["field"] in fields and agent == "fin_researcher":
            _inject(fields[inj["field"]], inj["mode"])

    def _from_checkpoint(self, h: dict[str, Any]) -> dict[str, dict[str, Any]]:
        by = {f["name"]: f for f in h["fields"]}
        return {k: {"value": by[k]["value"], "unit": by[k].get("unit"), "source_ref": by[k].get("source_ref"),
                    "period": by[f"{k}_period"]["value"]} for k in ("current_revenue", "prior_revenue")}

    def run(self, company: str, year: int) -> dict[str, Any]:
        if "revenue_figures" in self.resume:
            h = self.resume["revenue_figures"]
            with self.t.span("checkpoint.fin_researcher", SpanKind.CUSTOM,
                             attributes={"actor": "fin_researcher", "checkpoint_of": h["id"], "reused": True}) as rs:
                fields = self._from_checkpoint(h)
                rs.set_output(fields)
                self.rec.handoff(from_agent="fin_researcher", to_agent="fin_analyst", from_span_id=rs.span_id,
                                 payload_schema="revenue_figures.v1", fields=h["fields"],
                                 transformations=[f"replayed_from_checkpoint:{h['id']}"])
            return self._analyst(company, year, fields)
        with self.t.span("agent.fin_researcher", SpanKind.AGENT, attributes={"actor": "fin_researcher"},
                         input={"company": company, "year": year}) as rs:
            cur = find_figure(company, year, self.cfg)
            pri = find_figure(company, year - 1, self.cfg)
            if cur is None or pri is None:
                rs.set_output({"found": False})
                return self._writer(company, year, None, None, rs.span_id, abstain_reason="figures not found in corpus")
            fields = {
                "current_revenue": {"value": cur["value"], "unit": cur["unit"], "source_ref": cur["source_ref"], "period": f"FY{year}"},
                "prior_revenue": {"value": pri["value"], "unit": pri["unit"], "source_ref": pri["source_ref"], "period": f"FY{year - 1}"},
            }
            if self.cfg.unit_mode == "omit":
                for f in fields.values():
                    f["unit"] = None
            self._maybe("fin_researcher", fields)
            rs.set_output(fields)
            h1 = [{"name": k, "value": v["value"], "unit": v["unit"], "source_ref": v["source_ref"]} for k, v in fields.items()]
            h1 += [{"name": f"{k}_period", "value": v["period"], "unit": None, "source_ref": None} for k, v in fields.items()]
            h1.append({"name": "company", "value": company, "unit": None, "source_ref": None})
            self.rec.handoff(from_agent="fin_researcher", to_agent="fin_analyst", from_span_id=rs.span_id,
                             payload_schema="revenue_figures.v1", fields=h1)
        return self._analyst(company, year, fields)

    def _analyst(self, company: str, year: int, fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
        if "growth" in self.resume:
            h = self.resume["growth"]
            with self.t.span("checkpoint.fin_analyst", SpanKind.CUSTOM,
                             attributes={"actor": "fin_analyst", "checkpoint_of": h["id"], "reused": True}) as an:
                g = next(f["value"] for f in h["fields"] if f["name"] == "growth_pct")
                self.rec.handoff(from_agent="fin_analyst", to_agent="fin_writer", from_span_id=an.span_id, payload_schema="growth.v1",
                                 fields=h["fields"], transformations=[f"replayed_from_checkpoint:{h['id']}"])
                return self._writer(company, year, g, an.span_id, an.span_id)
        with self.t.span("agent.fin_analyst", SpanKind.AGENT, attributes={"actor": "fin_analyst"}, input=fields) as an:
            c, p = fields["current_revenue"], fields["prior_revenue"]
            transformations = ["growth_pct = (current_revenue - prior_revenue) / prior_revenue * 100"]
            cv, pv = c["value"], p["value"]
            if self.cfg.unit_handling == "normalize":
                if c["unit"] and p["unit"]:
                    cv, pv = cv * UNIT_SCALE[c["unit"]], pv * UNIT_SCALE[p["unit"]]
                    transformations.append(f"normalized {c['unit']} and {p['unit']} to USD")
                elif self.cfg.abstain_on_missing_units:
                    an.set_output({"abstain": "units missing"})
                    return self._writer(company, year, None, an.span_id, an.span_id, abstain_reason="units missing on handoff")
                else:
                    transformations.append("units missing: assumed identical")
            else:
                transformations.append("assumed identical units")
            growth = (cv - pv) / pv * 100
            inj = self.inject
            if inj and inj["agent"] == "fin_analyst":
                growth = -growth if inj["mode"] == "sign_flip" else growth / 100 if inj["mode"] == "ratio_not_pct" else growth
            growth = round(growth, 4)
            an.set_output({"growth_pct": growth})
            self.rec.handoff(from_agent="fin_analyst", to_agent="fin_writer", from_span_id=an.span_id, payload_schema="growth.v1",
                             fields=[{"name": "growth_pct", "value": growth, "unit": "percent", "source_ref": None},
                                     {"name": "company", "value": company, "unit": None, "source_ref": None},
                                     {"name": "period", "value": f"FY{year} vs FY{year - 1}", "unit": None, "source_ref": None}],
                             transformations=transformations)
            return self._writer(company, year, growth, an.span_id, an.span_id)

    def _writer(self, company: str, year: int, growth: float | None, analyst_span: str | None, _: str | None,
                abstain_reason: str | None = None) -> dict[str, Any]:
        with self.t.span("agent.fin_writer", SpanKind.AGENT, attributes={"actor": "fin_writer"},
                         input={"growth_pct": growth}) as ws:
            out: dict[str, Any]
            if growth is None:
                out = {"answer": f"Insufficient verified data to report {company} revenue growth for FY{year}.",
                       "growth_pct": None, "abstained": True, "reason": abstain_reason}
            else:
                stated = round(growth, self.cfg.writer_precision)
                inj = self.inject
                if inj and inj["agent"] == "fin_writer" and inj["mode"] == "misquote":
                    stated = round(abs(stated) + 5, self.cfg.writer_precision)
                verb = "grew" if stated >= 0 else "declined"
                out = {"answer": f"{company} revenue {verb} {abs(stated)}% in FY{year} versus FY{year - 1}.",
                       "growth_pct": stated if verb == "grew" else -abs(stated), "abstained": False}
            ws.set_output(out)
            self.rec.handoff(from_agent="fin_writer", to_agent="report", from_span_id=ws.span_id, payload_schema="report.v1",
                             fields=[{"name": "growth_pct", "value": out["growth_pct"], "unit": "percent", "source_ref": None},
                                     {"name": "answer", "value": out["answer"], "unit": None, "source_ref": None}])
            return out
