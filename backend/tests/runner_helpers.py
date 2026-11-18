"""Shared helpers for the runner tests: request/settings builders. The real HTTP AgentTrace API fixture these tests
need (case processes are separate OS processes, so an in-process TestClient cannot serve them) is ``live_api`` in
``conftest.py``."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from agenttrace_runner.cli import default_python_path
from agenttrace_runner.contract import Case, RunConfig, RunRequest, config_hash
from agenttrace_runner.executor import ExecutorSettings
from agenttrace_runner.isolation import isolation_for

ROOT = Path(__file__).resolve().parents[2]
EXTRA_PATH = [str(ROOT / "examples"), str(ROOT / "sdk"), str(ROOT / "runner"), str(ROOT / "backend")]
TEST_REGISTRY = "tests.runner_test_entrypoints:ENTRYPOINTS"


def settings(live: tuple[str, httpx.Client], workdir: Path, *, registry: str = TEST_REGISTRY,
             parent_env: dict[str, str] | None = None, pass_env: tuple[str, ...] = (),
             declared: str | None = None) -> ExecutorSettings:
    url, http = live
    workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    kw: dict[str, Any] = {}
    if parent_env is not None:
        kw["parent_env"] = parent_env
    return ExecutorSettings(registry_spec=registry, endpoint=url, http=http, workdir=workdir,
                            isolation=isolation_for(declared), python_path=default_python_path(registry, EXTRA_PATH),
                            pass_env=pass_env, **kw)


def request(entrypoint: str, *, case_input: dict[str, Any] | None = None, tool_modes: dict[str, Any] | None = None,
            deadline_s: float = 30.0, grace_s: float = 1.0, settings_: dict[str, Any] | None = None,
            case_id: str = "c1") -> RunRequest:
    cfg = RunConfig(name="test", entrypoint=entrypoint, settings=settings_ or {})
    return RunRequest(run_id=uuid.uuid4().hex, evaluation_id="eval-test", entrypoint=entrypoint,
                      case=Case(id=case_id, input=case_input or {}, tool_modes=tool_modes or {}), config=cfg,
                      config_hash=config_hash(cfg), tool_modes=tool_modes or {}, trace_id=uuid.uuid4().hex,
                      deadline_s=deadline_s, grace_s=grace_s,
                      run_attributes={"agenttrace.runner.case_id": case_id, "agenttrace.runner.repeat": 0})


def pid_gone(pid: int, wait_s: float = 3.0) -> bool:
    """True once ``pid`` no longer exists (reaped). Zombies of re-parented processes are reaped by init."""
    import os

    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.05)
    return False
