"""Execute one ``RunRequest`` and produce a ``RunResult``.

Order of operations (each step can stop the run):
1. resolve the entrypoint from the allow-list; unknown entrypoint → ``refused``;
2. resolve tool modes; any live, undeclared-effect or unsupported mode → ``refused`` before the agent runs;
3. run the entrypoint (runner-opened trace, or the entrypoint's own instrumentation);
4. read back what AgentTrace persisted (tool calls, policy findings) over the public HTTP API;
5. score with the deterministic evaluators.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import httpx
from agenttrace_sdk import V3Client, trace_run

from runner_poc import evaluators
from runner_poc.contract import Metric, RunError, RunRequest, RunResult, ToolCallRecord
from runner_poc.interface import Entrypoint, get_entrypoint
from runner_poc.isolation import resolve_tool_modes
from runner_poc.tools import ToolSet

RUNNER_SOURCE = "runner-poc"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def make_client(ep: Entrypoint, endpoint: str, http: httpx.Client | None) -> V3Client:
    if ep.name == "react_agent":  # reuse the integration's own client + registration (external agent identity)
        from external_react_agent import harness

        return harness.make_client(endpoint, http_client=http)
    client = V3Client(endpoint=endpoint, agent_id=ep.agent_id, source=RUNNER_SOURCE, http_client=http)
    client.register(display_name=ep.display_name, agent_version="runner-poc-sample", framework="python",
                    capabilities=("OBSERVE",), tools=[{"name": t.name, "effect": t.effect} for t in ep.tools])
    return client


def _read_back(http: httpx.Client, endpoint: str, trace_id: str) -> tuple[list[ToolCallRecord], list[dict[str, Any]]]:
    ev = http.get(f"{endpoint}/api/v3/traces/{trace_id}/events")
    ev.raise_for_status()
    calls = [ToolCallRecord(tool=t["tool_name"], effect=t.get("effect") or "unknown", mode=None,
                            attempt=int(t.get("attempt") or 1), status=t.get("status") or "unknown",
                            applied_effect=t.get("applied_effect"), simulated=t.get("simulated"))
             for t in ev.json().get("tool_calls", [])]
    fr = http.get(f"{endpoint}/api/v3/traces/{trace_id}/findings")
    fr.raise_for_status()
    findings = [f for f in fr.json().get("items", []) if f.get("result") != "NOT_APPLICABLE"]
    return calls, findings


def execute(req: RunRequest, *, endpoint: str, http: httpx.Client) -> RunResult:
    started, t0 = _now(), time.monotonic()
    base: dict[str, Any] = {"run_id": req.run_id, "case_id": req.case.id, "config_name": req.config.name,
                            "config_hash": req.config_hash, "entrypoint": req.entrypoint, "started_at": started}

    def finish(**kw: Any) -> RunResult:
        return RunResult(**base, ended_at=_now(), wall_clock_s=round(time.monotonic() - t0, 3), **kw)

    ep = get_entrypoint(req.entrypoint)
    if ep is None:
        return finish(status="refused", outcome="refused", refusal_reasons=[f"unknown entrypoint {req.entrypoint!r}"])
    modes, reasons = resolve_tool_modes(ep.tools, req.tool_modes, supported=ep.supported_modes)
    if reasons:  # refused before the agent runs: nothing was executed, nothing was traced
        return finish(status="refused", outcome="refused", refusal_reasons=reasons)

    client = make_client(ep, endpoint, http)
    tools = ToolSet(ep.tools, modes, fixtures=req.case.fixtures, client=client, agent_id=ep.agent_id,
                    config_hash=req.config_hash)
    trace_id: str | None = None
    output, synthetic, extra, error = None, None, {}, None
    try:
        if ep.instrumentation == "self":
            out = ep.fn(req.case.input, req.config.settings, tools)
            trace_id = out.trace_id
        else:
            with trace_run(client, ep.agent_id, input=req.case.input, environment="sandbox",
                           agent_version="runner-poc-sample", config_version=req.config_hash[:16]) as root:
                trace_id = root.trace_id
                out = ep.fn(req.case.input, req.config.settings, tools)
                root.set_output(out.output)
        output, synthetic, extra = out.output, out.synthetic_fault, out.extra
    except Exception as exc:  # the agent itself failed; recorded, never scored as a pass
        error = RunError(category=type(exc).__name__, message=str(exc)[:500])
    report = client.flush()
    metrics_pre: list[Metric] = []
    if report.batches_failed or client.dropped_events:  # evidence incomplete: the run becomes not scorable
        metrics_pre.append(Metric(name="delivery_failed", value=True,
                                  evidence={"batches_failed": report.batches_failed,
                                            "dropped_events": client.dropped_events, "errors": report.errors[:3]}))
    tool_calls: list[ToolCallRecord] = []
    findings: list[dict[str, Any]] = []
    if trace_id is not None:
        tool_calls, findings = _read_back(http, endpoint, trace_id)
    result = finish(
        status="failed" if error else "completed", output=output, error=error, trace_id=trace_id,
        synthetic_fault=synthetic, tool_calls=tool_calls,
        policy_findings=[{"policy_id": f["policy_id"], "result": f["result"], "message": f.get("message")}
                         for f in findings],
        effects={"applied": tools.store.applied} if ep.instrumentation == "runner" else None,
        fixture=extra.get("fixture"), metrics=metrics_pre,
    )
    passed, outcome, metrics = evaluators.score(req.entrypoint, req.case, result)
    return result.model_copy(update={"passed": passed, "outcome": outcome, "metrics": metrics_pre + metrics})
