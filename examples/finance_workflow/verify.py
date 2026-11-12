"""Trusted checkers for the finance workflow's handoff schemas (installed by AgentTrace code)."""

from __future__ import annotations

from app.v3.causal import EdgeView, FieldCheck, register_checker
from finance_workflow.corpus import DOCS, UNIT_SCALE, resolve
from finance_workflow.workflow import NUM

TOL = 1e-9


def check_revenue(e: EdgeView, _: list[EdgeView]) -> list[FieldCheck]:
    out = []
    for name in ("current_revenue", "prior_revenue"):
        f = e.fields.get(name)
        if f is None:
            out.append(FieldCheck(name, "corrupt", "required field missing"))
            continue
        period = (e.fields.get(f"{name}_period") or {}).get("value")
        ref = f.get("source_ref")
        hit = resolve(ref) if isinstance(ref, str) else None
        if hit is None:
            out.append(FieldCheck(name, "corrupt", "source_ref does not resolve", observed=ref))
            continue
        doc, line = hit
        ev = {"source_ref": ref, "source_line": line, "doc_title": doc["title"]}
        m = NUM.search(line)
        if not line.startswith(f"{period} revenue"):
            out.append(FieldCheck(name, "corrupt", f"period mismatch: field says {period}, cited line is “{line}”",
                                  observed=period, expected=line.split(" revenue")[0], evidence=ev))
            continue
        src_val = float(m.group(1).replace(",", "")) if m else None
        if src_val is None or abs(src_val - float(f["value"])) > TOL:
            out.append(FieldCheck(name, "corrupt", "value differs from the cited source line", observed=f["value"],
                                  expected=src_val, evidence=ev))
            continue
        sup = doc.get("superseded_by")
        if sup and any(ln.startswith(f"{period} revenue") for ln in DOCS[sup]["lines"]):
            out.append(FieldCheck(name, "corrupt", f"cited document is superseded by {sup}, which restates {period}",
                                  observed=ref, expected=sup, evidence=ev))
            continue
        if not f.get("unit"):
            out.append(FieldCheck(name, "unverifiable", f"no unit on handoff (source states {doc['default_unit']})",
                                  observed=None, expected=doc["default_unit"], evidence=ev))
            continue
        if f["unit"] != doc["default_unit"]:
            out.append(FieldCheck(name, "corrupt", "unit differs from source", observed=f["unit"], expected=doc["default_unit"], evidence=ev))
            continue
        out.append(FieldCheck(name, "ok", "matches cited source", observed=f["value"], evidence=ev))
    return out


def _upstream(prior: list[EdgeView], schema: str) -> EdgeView | None:
    return next((x for x in reversed(prior) if x.payload_schema == schema), None)


def check_growth(e: EdgeView, prior: list[EdgeView]) -> list[FieldCheck]:
    up = _upstream(prior, "revenue_figures.v1")
    g = (e.fields.get("growth_pct") or {}).get("value")
    if up is None or g is None:
        return [FieldCheck("growth_pct", "unverifiable", "upstream figures not recorded")]
    c, p = up.fields["current_revenue"], up.fields["prior_revenue"]
    cv, pv = float(c["value"]), float(p["value"])
    if c.get("unit") and p.get("unit"):
        cv, pv = cv * UNIT_SCALE[c["unit"]], pv * UNIT_SCALE[p["unit"]]
        basis = "recomputed from received figures with units normalised"
    else:
        # cannot know whether units agree; recompute naively and flag only arithmetic errors
        basis = "recomputed assuming identical units (units absent upstream)"
    expected = round((cv - pv) / pv * 100, 4)
    ev = {"basis": basis, "inputs": {"current": c, "prior": p}}
    if abs(expected - float(g)) > 1e-3:
        return [FieldCheck("growth_pct", "corrupt", "growth does not follow from the received figures", observed=g,
                           expected=expected, evidence=ev)]
    return [FieldCheck("growth_pct", "ok", basis, observed=g, evidence=ev)]


def check_report(e: EdgeView, prior: list[EdgeView]) -> list[FieldCheck]:
    up = _upstream(prior, "growth.v1")
    g = (e.fields.get("growth_pct") or {}).get("value")
    if up is None:
        return [FieldCheck("growth_pct", "ok" if g is None else "unverifiable", "no analyst result (abstention)")]
    exp = float(up.fields["growth_pct"]["value"])
    if g is None or abs(float(g) - exp) > 0.051:
        return [FieldCheck("growth_pct", "corrupt", "reported number differs from the analyst's result", observed=g,
                           expected=round(exp, 2))]
    answer = str((e.fields.get("answer") or {}).get("value", ""))
    if f"{abs(float(g))}%" not in answer:
        return [FieldCheck("answer", "corrupt", "answer text does not state the reported number", observed=answer, expected=g)]
    return [FieldCheck("growth_pct", "ok", "matches analyst result", observed=g)]


def install() -> None:
    register_checker("revenue_figures.v1", check_revenue)
    register_checker("growth.v1", check_growth)
    register_checker("report.v1", check_report)
