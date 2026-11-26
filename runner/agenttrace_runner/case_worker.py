"""Child process: run exactly one case and write a ``CaseOutput`` file. Agent code runs here; it is not trusted.

    python -m agenttrace_runner.case_worker --registry MODULE:ATTR --request request.json --result result.json

The egress guard is installed before the agent's module is imported. Tool modes are re-checked here (defence in
depth: the parent already refused unsafe requests). The trace uses the parent's pre-allocated trace id, so the
parent can close the trace if this process dies. The result file is written atomically (temp file + rename).
Exit codes: 0 = a CaseOutput was written (the agent itself may have failed: see ``error``); 3 = request refused;
anything else = the worker crashed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from agenttrace_runner.isolation import install_egress_guard


def _write(path: Path, payload: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload)
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    install_egress_guard()  # first: before any agent code is imported
    ap = argparse.ArgumentParser(description="agenttrace-runner case worker (one case per process)")
    ap.add_argument("--registry", required=True)
    ap.add_argument("--request", required=True, type=Path)
    ap.add_argument("--result", required=True, type=Path)
    a = ap.parse_args(argv)

    from agenttrace_sdk import trace_run

    from agenttrace_runner.contract import CaseOutput, RunError, RunRequest
    from agenttrace_runner.interface import default_client, load_registry
    from agenttrace_runner.isolation import resolve_tool_modes
    from agenttrace_runner.tools import ToolSet

    req = RunRequest.model_validate_json(a.request.read_text())
    ep = load_registry(a.registry).get(req.entrypoint)
    if ep is None:
        _write(a.result, CaseOutput(error=RunError(category="unknown_entrypoint", message=req.entrypoint)).model_dump_json())
        return 3
    modes, reasons = resolve_tool_modes(ep.tools, req.tool_modes)
    if reasons:
        _write(a.result, CaseOutput(error=RunError(category="refused", message="; ".join(reasons))).model_dump_json())
        return 3
    # E1: AGENTTRACE_ENDPOINT is the supervisor's loopback relay and AGENTTRACE_INGEST_KEY this case's relay token
    # (never the runner's AgentTrace key). Agents that build their own SDK client get the same pre-configured client.
    import httpx

    token = os.environ.get("AGENTTRACE_INGEST_KEY")
    sock = os.environ.get("AGENTTRACE_RELAY_SOCKET")  # E6 container mode: no network, the relay's Unix socket only
    http = httpx.Client(timeout=15.0, trust_env=False,
                        transport=httpx.HTTPTransport(uds=sock) if sock else None,
                        headers={"Authorization": f"Bearer {token}"} if token else {})
    client = default_client(ep, os.environ["AGENTTRACE_ENDPOINT"], http)
    tools = ToolSet(ep.tools, modes, fixtures=req.case.fixtures, client=client, config_hash=req.config_hash,
                    trace_id=req.trace_id, run_attributes=req.run_attributes)
    try:
        if ep.instrumentation == "runner":
            with trace_run(client, ep.run_name, input=req.case.input, environment="sandbox",
                           agent_version=ep.agent_version, config_version=req.config_hash[:16],
                           trace_id=req.trace_id, attributes=req.run_attributes) as root:
                res = ep.fn(req.case.input, req.config.settings, tools)
                root.set_output(res.output)
        else:
            res = ep.fn(req.case.input, req.config.settings, tools)
        out = CaseOutput(output=res.output, trace_id=res.trace_id or req.trace_id, synthetic_fault=res.synthetic_fault,
                         reported_fixture=res.reported_fixture,
                         reported_effects={"applied": tools.store.applied} if ep.instrumentation == "runner" else None,
                         reported_tool_records=tools.records, delivery_failed=res.delivery_failed)
    except Exception as exc:  # the agent failed; recorded, never scored as a pass
        out = CaseOutput(trace_id=req.trace_id, reported_tool_records=tools.records,
                         error=RunError(category=type(exc).__name__, message=str(exc)[:500]))
    report = client.flush()
    # any failed batch, dropped event or event rejected by ingest means the persisted evidence is incomplete
    if not report.complete or client.dropped_events or report.errors:
        out = out.model_copy(update={"delivery_failed": True})
    _write(a.result, out.model_dump_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
