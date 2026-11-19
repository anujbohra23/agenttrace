"""agenttrace-runner process isolation: one subprocess per case, deadlines, cleanup, untrusted child output.

These tests start real case-worker subprocesses against a real HTTP AgentTrace API (test database).
"""

from __future__ import annotations

import time

import pytest

from agenttrace_runner import executor as executor_mod
from agenttrace_runner.executor import execute
from agenttrace_runner.interface import load_registry
from tests.runner_helpers import TEST_REGISTRY, pid_gone, request, settings

pytestmark = pytest.mark.db
REGISTRY = load_registry(TEST_REGISTRY)


def trace(live, tid: str) -> dict:
    url, http = live
    r = http.get(f"{url}/api/traces/{tid}")
    r.raise_for_status()
    return r.json()


def test_completed_case_runs_in_its_own_process_group(live_api, tmp_path) -> None:
    import os

    req = request("ok", case_input={"x": 1})
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "completed" and res.passed is True and res.exit_code == 0 and res.signal is None
    assert res.output["echo"] == {"x": 1}
    assert res.output["pid"] == res.pid and res.output["pgid"] == res.pid != os.getpgid(0)  # its own group
    assert pid_gone(res.pid)
    t = trace(live_api, req.trace_id)
    assert res.trace_id == req.trace_id and t["trace"]["status"] == "COMPLETED"  # pre-allocated id was used
    assert t["trace"]["telemetry_status"] == "complete"  # a normal run is not classified incomplete (AD-16)
    assert res.terminal_event_sent_by_runner is False
    root = next(s for s in t["spans"] if s["kind"] == "agent")
    assert root["attributes"]["agenttrace.runner.case_id"] == "c1"  # provenance on the root span
    assert res.isolation.level == "dev_guard" and res.isolation.verified is False
    assert res.runner_version.startswith("agenttrace-runner/") and res.sdk_version == "0.4.0"


def test_sleeping_child_is_killed_at_the_deadline_and_trace_closed(live_api, tmp_path) -> None:
    req = request("sleep", deadline_s=3, grace_s=1)
    t0 = time.monotonic()
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert time.monotonic() - t0 < 3 + 1 + 4  # deadline + grace + generous margin for readback
    assert res.status == "timeout" and res.passed is None and res.outcome == "timeout"
    assert res.signal == "SIGTERM" and res.error.category == "timeout"
    assert pid_gone(res.pid)
    assert res.terminal_event_sent_by_runner is True  # the child never closed its trace
    t = trace(live_api, req.trace_id)["trace"]
    assert t["status"] == "TIMED_OUT"  # AD-16: a deadline is recorded as such, not as a generic failure
    assert t["telemetry_status"] == "incomplete" and {"kind": "closed_by_runner", "status": "timed_out"} in t["telemetry_issues"]


def test_child_ignoring_sigterm_is_sigkilled(live_api, tmp_path) -> None:
    req = request("ignore_term", deadline_s=3, grace_s=1)
    t0 = time.monotonic()
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert time.monotonic() - t0 < 3 + 1 + 4
    assert res.status == "timeout" and res.signal == "SIGKILL" and pid_gone(res.pid) and res.passed is None


def test_grandchild_is_killed_with_the_group_on_timeout(live_api, tmp_path) -> None:
    pid_file = tmp_path / "gc.pid"
    res = execute(request("spawn_and_sleep", case_input={"pid_file": str(pid_file)}, deadline_s=4, grace_s=1),
                  settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "timeout"
    assert pid_gone(int(pid_file.read_text())) and pid_gone(res.pid)


def test_grandchild_left_behind_after_normal_exit_is_cleaned_up(live_api, tmp_path) -> None:
    pid_file = tmp_path / "gc.pid"
    res = execute(request("spawn_and_return", case_input={"pid_file": str(pid_file)}),
                  settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "completed"
    assert pid_gone(int(pid_file.read_text()))  # the runner killed what the agent left in its process group


def test_crash_is_failed_with_redacted_stderr_and_closed_trace(live_api, tmp_path) -> None:
    req = request("crash")
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "failed" and res.passed is None and res.outcome == "run_failed" and res.exit_code == 7
    assert "fatal error" in res.stderr_tail
    assert "supersecretvalue123" not in res.stderr_tail and "sk-ABCDEFGHIJKLMNOPQRSTUV" not in res.stderr_tail
    assert res.terminal_event_sent_by_runner is True
    assert trace(live_api, req.trace_id)["trace"]["status"] == "FAILED"


def test_agent_exception_is_failed_never_scored(live_api, tmp_path) -> None:
    req = request("raise")
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "failed" and res.passed is None and res.error.category == "RuntimeError"
    assert res.terminal_event_sent_by_runner is False  # the child closed its own trace as failed
    assert trace(live_api, req.trace_id)["trace"]["status"] == "FAILED"


def test_oversized_child_result_is_rejected(live_api, tmp_path) -> None:
    res = execute(request("huge"), settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "failed" and res.error.category == "invalid_result" and res.passed is None


def test_child_that_ignores_the_preallocated_trace_id_fails(live_api, tmp_path) -> None:
    req = request("wrong_trace")
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "failed" and res.error.category == "trace_id_mismatch" and res.passed is None
    assert res.terminal_event_sent_by_runner is True
    assert trace(live_api, req.trace_id)["trace"]["status"] == "FAILED"


def test_child_environment_is_allow_listed(live_api, tmp_path) -> None:
    import os

    parent = {**os.environ, "AGENTTRACE_RUNNER_TOKEN": "runner-secret", "CUSTOMER_SECRET": "x", "OPENAI_API_KEY": "y"}
    res = execute(request("env"), settings(live_api, tmp_path / "w1", parent_env=parent), REGISTRY)
    names = set(res.output["names"])
    assert "AGENTTRACE_ENDPOINT" in names and "PATH" in names
    assert not names & {"AGENTTRACE_RUNNER_TOKEN", "CUSTOMER_SECRET", "OPENAI_API_KEY"}
    res = execute(request("env"), settings(live_api, tmp_path / "w2", parent_env=parent, pass_env=("CUSTOMER_SECRET",)),
                  REGISTRY)
    assert "CUSTOMER_SECRET" in res.output["names"] and "AGENTTRACE_RUNNER_TOKEN" not in res.output["names"]
    with pytest.raises(ValueError, match="runner credentials"):
        execute(request("env"), settings(live_api, tmp_path / "w3", parent_env=parent,
                                         pass_env=("AGENTTRACE_RUNNER_TOKEN",)), REGISTRY)


def test_egress_guard_is_active_in_the_child(live_api, tmp_path) -> None:
    res = execute(request("egress"), settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "completed" and res.output == {"blocked": True}


def test_unsafe_requests_are_refused_before_any_process_starts(live_api, tmp_path, monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("a process was started for a refused request")

    monkeypatch.setattr(executor_mod, "run_case_process", boom)
    s = settings(live_api, tmp_path / "w")
    for req in (request("write_tool", tool_modes={"write_thing": "live"}),  # live mode
                request("write_tool"),  # write tool without a declared mode (default deny)
                request("uncontrollable"),  # a tool the runner cannot virtualize
                request("no_such_entrypoint")):
        res = execute(req, s, REGISTRY)
        assert res.status == "refused" and res.passed is None and res.trace_id is None and res.refusal_reasons


def test_rejected_telemetry_is_never_scored(live_api, tmp_path) -> None:
    req = request("reject_event")
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "completed" and res.passed is None and res.outcome == "evidence_incomplete"
    assert any(m.name == "delivery_failed" and m.value is True for m in res.metrics)
    t = trace(live_api, req.trace_id)["trace"]  # the server also knows the evidence is partial (AD-16)
    assert t["telemetry_status"] == "incomplete"


def test_lost_tool_telemetry_is_never_scored(live_api, tmp_path) -> None:
    req = request("phantom_record")
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "completed" and res.passed is None and res.outcome == "evidence_incomplete"
    assert any(m.name == "telemetry_gap_reported" and m.value is True for m in res.metrics)
    t = trace(live_api, req.trace_id)["trace"]  # the runner told the server; it marked the trace incomplete
    assert t["telemetry_status"] == "incomplete" and any(i["kind"] == "reported_gap" for i in t["telemetry_issues"])
    m = next(m for m in res.metrics if m.name == "evidence_mismatch")
    assert m.value is True and m.evidence["missing_persisted_tool_calls"] == ["lookup#1:ok"]


def test_denied_write_reaches_the_agent_as_an_error(live_api, tmp_path) -> None:
    req = request("write_tool", tool_modes={"write_thing": "deny"})
    res = execute(req, settings(live_api, tmp_path / "w"), REGISTRY)
    assert res.status == "failed" and res.error.category == "ToolDenied" and res.passed is None
    call = next(t for t in res.tool_calls if t.tool == "write_thing")
    assert call.status == "blocked" and call.applied_effect is False and call.simulated is True
