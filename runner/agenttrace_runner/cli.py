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
import re
import shutil
import signal
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from agenttrace_sdk.v3 import SDK_VERSION

from agenttrace_runner import RUNNER_VERSION
from agenttrace_runner.cancel import CancelToken
from agenttrace_runner.container import ContainerError, ContainerSpec, describe_registry
from agenttrace_runner.container import available as container_available
from agenttrace_runner.container import isolation as container_isolation
from agenttrace_runner.container import supported as container_supported
from agenttrace_runner.contract import Case, Isolation, RunConfig, RunRequest, RunResult, canonical_hash, config_hash
from agenttrace_runner.executor import CredentialRejected, ExecutorSettings, execute
from agenttrace_runner.interface import Entrypoint, load_registry
from agenttrace_runner.isolation import (
    ISOLATION_NOTICE,
    install_egress_guard,
    isolation_for,
    resolve_endpoint_addresses,
)
from agenttrace_runner.relay import TelemetryRelay
from agenttrace_runner.remote import (
    DatasetVersion,
    RemoteError,
    RemoteEvaluation,
    fetch_dataset,
    git_context,
    parse_gate,
    parse_side,
    report_verdict,
    request_verdict,
)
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
                   log: Callable[[str], None] = print, use_relay: bool = True, secrets: Sequence[str] = (),
                   identity: dict[str, Any] | None = None, remote: RemoteEvaluation | None = None,
                   dataset: DatasetVersion | None = None, container: ContainerSpec | None = None,
                   interleave: bool = False, cancel: CancelToken | None = None) -> dict[str, Any]:
    """Run every case under every config. With ``use_relay`` (the default) agent telemetry goes through the
    supervisor's loopback relay under ``http``'s credential; the agent processes never receive it.

    With ``remote`` (E3) the evaluation id is the server's, runs the server already accepted are skipped (a resume),
    each result is uploaded as soon as it exists, and the evaluation is finalized at the end, whatever happened.

    ``interleave`` (I3 experiments) runs case by case and repeat by repeat, alternating the configurations, so baseline
    and candidate runs are matched in time (model server load, caches) instead of all baseline runs first.

    ``cancel`` (I4 experiments): set by the heartbeat when AgentTrace cancels the experiment; no case starts after it
    is known, and an in-flight case is interrupted (the same path as an operator's SIGINT/SIGTERM)."""
    evaluation_id = remote.evaluation_id if remote is not None else uuid.uuid4().hex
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
               "Effects and tool records reported by agent processes are claims, not verified enforcement evidence.",
               "Agent telemetry is agent-reported; the relay constrained its trace, source, agent and event types and "
               "submitted it under the runner key (it did not verify its content)." if use_relay else
               "Agent telemetry was sent directly by the agent processes (no relay)."],
        endpoint=endpoint, telemetry_path="relay" if use_relay else "direct", runner_identity=identity,
    )
    if remote is not None and dataset is not None:
        manifest.server_evaluation = {"id": remote.evaluation_id, "resumed": not remote.created,
                                      "dataset_id": dataset.dataset_id, "dataset_name": dataset.name,
                                      "dataset_version": dataset.version}
        manifest.cases_path = f"dataset:{dataset.dataset_id}@{dataset.version}"
        remote.start_heartbeat()
    out.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="agenttrace-runner-work-"))  # created 0700
    if container is not None and not use_relay:
        raise ValueError("container isolation needs the telemetry relay")
    sock_dir = socket_dir(workdir) if container else None
    relay = TelemetryRelay(http, endpoint, unix_socket=sock_dir / "relay.sock" if sock_dir else None
                           ).__enter__() if use_relay else None
    settings = ExecutorSettings(registry_spec=registry_spec, endpoint=endpoint, http=http, workdir=workdir,
                                isolation=isolation, python_path=list(python_path), pass_env=list(pass_env),
                                cases_hash=chash, relay=relay, secrets=list(secrets), container=container)
    results: dict[str, list[RunResult]] = {}
    loop_done = False
    try:
        hashes = {cfg.name: config_hash(cfg) for cfg in configs}
        for cfg in configs:
            results[cfg.name] = []
        slots = ([(cfg, case, k) for case in cases for k in range(repeats) for cfg in configs] if interleave else
                 [(cfg, case, k) for cfg in configs for case in cases for k in range(repeats)])
        for cfg, case, k in slots:
            if cancel is not None:
                cancel.check()  # no new case once AgentTrace has cancelled the experiment
            ch = hashes[cfg.name]
            if remote is not None and (cfg.name, case.id, k) in remote.recorded:
                log(f"  [{cfg.name}] {case.id} r{k}: already recorded on the server; skipped (resume)")
                continue
            attrs = {"agenttrace.runner.evaluation_id": evaluation_id, "agenttrace.runner.case_id": case.id,
                     "agenttrace.runner.repeat": k, "agenttrace.runner.config_name": cfg.name,
                     "agenttrace.runner.config_hash": ch, "agenttrace.runner.version": RUNNER_VERSION,
                     "agenttrace.runner.isolation_level": isolation.level,
                     "agenttrace.runner.isolation_verified": isolation.verified}
            req = RunRequest(run_id=uuid.uuid4().hex, evaluation_id=evaluation_id, entrypoint=cfg.entrypoint,
                             case=case, config=cfg, config_hash=ch, tool_modes=case.tool_modes,
                             trace_id=uuid.uuid4().hex, repeat_index=k, deadline_s=deadline_s,
                             grace_s=grace_s, run_attributes=attrs)
            with cancel.case() if cancel is not None else nullcontext():
                res = execute(req, settings, registry)
            target = out / cfg.name / case.id
            target.mkdir(parents=True, exist_ok=True)
            (target / f"r{k}.json").write_text(res.model_dump_json(indent=2))
            results[cfg.name].append(res)
            uploaded = f" upload={remote.upload(res)}" if remote is not None else ""
            log(f"  [{cfg.name}] {case.id} r{k}: status={res.status} passed={res.passed} "
                f"outcome={res.outcome} trace={res.trace_id} ({res.wall_clock_s:.1f}s){uploaded}")
            if res.relay_stats and res.relay_stats.get("auth_rejected"):
                raise CredentialRejected("AgentTrace refused the runner key during the evaluation")
        loop_done = True
        if cancel is not None:
            cancel.close()  # every case ran: a late cancellation can no longer interrupt the finalization
    except CredentialRejected as exc:
        manifest.status = "aborted"
        manifest.notes.append(f"aborted: {exc}; no further cases were run")
        log(f"aborted: {exc}")
    except KeyboardInterrupt:
        manifest.status = "cancelled"
        if cancel is not None and cancel.reason is not None:
            manifest.notes.append(f"stopped because {cancel.reason}; the in-flight case (if any) was stopped and "
                                  "closed, no further case was started, every uploaded run stays recorded")
            log(f"stopped by AgentTrace: {cancel.reason}")
        else:
            manifest.notes.append("cancelled by the operator (SIGINT/SIGTERM); the in-flight case was stopped and "
                                  "closed")
            log("cancelled")
    finally:
        if relay is not None:
            relay.close()  # listener gone, every case token dead
        if not keep_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        if sock_dir is not None and sock_dir != workdir:
            shutil.rmtree(sock_dir, ignore_errors=True)
        if remote is not None:  # an unexpected error is reported as aborted, never as completed
            _finalize(remote, manifest, log,
                      runner_status=manifest.status if loop_done or manifest.status != "completed" else "aborted")
    manifest.ended_at = datetime.now(UTC).isoformat()
    aggregates = {name: aggregate(rs) for name, rs in results.items()}
    comparison = None
    if container is not None and len(configs) >= 2:
        manifest.notes.append("no local comparison: in container mode no agent scorer runs in the supervisor; the "
                              "server scores the runs (E4) and decides the gate (E5)")
    elif len(configs) >= 2:
        base, cand = aggregates[configs[0].name], aggregates[configs[1].name]
        if base and set(base) == set(cand):
            comparison = compare_repeated(base, cand)
        else:  # e.g. a resumed evaluation: this invocation ran only what the server had not recorded yet
            manifest.notes.append("no local comparison: the configurations' local results cover different cases"
                                  + (" (resumed: the complete record is the server evaluation)"
                                     if remote is not None and not remote.created else ""))
    (out / "manifest.json").write_text(manifest.model_dump_json(indent=2))
    (out / "aggregate.json").write_text(json.dumps(
        {n: {c: a.model_dump() for c, a in ag.items()} for n, ag in aggregates.items()}, indent=2))
    if comparison is not None:
        (out / "comparison.json").write_text(json.dumps(comparison, indent=2))
    (out / "summary.md").write_text(summary_markdown(manifest, configs, aggregates, comparison))
    if manifest.status == "cancelled":
        raise KeyboardInterrupt  # the caller (CLI) exits 130 after the partial outputs were written
    return {"manifest": manifest, "results": results, "aggregates": aggregates, "comparison": comparison}


def socket_dir(workdir: Path) -> Path:
    """Where the relay's Unix socket lives (E6). Socket paths are limited to ~104-108 bytes, so a long work directory
    (a deep TMPDIR) gets a separate private 0700 directory under /tmp instead; it is removed at the end."""
    if len(str(workdir / "relay.sock")) <= 100:
        return workdir
    base = os.environ.get("AGENTTRACE_RUNNER_SOCKET_DIR") or "/tmp"  # read by the supervisor only
    return Path(tempfile.mkdtemp(prefix="at-relay-", dir=base))


def _finalize(remote: RemoteEvaluation, manifest: Manifest, log: Callable[[str], None], *, runner_status: str) -> None:
    """Close the server evaluation with what the runner observed. The server decides completed vs incomplete from the
    runs it accepted and verified, not from this report."""
    notes = [f"upload failed: {f}" for f in remote.failed] + [f"upload conflict: {c}" for c in remote.conflicts]
    final = remote.finalize(runner_status, notes)
    info = manifest.server_evaluation if manifest.server_evaluation is not None else {}
    info.update({"uploaded": remote.uploaded, "duplicates": remote.duplicates, "upload_failures": remote.failed,
                 "upload_conflicts": remote.conflicts,
                 "server_status": final["status"] if final else "unknown (finalize did not reach the server)",
                 "server_status_reason": final.get("status_reason") if final else None})
    manifest.server_evaluation = info
    if remote.failed or remote.conflicts:
        manifest.notes.append(f"{len(remote.failed)} run(s) not uploaded and {len(remote.conflicts)} refused by the "
                              "server; their results exist only in this directory")
    log(f"server evaluation {remote.evaluation_id}: {info['server_status']}"
        + (f" ({info['server_status_reason']})" if info.get("server_status_reason") else ""))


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


def main(argv: list[str] | None = None) -> int:
    """Exit codes: 0 done (with --gate: the verdict is PASS), 1 aborted (the runner key was refused mid-run),
    2 configuration, credential or verdict-request error (nothing executed, or no verdict recorded), 3 gate FAIL,
    4 gate INCONCLUSIVE, 130 cancelled. ``experiment`` (I3) uses the same codes for the E5 verdict it concludes with."""
    from agenttrace_runner import credentials as cred

    ap = argparse.ArgumentParser(prog="agenttrace_runner", description="AgentTrace evaluation runner (development "
                                 "isolation only; not production-grade sandboxing)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run cases under one or more configurations")
    r.add_argument("--registry", required=True, help="entrypoint registry 'package.module:ATTRIBUTE'")
    src = r.add_mutually_exclusive_group(required=True)
    src.add_argument("--cases", type=Path, help="local cases JSONL (nothing is recorded on the server)")
    src.add_argument("--dataset", help="server dataset '<id>' (latest version) or '<id>@<version>': runs it as a "
                                       "durable evaluation (E3) under the runner key")
    r.add_argument("--idempotency-key", default=None,
                   help="with --dataset: identifies this evaluation; rerun with the same key to resume after a crash")
    r.add_argument("--git-repository", default=None)
    r.add_argument("--git-sha", default=None)
    r.add_argument("--git-ref", default=None)
    r.add_argument("--git-base-sha", default=None)
    r.add_argument("--pull-request", type=int, default=None)
    r.add_argument("--config", action="append", required=True, type=Path, help="config JSON (give two to compare)")
    r.add_argument("--repeats", type=int, default=1, choices=range(1, 11), metavar="1-10")
    r.add_argument("--deadline-s", type=float, default=120.0)
    r.add_argument("--grace-s", type=float, default=5.0)
    r.add_argument("--pass-env", action="append", default=[], help="extra environment variable to forward to agents")
    r.add_argument("--isolation", choices=["process", "container"], default="process",
                   help="process: one subprocess per case (development guards); container: one locked-down container "
                        "per case (no network, non-root, no capabilities, read-only root, limits; E6)")
    r.add_argument("--container-image", default=None, help="with --isolation container: the agent image "
                                                           "(the runner and SDK are mounted read-only from this host)")
    r.add_argument("--container-memory", default="512m")
    r.add_argument("--container-cpus", default="1")
    r.add_argument("--container-pids", type=int, default=128)
    r.add_argument("--max-runs", type=int, default=None,
                   help="refuse, before anything runs, if cases x repeats x configs exceeds this budget")
    r.add_argument("--isolation-declared", choices=["container"], default=None,
                   help="record (unverified) that this runner runs inside a container")
    r.add_argument("--endpoint", default="http://127.0.0.1:8000",
                   help="AgentTrace origin: https://… (plain http only for loopback development)")
    r.add_argument("--api-key-file", type=Path, default=None,
                   help=f"runner API key file (mode 0600). Or set {cred.ENV_KEY}. There is no flag for the key itself")
    r.add_argument("--delete-api-key-file", action="store_true",
                   help="delete the key file once it has been read (an ephemeral CI secret file)")
    r.add_argument("--api-key-fd", type=int, default=None, help=argparse.SUPPRESS)  # internal: see credentials.py
    r.add_argument("--ca-file", type=Path, default=None, help="extra CA certificate(s) for the endpoint's TLS")
    r.add_argument("--out", type=Path, default=None)
    r.add_argument("--keep-workdir", action="store_true", help="keep raw (unredacted) child logs")
    r.add_argument("--gate", default=None, help="with --dataset and two configs: after the run, ask AgentTrace for "
                                                "the gate verdict (first config = baseline, second = candidate); "
                                                "exit 0 only for PASS (3 FAIL, 4 INCONCLUSIVE)")
    x = sub.add_parser("experiment", help="execute an approved improvement experiment (I3): recompute the candidate "
                                          "locally, run baseline and candidate, conclude on AgentTrace")
    x.add_argument("--experiment", required=True, help="the experiment id (32 hex)")
    x.add_argument("--registry", required=True, help="entrypoint registry 'package.module:ATTRIBUTE'")
    x.add_argument("--baseline-config", required=True, type=Path,
                   help="this agent's baseline configuration JSON (its hash must be the experiment's baseline hash)")
    x.add_argument("--surface", type=Path, default=None, required=True,
                   help="the surface JSON this operator declared changeable; the experiment's surface must match it")
    x.add_argument("--grace-s", type=float, default=5.0)
    x.add_argument("--pass-env", action="append", default=[], help="extra environment variable to forward to agents")
    x.add_argument("--isolation", choices=["process", "container"], default="process",
                   help="process: one subprocess per case (development guards); container: one locked-down container "
                        "per case (no network, non-root, no capabilities, read-only root, limits; E6)")
    x.add_argument("--container-image", default=None, help="with --isolation container: the agent image "
                                                           "(the runner and SDK are mounted read-only from this host)")
    x.add_argument("--container-memory", default="512m")
    x.add_argument("--container-cpus", default="1")
    x.add_argument("--container-pids", type=int, default=128)
    x.add_argument("--isolation-declared", choices=["container"], default=None,
                   help="record (unverified) that this runner runs inside a container")
    x.add_argument("--endpoint", default="http://127.0.0.1:8000",
                   help="AgentTrace origin: https://… (plain http only for loopback development)")
    x.add_argument("--api-key-file", type=Path, default=None,
                   help=f"runner API key file (mode 0600). Or set {cred.ENV_KEY}. There is no flag for the key itself")
    x.add_argument("--delete-api-key-file", action="store_true",
                   help="delete the key file once it has been read (an ephemeral CI secret file)")
    x.add_argument("--api-key-fd", type=int, default=None, help=argparse.SUPPRESS)  # internal: see credentials.py
    x.add_argument("--ca-file", type=Path, default=None, help="extra CA certificate(s) for the endpoint's TLS")
    x.add_argument("--out", type=Path, default=None)
    x.add_argument("--keep-workdir", action="store_true", help="keep raw (unredacted) child logs")
    g = sub.add_parser("verdict", help="get the gate verdict for a baseline and a candidate (exit 0 only for PASS)")
    g.add_argument("--gate", required=True, help="'<gate id>' (latest version) or '<gate id>@<version>'")
    g.add_argument("--baseline", required=True, help="'<evaluation id>:<configuration name>'")
    g.add_argument("--candidate", required=True, help="'<evaluation id>:<configuration name>'")
    g.add_argument("--endpoint", default="http://127.0.0.1:8000")
    g.add_argument("--api-key-file", type=Path, default=None)
    g.add_argument("--ca-file", type=Path, default=None)
    g.add_argument("--out", type=Path, default=None, help="write the verdict JSON here")
    sub.add_parser("ci", help="GitHub Agent CI steps (E6): policy | run-side | gate | decide", add_help=False)
    sub.add_parser("release-patch", help="verify an APPROVED release bundle and write the candidate (I5)",
                   add_help=False)
    sub.add_parser("loop", help="run the approved experiments of an improvement loop (I4), one at a time",
                   add_help=False)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["ci"]:
        from agenttrace_runner.ci import main as ci_main

        return ci_main(raw_argv[1:])
    if raw_argv[:1] == ["release-patch"]:
        from agenttrace_runner.release import main as release_main

        return release_main(raw_argv[1:])
    if raw_argv[:1] == ["loop"]:
        from agenttrace_runner.loopmode import main as loop_main

        return loop_main(raw_argv[1:])
    a = ap.parse_args(argv)
    if a.cmd == "verdict":
        return verdict_main(a)
    surface_local: dict[str, Any] | None = None
    if a.cmd == "experiment":
        from agenttrace_runner import experiment as xmod

        if not re.match(r"^[0-9a-f]{32}$", a.experiment):
            print("error: --experiment must be a 32-hex experiment id", file=sys.stderr)
            return 2
        try:
            surface_local = json.loads(a.surface.read_text())
        except (OSError, ValueError) as exc:
            print(f"error: --surface: {exc}", file=sys.stderr)
            return 2
        # filled in from the experiment once it has been fetched and verified
        a.config, a.cases, a.dataset, a.idempotency_key, a.gate = [a.baseline_config], None, None, None, None
        a.repeats, a.max_runs, a.deadline_s = 1, None, 120.0
        a.git_repository = a.git_sha = a.git_ref = a.git_base_sha = a.pull_request = None
    if a.gate and (not a.dataset or len(a.config) < 2):
        print("error: --gate needs --dataset and two --config files (baseline, then candidate)", file=sys.stderr)
        return 2
    try:
        endpoint = cred.validate_endpoint(a.endpoint)
        credential: cred.RunnerCredential | None
        if a.api_key_fd is not None:  # the re-executed supervisor: the key arrives through the pipe only
            credential = cred.read_credential_fd(a.api_key_fd)
        else:
            credential = cred.load_credential(a.api_key_file)  # also removes the key variable from this environment
            if credential is not None and a.delete_api_key_file and a.api_key_file is not None:
                a.api_key_file.unlink()
            if credential is not None and argv is None and os.name == "posix":
                cred.reexec_without_credential(credential, raw_argv)  # does not return
        cred.harden_process()
        if credential is None and not endpoint.startswith("http://"):
            raise cred.CredentialError(f"an https endpoint needs a runner key (--api-key-file or {cred.ENV_KEY})")
    except cred.CredentialError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    # the supervisor may reach the endpoint and loopback; agent processes only loopback (the relay, fixtures)
    install_egress_guard(allowed_hosts=resolve_endpoint_addresses(endpoint) if endpoint.startswith("https") else ())
    spec: ContainerSpec | None = None
    registry: Mapping[str, Entrypoint] = {}
    if a.isolation == "container":
        try:
            if not a.container_image:
                raise ContainerError("--isolation container needs --container-image")
            spec = ContainerSpec(image=a.container_image, memory=a.container_memory, cpus=a.container_cpus,
                                 pids=a.container_pids)
            if (why := container_supported()) is not None:
                raise ContainerError(why)
            if not container_available():
                raise ContainerError("the Docker daemon is not reachable")
            # E6: the supervisor holds the key; it never imports agent code. The registry is described inside a
            # locked-down container and represented by inert stubs (no fn, no scorer, no prepare on the host).
            with tempfile.TemporaryDirectory(prefix="agenttrace-describe-") as d:
                registry = describe_registry(spec, registry=a.registry, code_paths=default_python_path(a.registry),
                                             workdir=Path(d))
        except ContainerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if spec is None:
        registry = load_registry(a.registry)
    configs = [load_config(p) for p in a.config]
    unknown = [c.entrypoint for c in configs if c.entrypoint not in registry]
    if unknown:
        print(f"config refers to entrypoint(s) not in the registry: {unknown}", file=sys.stderr)
        return 2
    if (a.dataset or a.cmd == "experiment") and credential is None:
        print("error: --dataset needs a runner key (--api-key-file or the key variable)", file=sys.stderr)
        return 2
    if a.idempotency_key is not None and not a.dataset:
        print("error: --idempotency-key applies only to --dataset", file=sys.stderr)
        return 2
    isolation_label = container_isolation(spec) if spec else isolation_for(a.isolation_declared)
    cases = load_cases(a.cases) if a.cases else []
    if a.cases and a.max_runs is not None and len(cases) * a.repeats * len(configs) > a.max_runs:
        print(f"error: {len(cases)} cases x {a.repeats} repeats x {len(configs)} configs exceeds --max-runs "
              f"{a.max_runs}; nothing was run", file=sys.stderr)
        return 2
    out = a.out or Path(tempfile.mkdtemp(prefix="agenttrace-runner-"))
    signal.signal(signal.SIGTERM, _cancel)
    signal.signal(signal.SIGINT, _cancel)
    with cred.supervisor_client(endpoint, credential, ca_file=a.ca_file) as http:
        identity = None
        try:
            http.get(f"{endpoint}/api/health").raise_for_status()
            if credential is not None:
                eps = [registry[c.entrypoint] for c in configs]
                identity = cred.preflight(http, sources={e.source for e in eps}, agents={e.agent_id for e in eps})
                print(f"authenticated as runner key {identity.name} ({identity.prefix}…), sources {list(identity.sources)}")
        except (httpx.HTTPError, cred.CredentialError) as exc:
            print(f"error: {exc if isinstance(exc, cred.CredentialError) else f'AgentTrace not reachable at {endpoint}: {type(exc).__name__}'}",
                  file=sys.stderr)
            return 2
        exp = None
        cancel: CancelToken | None = None
        if a.cmd == "experiment":
            cancel = CancelToken()
            try:
                exp = xmod.fetch(http, endpoint, a.experiment)
                ep0 = registry[configs[0].entrypoint]
                configs = [configs[0], xmod.prepare(exp, baseline=configs[0], surface_local=surface_local,
                                                    key_identity=identity, agent_id=ep0.agent_id, source=ep0.source)]
            except RemoteError as exc:
                print(f"error: {exc}; nothing was run", file=sys.stderr)
                return 2
            b = exp.body
            a.dataset = f"{b['dataset']['id']}@{b['dataset']['version']}"
            a.repeats, a.max_runs, a.deadline_s = b["repeats"], b["max_runs"], float(b["deadline_s"])
            a.idempotency_key = f"exp-{exp.id}"
            print(f"experiment {exp.id}: proposal {b['proposal']['id'][:12]} ({b['proposal']['origin']}, "
                  f"{b['proposal']['author']}); baseline {config_hash(configs[0])[:12]} verified; candidate "
                  f"{config_hash(configs[1])[:12]} recomputed locally and verified")
        dataset: DatasetVersion | None = None
        remote: RemoteEvaluation | None = None
        if a.dataset:
            try:
                dataset = fetch_dataset(http, endpoint, a.dataset)
                agents = {registry[c.entrypoint].agent_id for c in configs}
                if agents != {dataset.agent_id}:
                    raise RemoteError(f"dataset {dataset.name!r} is for agent {dataset.agent_id!r}; the "
                                      f"configurations run {sorted(agents)}")
                cases = dataset.cases
                if a.max_runs is not None and len(cases) * a.repeats * len(configs) > a.max_runs:
                    raise RemoteError(f"{len(cases)} cases x {a.repeats} repeats x {len(configs)} configs exceeds "
                                      f"--max-runs {a.max_runs}; nothing was run")
                key = a.idempotency_key or uuid.uuid4().hex
                iso = isolation_label
                if exp is not None:
                    if dataset.content_hash != exp.body["dataset"]["content_hash"]:
                        raise RemoteError("the dataset version's hash is not the experiment's pinned hash")
                    exp.claim({"runner_version": RUNNER_VERSION, "sdk_version": SDK_VERSION,
                               "python_version": platform.python_version(),
                               "platform": f"{sys.platform}/{platform.machine()}", "isolation": iso.model_dump(),
                               "baseline_config_hash": config_hash(configs[0]),
                               "candidate_config_hash": config_hash(configs[1])})
                remote = RemoteEvaluation.create(
                    http, endpoint, dataset=dataset, configs=configs, repeats=a.repeats, idempotency_key=key,
                    runner={"version": RUNNER_VERSION, "sdk_version": SDK_VERSION,
                            "python_version": platform.python_version(),
                            "platform": f"{sys.platform}/{platform.machine()}", "isolation": iso.model_dump()},
                    git=git_context(repository=a.git_repository, sha=a.git_sha, ref=a.git_ref,
                                    base_sha=a.git_base_sha, pull_request=a.pull_request))
            except (RemoteError, httpx.HTTPError) as exc:
                print(f"error: {exc if isinstance(exc, RemoteError) else type(exc).__name__}", file=sys.stderr)
                return 2
            if exp is not None:
                try:
                    exp.attach(remote.evaluation_id)
                except RemoteError as exc:
                    print(f"error: {exc}; nothing was run", file=sys.stderr)
                    remote.finalize("aborted", [str(exc)[:400]])
                    return 2
                exp.start_heartbeat(cancel=cancel)
            print(f"dataset {dataset.name} v{dataset.version} ({len(cases)} cases, {dataset.content_hash[:12]}); "
                  f"evaluation {remote.evaluation_id} {'created' if remote.created else 'resumed'} "
                  f"(idempotency key {key}; rerun with --idempotency-key {key} to resume)")
        if spec is not None and any(registry[c.entrypoint].prepare is not None for c in configs):
            print("error: an entrypoint has a parent-side prepare hook, which would run agent code in the supervisor "
                  "(it holds the key): not allowed with --isolation container", file=sys.stderr)
            return 2
        for name in sorted({c.entrypoint for c in configs}):
            ep = registry[name]
            if ep.prepare is not None:
                ep.prepare(http, endpoint, [c for c in configs if c.entrypoint == name])
        print(f"cases={len(cases)} configs={[c.name for c in configs]} repeats={a.repeats} out={out}")
        try:
            res = run_evaluation(registry_spec=a.registry, registry=registry, cases=cases, configs=configs,
                                 repeats=a.repeats, deadline_s=a.deadline_s, grace_s=a.grace_s, endpoint=endpoint,
                                 http=http, out=out, isolation=isolation_label,
                                 python_path=default_python_path(a.registry), pass_env=a.pass_env,
                                 cases_path=str(a.cases or f"dataset:{a.dataset}"), keep_workdir=a.keep_workdir,
                                 secrets=[credential.reveal()] if credential else [],
                                 identity=identity.public() if identity else None, remote=remote, dataset=dataset,
                                 container=spec, interleave=exp is not None, cancel=cancel)
        except KeyboardInterrupt:
            if exp is not None:
                exp.stop_heartbeat()
                if cancel is not None and cancel.reason is not None:
                    print(f"experiment {exp.id} stopped: {cancel.reason}. The runs already uploaded stay recorded; "
                          "the experiment was not concluded, so it has no verdict", file=sys.stderr)
                else:
                    print(f"experiment {exp.id} left RUNNING: conclude it (operate) or let its lease expire",
                          file=sys.stderr)
            print(f"cancelled; partial results in {out}", file=sys.stderr)
            return 130
        if res["comparison"] is not None:
            print(f"advisory decision: {res['comparison']['decision']}")
        print(f"wrote {out / 'summary.md'}")
        if exp is not None:
            try:
                concluded = exp.conclude()
            except RemoteError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1 if res["manifest"].status == "aborted" else 2
            xmod.write(out, concluded, configs[1])
            return xmod.report(concluded)
        if res["manifest"].status == "aborted":
            return 1
        if a.gate and remote is not None:
            try:
                v = request_verdict(http, endpoint, a.gate, {"evaluation_id": remote.evaluation_id,
                                                             "config": configs[0].name},
                                    {"evaluation_id": remote.evaluation_id, "config": configs[1].name})
            except RemoteError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            (out / "verdict.json").write_text(json.dumps(v, indent=2, default=str))
            return report_verdict(v)
    return 0


def verdict_main(a: argparse.Namespace) -> int:
    """`verdict`: no agent runs here, so the key is only read (no re-exec); the verdict is decided by AgentTrace."""
    from agenttrace_runner import credentials as cred

    try:
        endpoint = cred.validate_endpoint(a.endpoint)
        credential = cred.load_credential(a.api_key_file)
        cred.harden_process()
        if credential is None and not endpoint.startswith("http://"):
            raise cred.CredentialError(f"an https endpoint needs a runner key (--api-key-file or {cred.ENV_KEY})")
        baseline, candidate = parse_side(a.baseline, "baseline"), parse_side(a.candidate, "candidate")
        parse_gate(a.gate)
    except (cred.CredentialError, RemoteError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    with cred.supervisor_client(endpoint, credential, ca_file=a.ca_file) as http:
        try:
            v = request_verdict(http, endpoint, a.gate, baseline, candidate)
        except (RemoteError, httpx.HTTPError) as exc:
            print(f"error: {exc if isinstance(exc, RemoteError) else type(exc).__name__}", file=sys.stderr)
            return 2
    if a.out is not None:
        a.out.write_text(json.dumps(v, indent=2, default=str))
    return report_verdict(v)


def _cancel(signum: int, frame: object) -> None:
    """One-shot: the first SIGTERM/SIGINT cancels (the in-flight case is stopped and its trace closed, the relay shut
    down, partial results written); further signals are ignored so they cannot interrupt that cleanup."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


if __name__ == "__main__":
    sys.exit(main())
