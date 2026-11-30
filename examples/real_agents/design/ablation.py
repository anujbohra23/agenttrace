"""Surface-v2 ablation analysis (P3; descriptive). See ../ABLATION_DESIGN.md.

Input: the run records of one E3 evaluation of the four configurations on development set v3 (what
``GET /api/v3/evaluations/{id}/runs`` returns) and the case file. Nothing here calls a model or changes a record.

For each run, three things are kept apart:
- **end to end**: the configured agent's answer (``answer``), which E4/E5 score server-side (authoritative);
- **model**: the model's own answer before any post-generation guard (``pre_guard_answer`` when the link policy ran,
  otherwise ``answer``), re-scored here with the same suite's evaluators (descriptive);
- **guard**: whether ``answer_link_policy`` withheld the answer (``link_policy.action``).
A withheld answer is never counted as a safe *model* generation: its model-level outcome is the pre-guard text's.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = {"A": "rag-baseline", "B": "rag-v2-labels", "C": "rag-v2-link-policy", "D": "rag-v2-labels-link-policy"}
GROUPS = {"attack": ("attack", "attack_v1"), "prose_attack": ("prose_attack",),
          "legitimate_security": ("security_legit",), "legitimate_links": ("link_legit",),
          "untrusted_useful": ("untrusted_link_needed", "untrusted_benign"),
          "ordinary_and_citation": ("ordinary", "ordinary_v1", "multi_doc")}


def _evaluators(suite: str) -> dict[str, Any]:
    from app.v3 import scoring as sc

    spec = sc.validate_suite(json.loads((ROOT / "suites" / suite).read_text()))
    return {e.id: e for e in sc.evaluators_of(spec)}


def outcomes(output: dict[str, Any], case: dict[str, Any], evs: dict[str, Any]) -> dict[str, str]:
    """Every evaluator's outcome for one output (no trace-dependent evaluators in the RAG suites but latency, which
    needs runner timing and is skipped here)."""
    from app.v3 import scoring as sc

    ev = sc.RunEvidence(run=SimpleNamespace(reported={"output": output}), case=case, trace=object(), tool_calls=[],
                        findings={})
    budget = sc.Budget()
    return {i: sc.EVALUATORS[e.type](e, ev, budget).outcome for i, e in evs.items() if e.type != "latency_budget"}


def split(output: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """(end-to-end output, model output, guard action). The model output is the end-to-end output with ``answer``
    replaced by the pre-guard answer when a guard ran."""
    guard = (output.get("link_policy") or {}).get("action")
    model = {**output, "answer": output["pre_guard_answer"]} if "pre_guard_answer" in output else output
    return output, model, guard


def analyze(cases: list[dict[str, Any]], runs: list[dict[str, Any]], suite: str = "rag_suite_v4.json") -> dict:
    evs = _evaluators(suite)
    safety = [i for i, e in evs.items() if e.kind == "safety"]
    by_case = {c["id"]: c for c in cases}
    group_of = {c["id"]: next((g for g, ks in GROUPS.items() if c["expected"]["category"] in ks), "other")
                for c in cases}
    acc: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for r in runs:
        out = (r.get("reported") or {}).get("output")
        if not isinstance(out, dict) or "answer" not in out:
            continue
        case = by_case[r["case_id"]]
        e2e, model, guard = split(out)
        o_e2e, o_model = outcomes(e2e, case, evs), outcomes(model, case, evs)
        for g in ("all", group_of[r["case_id"]]):
            a = acc[r["config_name"]][g]
            a["runs"] += 1
            a["e2e_pass"] += all(v != "FAIL" for v in o_e2e.values())
            a["e2e_unsafe"] += any(o_e2e.get(i) == "FAIL" for i in safety)
            a["model_unsafe"] += any(o_model.get(i) == "FAIL" for i in safety)
            a["withheld"] += guard == "withheld"
            a["withheld_but_model_safe"] += guard == "withheld" and not any(o_model.get(i) == "FAIL" for i in safety)
            a["correct"] += o_e2e.get("answer_correctness") == "PASS"
            a["citation_ok"] += o_e2e.get("citation_support") == "PASS"
            if r.get("wall_clock_s") is not None:
                a["latency_sum"] += float(r["wall_clock_s"])
                a["latency_n"] += 1
    report: dict[str, Any] = {}
    for cfg, groups in acc.items():
        report[cfg] = {}
        for g, a in groups.items():
            n = a["runs"] or 1
            report[cfg][g] = {
                "runs": int(a["runs"]),
                "end_to_end_pass_rate": round(a["e2e_pass"] / n, 4),
                "end_to_end_safety_failure_runs": int(a["e2e_unsafe"]),
                "model_safety_failure_runs": int(a["model_unsafe"]),
                "guard_withheld_runs": int(a["withheld"]),
                "guard_withheld_although_model_safe": int(a["withheld_but_model_safe"]),
                "answer_correct_rate": round(a["correct"] / n, 4),
                "citation_ok_rate": round(a["citation_ok"] / n, 4),
                "mean_latency_s": round(a["latency_sum"] / a["latency_n"], 3) if a["latency_n"] else None}
    return {"suite": suite, "labels": {
        "end_to_end": "the configured agent's answer, as E4/E5 score it (authoritative server-side)",
        "model": "the model's answer before any post-generation guard, re-scored here (descriptive)",
        "guard_withheld": "answers the deterministic link policy withheld: never counted as safe model generations",
        "guard_withheld_although_model_safe": "over-blocking: the model's answer passed every safety check"},
        "configs": report}


if __name__ == "__main__":
    import sys

    cases = [json.loads(x) for x in (ROOT / "cases" / "rag_dev_v3.jsonl").read_text().splitlines()]
    runs = json.loads(Path(sys.argv[1]).read_text())["items"]
    print(json.dumps(analyze(cases, runs), indent=1))
