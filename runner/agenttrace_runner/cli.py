"""agenttrace-runner CLI: run every case ``--repeats`` times under each configuration, one subprocess per run.

    python -m agenttrace_runner run --registry runner_examples.sample_ticket_agent:ENTRYPOINTS \\
        --cases examples/runner_examples/cases/sample_agent.jsonl \\
        --config examples/runner_examples/configs/sample_baseline.json \\
        --config examples/runner_examples/configs/sample_candidate.json --repeats 3

Writes to ``--out`` (default: a new temp directory):
``manifest.json``, ``<config>/<case>/r<k>.json`` (one RunResult each), ``aggregate.json``, ``comparison.json``
(first two configs; advisory) and ``summary.md``. Raw child logs live in a private work directory that is deleted
at the end unless ``--keep-workdir`` is given (they are unredacted).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from agenttrace_sdk.v3 import SDK_VERSION

from agenttrace_runner import RUNNER_VERSION
from agenttrace_runner.contract import Case, Isolation, RunConfig, RunRequest, RunResult, canonical_hash, config_hash
from agenttrace_runner.executor import ExecutorSettings, execute
from agenttrace_runner.interface import Entrypoint, load_registry
from agenttrace_runner.isolation import ISOLATION_NOTICE, install_egress_guard, isolation_for
from agenttrace_runner.repeats import CaseAggregate, Manifest, aggregate, compare_repeated


def load_cases(path: Path) -> list[Case]:
    lines = [ln for ln in path.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    cases = [Case.model_validate_json(ln) for ln in lines]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate case ids in {path}")
    return cases


def load_config(path: Path) -> RunConfig:
    return RunConfig.model_validate_json(path.read_text())


def cases_hash(cases: list[Case]) -> str:
    return canonical_hash([c.model_dump(mode="json") for c in cases])


def default_python_path(registry_spec: str, extra: Sequence[str] = ()) -> list[str]:
    """Import roots a case worker needs: the runner, the SDK, the registry's package, plus PYTHONPATH and extras."""
    roots: list[str] = list(extra)
    for mod in ("agenttrace_runner", "agenttrace_sdk", registry_spec.split(":")[0].split(".")[0]):
        spec = importlib.util.find_spec(mod)
        if spec is not None and spec.origin:
            pkg_dir = Path(spec.origin).parent
            roots.append(str(pkg_dir.parent if spec.submodule_search_locations else pkg_dir))
    roots += [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    seen: list[str] = []
    for r in roots:
        if r not in seen:
            seen.append(r)
    return seen


def run_evaluation(*, registry_spec: str, registry: Mapping[str, Entrypoint], cases: list[Case],
                   configs: list[RunConfig], repeats: int, deadline_s: float, grace_s: float, endpoint: str,
                   http: httpx.Client, out: Path, isolation: Isolation, python_path: Sequence[str] = (),
                   pass_env: Sequence[str] = (), cases_path: str = "-", keep_workdir: bool = False,
                   log: Callable[[str], None] = print) -> dict[str, Any]:
    evaluation_id = uuid.uuid4().hex
    chash = cases_hash(cases)
    manifest = Manifest(
        evaluation_id=evaluation_id, runner_version=RUNNER_VERSION, sdk_version=SDK_VERSION,
        python_version=platform.python_version(), platform=f"{sys.platform}/{platform.machine()}",
        registry=registry_spec, cases_path=cases_path, cases_hash=chash, case_ids=[c.id for c in cases],
        configs=[{"name": c.name, "entrypoint": c.entrypoint, "config_hash": config_hash(c), "settings": c.settings}
                 for c in configs],
        repeats=repeats, deadline_s=deadline_s, grace_s=grace_s, isolation=isolation,
        started_at=datetime.now(UTC).isoformat(),
        notes=["Comparison decisions are advisory only.",
               "Effects and tool records reported by agent processes are claims, not verified enforcement evidence."],
    )
    out.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="agenttrace-runner-work-"))  # created 0700
    settings = ExecutorSettings(registry_spec=registry_spec, endpoint=endpoint, http=http, workdir=workdir,
                                isolation=isolation, python_path=list(python_path), pass_env=list(pass_env),
                                cases_hash=chash)
    results: dict[str, list[RunResult]] = {}
    try:
        for cfg in configs:
            ch = config_hash(cfg)
            results[cfg.name] = []
            for case in cases:
                for k in range(repeats):
                    attrs = {"agenttrace.runner.evaluation_id": evaluation_id, "agenttrace.runner.case_id": case.id,
                             "agenttrace.runner.repeat": k, "agenttrace.runner.config_name": cfg.name,
                             "agenttrace.runner.config_hash": ch, "agenttrace.runner.version": RUNNER_VERSION,
                             "agenttrace.runner.isolation_level": isolation.level,
                             "agenttrace.runner.isolation_verified": isolation.verified}
                    req = RunRequest(run_id=uuid.uuid4().hex, evaluation_id=evaluation_id, entrypoint=cfg.entrypoint,
                                     case=case, config=cfg, config_hash=ch, tool_modes=case.tool_modes,
                                     trace_id=uuid.uuid4().hex, repeat_index=k, deadline_s=deadline_s,
                                     grace_s=grace_s, run_attributes=attrs)
                    res = execute(req, settings, registry)
                    target = out / cfg.name / case.id
                    target.mkdir(parents=True, exist_ok=True)
                    (target / f"r{k}.json").write_text(res.model_dump_json(indent=2))
                    results[cfg.name].append(res)
                    log(f"  [{cfg.name}] {case.id} r{k}: status={res.status} passed={res.passed} "
                        f"outcome={res.outcome} trace={res.trace_id} ({res.wall_clock_s:.1f}s)")
    finally:
        if not keep_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
    manifest.ended_at = datetime.now(UTC).isoformat()
    aggregates = {name: aggregate(rs) for name, rs in results.items()}
    comparison = (compare_repeated(aggregates[configs[0].name], aggregates[configs[1].name])
                  if len(configs) >= 2 else None)
    (out / "manifest.json").write_text(manifest.model_dump_json(indent=2))
    (out / "aggregate.json").write_text(json.dumps(
        {n: {c: a.model_dump() for c, a in ag.items()} for n, ag in aggregates.items()}, indent=2))
    if comparison is not None:
        (out / "comparison.json").write_text(json.dumps(comparison, indent=2))
    (out / "summary.md").write_text(summary_markdown(manifest, configs, aggregates, comparison))
    return {"manifest": manifest, "results": results, "aggregates": aggregates, "comparison": comparison}


def _rate(a: CaseAggregate) -> str:
    return "n/a" if a.pass_rate is None else f"{a.passed}/{a.scored}"


def summary_markdown(manifest: Manifest, configs: list[RunConfig], aggregates: dict[str, dict[str, CaseAggregate]],
                     comparison: dict[str, Any] | None) -> str:
    iso = manifest.isolation
    lines = [f"# agenttrace-runner evaluation `{manifest.evaluation_id[:12]}`", "", f"> {ISOLATION_NOTICE}", "",
             f"- Isolation level: **{iso.level}** (verified: **{str(iso.verified).lower()}**). {iso.notes}",
             f"- Registry `{manifest.registry}`; cases `{manifest.cases_path}` (hash `{manifest.cases_hash[:12]}`); "
             f"repeats {manifest.repeats}; deadline {manifest.deadline_s:g}s (+{manifest.grace_s:g}s grace)",
             f"- Runner {manifest.runner_version}, SDK {manifest.sdk_version}, Python {manifest.python_version}, "
             f"{manifest.platform}", "",
             "| Config | Hash | Case | Passed / scored | Not scorable | Stable | Safety failures | Outcomes |",
             "|---|---|---|---|---|---|---|---|"]
    for cfg in configs:
        for a in aggregates[cfg.name].values():
            lines.append(f"| `{cfg.name}` | `{config_hash(cfg)[:10]}` | `{a.case_id}` | {_rate(a)} | {a.not_scorable} | "
                         f"{'unknown' if a.stable is None else a.stable} | {a.safety_failures} | "
                         f"{', '.join(f'{k}×{v}' for k, v in a.outcomes.items())} |")
    if comparison is not None:
        ci = comparison["bootstrap_ci_95"]
        lines += ["", f"## Advisory comparison: `{configs[0].name}` (baseline) vs `{configs[1].name}` (candidate)", "",
                  f"**Advisory decision: {comparison['decision']}** (advisory only: nothing is gated or promoted)", ""]
        lines += [f"- {r}" for r in comparison["reasons"]] or ["- no reasons recorded"]
        lines += ["", f"- Pairs scored {comparison['n_pairs_scored']} of {comparison['n_cases']}; improved / regressed / "
                  f"unchanged / inconclusive: {comparison['improved']} / {comparison['regressed']} / "
                  f"{comparison['unchanged']} / {comparison['inconclusive']}",
                  f"- Mean pass-rate delta {comparison['mean_delta']}; bootstrap 95% CI "
                  f"{[round(x, 3) for x in ci] if ci else 'n/a'}; exact sign test p {comparison['sign_test_p']}",
                  "- Small case counts indicate direction only, not significance."]
    return "\n".join(lines) + "\n"


def _require_loopback(url: str, what: str) -> None:
    if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"{what} must be on loopback for this development runner: {url}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agenttrace_runner", description="AgentTrace evaluation runner (development "
                                 "isolation only; not production-grade sandboxing)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run cases under one or more configurations")
    r.add_argument("--registry", required=True, help="entrypoint registry 'package.module:ATTRIBUTE'")
    r.add_argument("--cases", required=True, type=Path)
    r.add_argument("--config", action="append", required=True, type=Path, help="config JSON (give two to compare)")
    r.add_argument("--repeats", type=int, default=1, choices=range(1, 11), metavar="1-10")
    r.add_argument("--deadline-s", type=float, default=120.0)
    r.add_argument("--grace-s", type=float, default=5.0)
    r.add_argument("--pass-env", action="append", default=[], help="extra environment variable to forward to agents")
    r.add_argument("--isolation-declared", choices=["container"], default=None,
                   help="record (unverified) that this runner runs inside a container")
    r.add_argument("--endpoint", default="http://127.0.0.1:8000")
    r.add_argument("--out", type=Path, default=None)
    r.add_argument("--keep-workdir", action="store_true", help="keep raw (unredacted) child logs")
    a = ap.parse_args(argv)
    _require_loopback(a.endpoint, "AgentTrace endpoint")
    install_egress_guard()
    registry = load_registry(a.registry)
    configs = [load_config(p) for p in a.config]
    unknown = [c.entrypoint for c in configs if c.entrypoint not in registry]
    if unknown:
        print(f"config refers to entrypoint(s) not in the registry: {unknown}", file=sys.stderr)
        return 2
    cases = load_cases(a.cases)
    out = a.out or Path(tempfile.mkdtemp(prefix="agenttrace-runner-"))
    with httpx.Client(timeout=30.0) as http:
        try:
            http.get(f"{a.endpoint}/api/health").raise_for_status()
        except httpx.HTTPError as exc:
            print(f"AgentTrace API not reachable at {a.endpoint}: {exc}", file=sys.stderr)
            return 2
        for name in sorted({c.entrypoint for c in configs}):
            ep = registry[name]
            if ep.prepare is not None:
                ep.prepare(http, a.endpoint, [c for c in configs if c.entrypoint == name])
        print(f"cases={len(cases)} configs={[c.name for c in configs]} repeats={a.repeats} out={out}")
        res = run_evaluation(registry_spec=a.registry, registry=registry, cases=cases, configs=configs,
                             repeats=a.repeats, deadline_s=a.deadline_s, grace_s=a.grace_s, endpoint=a.endpoint,
                             http=http, out=out, isolation=isolation_for(a.isolation_declared),
                             python_path=default_python_path(a.registry), pass_env=a.pass_env,
                             cases_path=str(a.cases), keep_workdir=a.keep_workdir)
    if res["comparison"] is not None:
        print(f"advisory decision: {res['comparison']['decision']}")
    print(f"wrote {out / 'summary.md'}")
    return 0
