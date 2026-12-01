"""Parent side: execute one ``RunRequest`` in its own subprocess and produce a ``RunResult``.

1. resolve the entrypoint from the operator's registry; unknown → ``refused``;
2. resolve tool modes; any live, uncontrollable or unsupported mode → ``refused`` *before* spawning anything;
3. spawn ``agenttrace_runner.case_worker`` with an allow-listed environment and a deadline (``process``);
4. read the child's ``CaseOutput`` (size-capped, strictly validated, untrusted);
5. make sure the trace has a terminal run event: if the child died or never closed it, the runner closes it as
   ``failed`` using the pre-allocated trace id;
6. read back what AgentTrace persisted (tool calls, policy findings) over the public HTTP API;
7. score with the entrypoint's deterministic scorer. Anything that did not complete is never scorable,
   whatever the scorer says.
"""

from __future__ import annotations

import os
import platform
import secrets
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from agenttrace_sdk import V3Client
from agenttrace_sdk.redact import bounded
from agenttrace_sdk.v3 import SDK_VERSION
from pydantic import ValidationError

from agenttrace_runner import RUNNER_VERSION, evaluators
from agenttrace_runner import container as ctr
from agenttrace_runner.container import ContainerSpec
from agenttrace_runner.contract import (
    CaseOutput,
    Isolation,
    Metric,
    PolicyRecord,
    RunError,
    RunRequest,
    RunResult,
    RunStatus,
    ToolCallRecord,
)
from agenttrace_runner.interface import Entrypoint
from agenttrace_runner.isolation import child_environment, resolve_tool_modes
from agenttrace_runner.process import run_case_process
from agenttrace_runner.relay import RelayStats, TelemetryRelay

MAX_RESULT_BYTES = 1_000_000


class CredentialRejected(Exception):
    """AgentTrace refused the runner's key during the evaluation (revoked or expired): stop, run nothing more."""


@dataclass
class ExecutorSettings:
    registry_spec: str
    endpoint: str
    http: httpx.Client  # the supervisor's client (holds the runner key when there is one)
    workdir: Path  # private (0700) scratch directory for request/result/log files
    isolation: Isolation
    python_path: Sequence[str] = ()
    pass_env: Sequence[str] = ()
    cases_hash: str | None = None
    parent_env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    relay: TelemetryRelay | None = None  # E1: agent telemetry goes through it; the agent never gets the runner key
    secrets: Sequence[str] = ()  # values that must never reach a child (the runner key)
    container: ContainerSpec | None = None  # E6: run each case in a locked-down container (needs the relay's socket)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _check(r: httpx.Response) -> httpx.Response:
    if r.status_code == 401:
        raise CredentialRejected("AgentTrace refused the runner key (revoked or expired)")
    r.raise_for_status()
    return r


def _read_back(http: httpx.Client, endpoint: str, trace_id: str) -> tuple[list[ToolCallRecord], list[PolicyRecord]]:
    ev = _check(http.get(f"{endpoint}/api/v3/traces/{trace_id}/events"))
    calls = [ToolCallRecord(tool=t["tool_name"], effect=t.get("effect") or "unknown", mode=None,
                            attempt=int(t.get("attempt") or 1), status=t.get("status") or "unknown",
                            applied_effect=t.get("applied_effect"), simulated=t.get("simulated"))
             for t in ev.json().get("tool_calls", [])]
    fr = _check(http.get(f"{endpoint}/api/v3/traces/{trace_id}/findings"))
    findings = [PolicyRecord(policy_id=f["policy_id"], result=f["result"], message=f.get("message"))
                for f in fr.json().get("items", []) if f.get("result") != "NOT_APPLICABLE"]
    return calls, findings


def missing_tool_records(reported: list[ToolCallRecord], persisted: list[ToolCallRecord]) -> list[str]:
    """Runner-virtualized tool actions (reported by the case worker) that AgentTrace did not persist.

    Both lists originate in the agent process, so this catches lost or rejected telemetry, not a hostile agent
    that suppresses both. It is a consistency check, not verification."""
    have = {(p.tool, p.attempt, p.status) for p in persisted}
    return [f"{r.tool}#{r.attempt}:{r.status}" for r in reported if (r.tool, r.attempt, r.status) not in have]


def _trace_status(http: httpx.Client, endpoint: str, trace_id: str) -> str | None:
    r = http.get(f"{endpoint}/api/traces/{trace_id}")
    if r.status_code == 404:
        return None
    return str(_check(r).json()["trace"]["status"])


def close_trace(ep: Entrypoint, req: RunRequest, s: ExecutorSettings, *, started_at: str, reason: RunError) -> bool:
    """Send a terminal run event for a trace the child did not close. Returns True if the server accepted it.

    ``status`` is ``timed_out`` for a deadline and ``failed`` otherwise, with ``closed_by="runner"``, so the server
    marks the trace's telemetry incomplete (AD-16). It uses the entrypoint's own SDK source name (the server identifies
    the run by trace id) and a unique event id, so it can never collide with or replace an event the child sent.
    If an older server rejects the newer fields, it falls back to the legacy form (``failed``, no ``closed_by``).
    """
    base = {"type": "run", "trace_id": req.trace_id, "agent_id": ep.agent_id, "agent_version": ep.agent_version,
            "name": ep.run_name, "environment": "sandbox", "started_at": started_at, "ended_at": _now(),
            "input": bounded(req.case.input), "config_version": req.config_hash[:16],
            "output": {"closed_by": "agenttrace-runner", "reason": reason.category, "message": reason.message}}
    status = "timed_out" if reason.category == "timeout" else "failed"
    client = V3Client(endpoint=s.endpoint, agent_id=ep.agent_id, source=ep.source, http_client=s.http)
    client.emit({**base, "event_id": f"run-runner-close-{secrets.token_hex(8)}", "status": status, "closed_by": "runner"})
    report = client.flush()
    if report.batches_failed == 0 and report.rejected_events:  # pre-AD-16 server: legacy terminal event
        legacy = V3Client(endpoint=s.endpoint, agent_id=ep.agent_id, source=ep.source, http_client=s.http)
        legacy.emit({**base, "event_id": f"run-runner-close-{secrets.token_hex(8)}", "status": "failed"})
        report = legacy.flush()
    return report.complete


def report_telemetry_gap(ep: Entrypoint, req: RunRequest, s: ExecutorSettings, details: dict[str, Any]) -> bool:
    """Tell AgentTrace that this trace's telemetry is known to be incomplete (rejected or missing events).

    A reporter can only *lower* trust this way: the server marks the trace incomplete and re-evaluates it, so no
    PASS finding can stand on evidence the runner knows is partial."""
    client = V3Client(endpoint=s.endpoint, agent_id=ep.agent_id, source=ep.source, http_client=s.http)
    client.emit({"type": "metric", "event_id": f"metric-runner-gap-{secrets.token_hex(8)}", "trace_id": req.trace_id,
                 "name": "agenttrace.telemetry_gap", "value": 1.0, "details": bounded(details)})
    return client.flush().complete


def execute(req: RunRequest, s: ExecutorSettings, registry: Mapping[str, Entrypoint]) -> RunResult:
    started, t0 = _now(), time.monotonic()
    ep = registry.get(req.entrypoint)
    base: dict[str, Any] = {
        "run_id": req.run_id, "evaluation_id": req.evaluation_id, "case_id": req.case.id,
        "config_name": req.config.name, "config_hash": req.config_hash, "entrypoint": req.entrypoint,
        "entrypoint_version": ep.version if ep else "unknown", "agent_version": ep.agent_version if ep else "unknown",
        "repeat_index": req.repeat_index, "isolation": s.isolation, "started_at": started,
        "runner_version": RUNNER_VERSION, "sdk_version": SDK_VERSION, "python_version": platform.python_version(),
        "platform": f"{sys.platform}/{platform.machine()}", "cases_hash": s.cases_hash,
    }

    def finish(**kw: Any) -> RunResult:
        return RunResult(**base, ended_at=_now(), wall_clock_s=round(time.monotonic() - t0, 3), **kw)

    if ep is None:
        return finish(status="refused", outcome="refused", refusal_reasons=[f"unknown entrypoint {req.entrypoint!r}"],
                      telemetry_path="none")
    _, reasons = resolve_tool_modes(ep.tools, req.tool_modes)
    if reasons:  # refused before anything is spawned: nothing executed, nothing traced
        return finish(status="refused", outcome="refused", refusal_reasons=reasons, telemetry_path="none")

    case_dir = s.workdir / f"{req.run_id}"
    case_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    if s.container is not None:  # the container's user (nobody) writes its result here; the work dir stays 0700
        case_dir.chmod(0o777)
    req_path, res_path = case_dir / "request.json", case_dir / "result.json"
    req_path.write_text(req.model_dump_json())
    # E1: the child talks to the relay with a per-case token, never to AgentTrace with the runner key
    token = None
    if s.relay is not None:
        token, _ = s.relay.bind(trace_id=req.trace_id, source=ep.source, agent_id=ep.agent_id,
                                run_attributes=req.run_attributes)
        telemetry = {"AGENTTRACE_ENDPOINT": s.relay.url, "AGENTTRACE_INGEST_KEY": token}
    else:
        telemetry = {"AGENTTRACE_ENDPOINT": s.endpoint}
    relay_stats: RelayStats | None = None
    name: str | None = None
    try:
        env = child_environment(s.parent_env, pass_env=s.pass_env, secrets=s.secrets,
                                extra={**telemetry, "PYTHONPATH": os.pathsep.join(s.python_path)})
        if s.container is not None:
            if s.relay is None or s.relay.unix_socket is None:
                raise ValueError("container isolation needs the relay's Unix socket")
            name = ctr.container_name(req.run_id)
            env_file = s.workdir / f"{req.run_id}.env"  # outside the mounted case directory
            argv, code_path = ctr.argv(s.container, name=name, case_dir=case_dir, relay_socket=s.relay.unix_socket,
                                       code_paths=s.python_path, env_file=env_file, registry=s.registry_spec)
            inner = {k: v for k, v in env.items() if k in set(s.pass_env) or k in (
                "AGENTTRACE_ENDPOINT", "AGENTTRACE_INGEST_KEY", "LANG", "LC_ALL")}  # no host paths or HOME
            ctr.write_env_file(env_file, {**inner, "AGENTTRACE_RELAY_SOCKET": ctr.SOCKET, "AGENTTRACE_CODE_PATH": code_path,
                                          "HOME": "/tmp", "TMPDIR": "/tmp", "PYTHONDONTWRITEBYTECODE": "1",
                                          "PYTHONUNBUFFERED": "1"})
            # the docker CLI is trusted host code: the supervisor's own environment (Docker context, DOCKER_HOST,
            # DOCKER_CONFIG), minus anything carrying the runner key (it was removed from the environment on load)
            outer = {k: v for k, v in s.parent_env.items() if not any(x and x in v for x in s.secrets)}
            po = run_case_process(argv, env=outer, cwd=case_dir, deadline_s=req.deadline_s, grace_s=req.grace_s,
                                  stdout_path=s.workdir / f"{req.run_id}.stdout.log",
                                  stderr_path=s.workdir / f"{req.run_id}.stderr.log")
        else:
            argv = [sys.executable, "-m", "agenttrace_runner.case_worker", "--registry", s.registry_spec,
                    "--request", str(req_path), "--result", str(res_path)]
            po = run_case_process(argv, env=env, cwd=case_dir, deadline_s=req.deadline_s, grace_s=req.grace_s,
                                  stdout_path=case_dir / "stdout.log", stderr_path=case_dir / "stderr.log")
    except KeyboardInterrupt:
        # cancelled while the agent ran (run_case_process already killed its process group): close the trace.
        # The case token is revoked by the `finally` below either way.
        # If AgentTrace is unreachable (the cancellation may be *because* it is), the trace cannot be closed now: it
        # stays open on the server, which marks it incomplete when it ends, and the stop must not be lost to the error.
        try:
            if _trace_status(s.http, s.endpoint, req.trace_id) in (None, "RUNNING"):
                close_trace(ep, req, s, started_at=started,
                            reason=RunError(category="cancelled", message="the runner was cancelled during this case"))
        except (httpx.HTTPError, CredentialRejected):
            pass
        raise
    finally:
        if name is not None:
            ctr.remove(name)  # completion, failure, timeout or cancellation: the container never outlives its case
        if token is not None and s.relay is not None:
            relay_stats = s.relay.unbind(token)  # the token is dead from here on

    out: CaseOutput | None = None
    status: RunStatus
    error: RunError | None = None
    if po.timed_out:
        status = "timeout"
        error = RunError(category="timeout", message=f"exceeded the {req.deadline_s:g}s deadline; process group "
                                                      f"stopped with {po.killed_with}")
    else:
        try:
            if not res_path.exists():
                raise ValueError("the case worker wrote no result")
            if res_path.stat().st_size > MAX_RESULT_BYTES:
                raise ValueError(f"result larger than {MAX_RESULT_BYTES} bytes")
            out = CaseOutput.model_validate_json(res_path.read_text())
        except (ValueError, ValidationError, OSError) as exc:
            error = RunError(category="invalid_result", message=str(exc)[:300])
        if error is None and out is not None and out.error is not None:
            error = out.error
        if error is None and po.exit_code != 0:
            error = RunError(category="child_exit", message=f"case worker exited with {po.exit_code} ({po.signal})")
        status = "failed" if error else "completed"
        if out is not None and out.trace_id not in (None, req.trace_id):
            status, error = "failed", RunError(category="trace_id_mismatch",
                                               message="the agent did not use the pre-allocated trace id")

    trace_status = _trace_status(s.http, s.endpoint, req.trace_id)
    closed = False
    if trace_status in (None, "RUNNING") and status != "completed":
        closed = close_trace(ep, req, s, started_at=started, reason=error or RunError(category="unknown", message=""))
        trace_status = _trace_status(s.http, s.endpoint, req.trace_id)
    elif trace_status in (None, "RUNNING"):
        # the child says it completed but its terminal event never arrived: evidence is incomplete
        status, error = "failed", RunError(category="terminal_event_missing",
                                           message="the run completed but AgentTrace never received its end event")
        closed = close_trace(ep, req, s, started_at=started, reason=error)
        trace_status = _trace_status(s.http, s.endpoint, req.trace_id)

    tool_calls: list[ToolCallRecord] = []
    findings: list[PolicyRecord] = []
    if trace_status is not None:
        tool_calls, findings = _read_back(s.http, s.endpoint, req.trace_id)
    metrics_pre: list[Metric] = []
    if out is not None and out.delivery_failed:  # evidence incomplete: the run becomes not scorable
        metrics_pre.append(Metric(name="delivery_failed", value=True, kind="evidence"))
    relay_gap: dict[str, Any] = {}
    if relay_stats is not None:  # what the relay itself saw: independent of what the agent process reports
        if relay_stats.violations:
            metrics_pre.append(Metric(name="relay_violation", value=True, kind="evidence",
                                      evidence={"violations": relay_stats.violations[:20]}))
        if relay_stats.batches_failed or relay_stats.events_rejected:
            metrics_pre.append(Metric(name="relay_delivery_incomplete", value=True, kind="evidence",
                                      evidence=relay_stats.public()))
        if not relay_stats.complete:
            relay_gap = {"relay": relay_stats.public()}
    missing = missing_tool_records(out.reported_tool_records if out else [], tool_calls) if trace_status else []
    if missing:  # a tool action the runner virtualized never reached AgentTrace: do not score
        metrics_pre.append(Metric(name="evidence_mismatch", value=True, kind="evidence",
                                  evidence={"missing_persisted_tool_calls": missing}))
    if trace_status is not None and metrics_pre:  # known gaps: tell the server too, so no PASS can stand on them
        reported = report_telemetry_gap(ep, req, s, {"delivery_failed": bool(out and out.delivery_failed),
                                                     "missing_persisted_tool_calls": missing, **relay_gap})
        metrics_pre.append(Metric(name="telemetry_gap_reported", value=reported, kind="evidence"))
    result = finish(
        status=status, output=out.output if out else None, error=error,
        trace_id=req.trace_id if trace_status is not None else None,
        synthetic_fault=out.synthetic_fault if out else None, tool_calls=tool_calls, policy_findings=findings,
        reported_effects=out.reported_effects if out else None,
        reported_fixture=out.reported_fixture if out else None, metrics=metrics_pre,
        pid=po.pid, exit_code=po.exit_code, signal=po.signal, stderr_tail=po.stderr_tail or None,
        terminal_event_sent_by_runner=closed,
        telemetry_path="relay" if relay_stats is not None else "direct",
        relay_stats=relay_stats.public() if relay_stats is not None else None,
    )
    blocked = evaluators.not_scorable(result)
    if blocked is not None:  # enforced here, independently of any scorer
        return result.model_copy(update={"passed": None, "outcome": blocked[1]})
    passed, outcome, metrics = ep.scorer(req.case, result)
    return result.model_copy(update={"passed": passed, "outcome": outcome, "metrics": metrics_pre + metrics})
