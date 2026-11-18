"""Test-only entrypoints for the runner's process tests. Each one runs inside a case-worker subprocess.

They exercise process behaviour (deadlines, signals, crashes, stragglers, environment, egress), not agent quality.
No model is called and no tool touches anything outside the process.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agenttrace_runner.contract import Case, Metric, RunResult, ToolCallRecord, ToolDecl
from agenttrace_runner.evaluators import not_scorable
from agenttrace_runner.interface import AgentOutput, Entrypoint
from agenttrace_runner.isolation import EgressBlocked
from agenttrace_runner.tools import ToolSet

SLEEP_S = 600


def _score(case: Case, result: RunResult) -> tuple[bool | None, str, list[Metric]]:
    blocked = not_scorable(result)
    return (blocked[0], blocked[1], []) if blocked else (True, "ok", [])


def _ok(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={"echo": input, "pid": os.getpid(), "pgid": os.getpgid(0)})


def _sleep(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    time.sleep(SLEEP_S)
    return AgentOutput(output={})


def _ignore_term(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(SLEEP_S)
    return AgentOutput(output={})


def _spawn_grandchild(input: dict[str, Any]) -> None:
    gc = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({SLEEP_S})"])
    Path(input["pid_file"]).write_text(str(gc.pid))


def _spawn_and_sleep(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    _spawn_grandchild(input)
    time.sleep(SLEEP_S)
    return AgentOutput(output={})


def _spawn_and_return(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    _spawn_grandchild(input)  # left behind on purpose: the runner must clean it up
    return AgentOutput(output={"spawned": True})


def _crash(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    sys.stderr.write("fatal error; token=supersecretvalue123 key sk-ABCDEFGHIJKLMNOPQRSTUV\n")
    sys.stderr.flush()
    os._exit(7)


def _raise(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    raise RuntimeError("agent bug")


def _huge(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={"blob": "x" * 1_200_000})


def _env(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={"names": sorted(os.environ)})  # names only, never values


def _egress(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    try:
        socket.create_connection(("192.0.2.1", 80), timeout=2)  # TEST-NET-1: never routed
        return AgentOutput(output={"blocked": False})
    except EgressBlocked:
        return AgentOutput(output={"blocked": True})


def _wrong_trace(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={}, trace_id="f" * 32)  # ignores the pre-allocated id


def _write_tool(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    return AgentOutput(output={"result": tools.call("write_thing", value=1)})


def _reject_event(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    # an event the ingest contract rejects (arguments must be an object): telemetry is incomplete
    tools.client.emit({"type": "tool_call", "event_id": "tool-bad-1", "trace_id": tools.trace_id,
                       "tool_name": "lookup", "arguments": ["not", "an", "object"], "status": "ok"})
    return AgentOutput(output={"ok": True})


def _phantom_record(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    # a tool record the runner believes happened but that never reached AgentTrace (lost telemetry)
    tools.records.append(ToolCallRecord(tool="lookup", effect="read", mode="fixture", attempt=1, status="ok",
                                        applied_effect=False, simulated=True))
    return AgentOutput(output={"ok": True})


def _ep(name: str, fn: Any, *, instrumentation: str = "runner", tools: tuple[ToolDecl, ...] = ()) -> Entrypoint:
    return Entrypoint(name=name, version="test/1", agent_id="runner_test_agent", agent_version="test-1",
                      display_name="runner test agent", source="agenttrace-runner-test", run_name=name, tools=tools,
                      instrumentation=instrumentation, fn=fn, scorer=_score)  # type: ignore[arg-type]


ENTRYPOINTS = {e.name: e for e in [
    _ep("ok", _ok), _ep("sleep", _sleep), _ep("ignore_term", _ignore_term),
    _ep("spawn_and_sleep", _spawn_and_sleep), _ep("spawn_and_return", _spawn_and_return), _ep("crash", _crash),
    _ep("raise", _raise), _ep("huge", _huge), _ep("env", _env), _ep("egress", _egress),
    _ep("wrong_trace", _wrong_trace, instrumentation="self"),
    _ep("write_tool", _write_tool, tools=(ToolDecl(name="write_thing", effect="write"),)),
    _ep("uncontrollable", _ok, tools=(ToolDecl(name="pay", effect="write", virtualization="none"),)),
    _ep("reject_event", _reject_event), _ep("phantom_record", _phantom_record),
]}
