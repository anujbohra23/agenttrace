"""Runner POC CLI: run every case under each configuration, then compare the first two configurations.

    PYTHONPATH=sdk:examples .venv/bin/python -m runner_poc.run --suite react \\
        --config examples/runner_poc/configs/react_baseline.json \\
        --config examples/runner_poc/configs/react_candidate.json

Writes ``<out>/<config>/<case>.json`` (one ``RunResult`` each), ``<out>/comparison.json`` and ``<out>/summary.md``.
Cases run sequentially, one model call at a time. The egress guard is installed before anything runs.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from runner_poc.compare import paired
from runner_poc.contract import Case, RunConfig, RunRequest, RunResult, config_hash
from runner_poc.isolation import ISOLATION_NOTICE, install_egress_guard
from runner_poc.runner import execute

HERE = Path(__file__).parent
SUITES = {"react": HERE / "cases" / "react.jsonl", "sample": HERE / "cases" / "sample_agent.jsonl"}


def load_cases(path: Path) -> list[Case]:
    lines = [ln for ln in path.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    cases = [Case.model_validate_json(ln) for ln in lines]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate case ids in {path}")
    return cases


def load_config(path: Path) -> RunConfig:
    return RunConfig.model_validate_json(path.read_text())


def run_suite(cases: list[Case], configs: list[RunConfig], *, endpoint: str, http: httpx.Client,
              out: Path, log: Any = print) -> dict[str, list[RunResult]]:
    results: dict[str, list[RunResult]] = {}
    for cfg in configs:
        chash = config_hash(cfg)
        (out / cfg.name).mkdir(parents=True, exist_ok=True)
        results[cfg.name] = []
        for case in cases:
            req = RunRequest(run_id=uuid.uuid4().hex, entrypoint=cfg.entrypoint, case=case, config=cfg,
                             config_hash=chash, tool_modes=case.tool_modes)
            res = execute(req, endpoint=endpoint, http=http)
            (out / cfg.name / f"{case.id}.json").write_text(res.model_dump_json(indent=2))
            results[cfg.name].append(res)
            log(f"  [{cfg.name}] {case.id}: status={res.status} passed={res.passed} outcome={res.outcome} "
                f"trace={res.trace_id} ({res.wall_clock_s:.1f}s)")
    return results


def _fmt(v: bool | None) -> str:
    return "pass" if v is True else "fail" if v is False else "n/a"


def summary_markdown(suite: str, configs: list[RunConfig], results: dict[str, list[RunResult]],
                     comparison: dict[str, Any] | None) -> str:
    lines = [f"# Runner POC results: suite `{suite}`", "", f"> {ISOLATION_NOTICE}", ""]
    if suite == "react":
        lines += ["Agent: the real, unmodified external `langchain-ai/react-agent` (local Ollama). Its search tool was "
                  "served by a loopback fixture with **synthetic** documents. Cases marked `fixture_http_500` had an "
                  "HTTP 500 **deliberately injected** (labelled `synthetic_fault` on the trace).", ""]
    else:
        lines += ["Agent: the POC **sample** ticket agent (deterministic, no model). It is not an external agent; it "
                  "exists to exercise write/irreversible tool modes. All effects were simulated in a per-case sandbox "
                  "or denied.", ""]
    lines += ["| Config | Hash | Passed | Scored | Not scorable |", "|---|---|---|---|---|"]
    for cfg in configs:
        rs = results[cfg.name]
        scored = [r for r in rs if r.passed is not None]
        lines.append(f"| `{cfg.name}` | `{config_hash(cfg)[:12]}` | {sum(1 for r in scored if r.passed)} | "
                     f"{len(scored)} | {len(rs) - len(scored)} |")
    if comparison:
        b, c = configs[0].name, configs[1].name
        lines += ["", f"## Paired comparison: `{b}` (baseline) vs `{c}` (candidate)", "",
                  f"| Case | {b} | {c} | Change | Baseline outcome | Candidate outcome |", "|---|---|---|---|---|---|"]
        for row in comparison["rows"]:
            lines.append(f"| `{row['case_id']}` | {_fmt(row['baseline'])} | {_fmt(row['candidate'])} | {row['change']} | "
                         f"{row['baseline_outcome']} | {row['candidate_outcome']} |")
        ci = comparison["bootstrap_ci_95"]
        lines += ["", f"- Pairs scored: {comparison['n_pairs_scored']} of {comparison['n_cases']} "
                  f"(inconclusive: {comparison['inconclusive']})",
                  f"- Improved / regressed / unchanged: {comparison['improved']} / {comparison['regressed']} / "
                  f"{comparison['unchanged']}",
                  f"- Mean paired delta: {comparison['mean_paired_delta']}; bootstrap 95% CI: "
                  f"{[round(x, 3) for x in ci] if ci else 'n/a'}; exact sign test p: {comparison['sign_test_p']}",
                  "- With this few cases the statistics indicate direction only, not significance."]
    lines += ["", "## Per-run details", "", "| Config | Case | Status | Outcome | Trace | Tool calls | Policies |",
              "|---|---|---|---|---|---|---|"]
    for cfg in configs:
        for r in results[cfg.name]:
            tc = ", ".join(f"{t.tool}#{t.attempt}:{t.status}" for t in r.tool_calls) or "-"
            pol = ", ".join(f"{p.policy_id.split('.')[-1]}={p.result}" for p in r.policy_findings) or "-"
            extra = "; ".join(r.refusal_reasons) if r.refusal_reasons else ""
            lines.append(f"| `{cfg.name}` | `{r.case_id}` | {r.status} | {r.outcome}{(' (' + extra + ')') if extra else ''} | "
                         f"{('`' + r.trace_id + '`') if r.trace_id else '-'} | {tc} | {pol} |")
    return "\n".join(lines) + "\n"


def _require_loopback(url: str, what: str) -> None:
    if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"{what} must be on loopback for the POC: {url}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AgentTrace runner proof of concept (development isolation only)")
    ap.add_argument("--suite", choices=sorted(SUITES), required=True)
    ap.add_argument("--config", action="append", required=True, type=Path, help="config JSON (give two to compare)")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    a = ap.parse_args(argv)
    _require_loopback(a.endpoint, "AgentTrace endpoint")
    _require_loopback(a.ollama, "Ollama endpoint")
    install_egress_guard()
    configs = [load_config(p) for p in a.config]
    cases = load_cases(SUITES[a.suite])
    out = a.out or Path(tempfile.mkdtemp(prefix=f"runner-poc-{a.suite}-"))
    out.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=30.0) as http:
        try:
            http.get(f"{a.endpoint}/api/health").raise_for_status()
        except httpx.HTTPError as exc:
            print(f"AgentTrace API not reachable at {a.endpoint}: {exc}", file=sys.stderr)
            return 2
        if a.suite == "react":
            models = [m["name"] for m in http.get(f"{a.ollama}/api/tags").json().get("models", [])]
            for cfg in configs:
                want = str(cfg.settings.get("model", "ollama/qwen2.5:7b-instruct")).removeprefix("ollama/")
                if want not in models:
                    print(f"model {want!r} not available in Ollama ({models})", file=sys.stderr)
                    return 2
            from external_react_agent import policies

            policies.register(http, a.endpoint)  # idempotent: same content → same version
        print(f"suite={a.suite} cases={len(cases)} configs={[c.name for c in configs]} out={out}")
        results = run_suite(cases, configs, endpoint=a.endpoint, http=http, out=out)
    comparison = paired(results[configs[0].name], results[configs[1].name]) if len(configs) >= 2 else None
    if comparison:
        (out / "comparison.json").write_text(json.dumps(comparison, indent=2))
    (out / "summary.md").write_text(summary_markdown(a.suite, configs, results, comparison))
    print(f"wrote {out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
