"""E6 container isolation (`--isolation container`): what agent code can see and do inside the runner's per-case
container, under the tested boundary, against a real token-mode API with a runner key. Skipped without Docker."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from agenttrace_runner import container as ctr
from agenttrace_runner.cli import default_python_path, run_evaluation
from agenttrace_runner.contract import Case, RunConfig
from agenttrace_runner.interface import load_registry
from tests import test_runner_e1 as e1
from tests.runner_helpers import EXTRA_PATH, ROOT
from tests.test_runner_e1 import cli, config, key_file, runner_key

pytestmark = [pytest.mark.db, pytest.mark.skipif(not ctr.available(), reason=ctr.supported() or "needs a Docker daemon")]
api = e1.api
E6 = "tests.runner_e6_entrypoints:ENTRYPOINTS"
IMAGE = "agenttrace-agent:test"


@pytest.fixture(scope="module")
def image() -> str:
    r = subprocess.run(["docker", "build", "-q", "-t", IMAGE, str(ROOT / "runner" / "container")], capture_output=True,
                       text=True, timeout=900)
    assert r.returncode == 0, r.stderr[-2000:]
    return IMAGE


def evaluate(api: dict[str, Any], tmp: Path, secret: str, entrypoint: str, inputs: dict[str, Any], image: str, *,
             deadline_s: float = 60, spec: ctr.ContainerSpec | None = None, keep: bool = False) -> dict[str, Any]:
    with httpx.Client(headers={"Authorization": f"Bearer {secret}"}, timeout=30) as http:
        sp = spec or ctr.ContainerSpec(image=image)
        return run_evaluation(
            registry_spec=E6, registry=load_registry(E6), cases=[Case(id="c1", input=inputs)],
            configs=[RunConfig(name="cfg", entrypoint=entrypoint)], repeats=1, deadline_s=deadline_s, grace_s=2,
            endpoint=api["http"], http=http, out=tmp / "out", isolation=ctr.isolation(sp),
            python_path=default_python_path(E6, EXTRA_PATH), log=lambda *_: None, secrets=[secret], container=sp,
            keep_workdir=keep)


def only(res: dict[str, Any]) -> Any:
    return res["results"]["cfg"][0]


def test_a_contained_run_delivers_complete_telemetry_through_the_socket(api, factory, tmp_path, image) -> None:
    secret, kid = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, "ok", {"q": "hi"}, image))
    assert r.status == "completed" and r.output == {"ok": True, "answer": "hi"}, (r.error, r.stderr_tail, r.relay_stats, r.output, r.metrics)
    assert r.telemetry_path == "relay" and r.relay_stats["events_accepted"] >= 2 and r.relay_stats["batches_failed"] == 0
    assert r.isolation.level == "container" and r.isolation.verified is False
    assert "network:none" in r.isolation.mechanisms and "cap_drop:ALL" in r.isolation.mechanisms
    from app.db.models import Trace
    from app.db.session import session_scope

    with session_scope(factory) as s:
        tr = s.get(Trace, r.trace_id)
        assert tr is not None and tr.owner_key_id == kid and tr.telemetry_status == "complete"


def test_the_agent_cannot_reach_credentials_secrets_network_or_privileges(api, factory, tmp_path, image) -> None:
    secret, _ = runner_key(factory)
    kf = key_file(tmp_path, secret)  # the runner key on the host
    host, port = api["http"].removeprefix("http://").split(":")
    r = only(evaluate(api, tmp_path, secret, "probe", {
        "secret_paths": [str(kf), str(Path.home() / ".ssh" / "id_rsa"), "/var/run/docker.sock", "/etc/shadow"],
        "connect": [[host, int(port)], ["127.0.0.1", int(port)], ["1.1.1.1", 443], ["169.254.169.254", 80]]}, image))
    assert r.status == "completed", (r.error, r.stderr_tail)
    o = r.output
    assert secret not in json.dumps(o)                               # the runner key: nowhere the agent can look
    assert all(not str(v).startswith("atk_") and secret not in str(v) for v in o["secrets_seen"].values())
    assert {k for k in o["env"]} <= {"AGENTTRACE_ENDPOINT", "AGENTTRACE_INGEST_KEY", "AGENTTRACE_RELAY_SOCKET",
                                     "AGENTTRACE_CODE_PATH", "HOME", "TMPDIR", "PYTHONDONTWRITEBYTECODE",
                                     "PYTHONUNBUFFERED", "PATH", "HOSTNAME", "LANG", "GPG_KEY", "PYTHON_VERSION",
                                     "PYTHON_SHA256"}, o["env"]
    assert o["env"]["AGENTTRACE_INGEST_KEY"] != secret               # a per-case relay token, not the key
    assert o["uid"] != 0 and o["cap_eff"] == "0000000000000000" and o["cap_prm"] == "0000000000000000"
    assert o["no_new_privs"] == "1" and o["docker_socket"] is False
    assert o["writable"] == {"/": False, "/code/0": False, "/etc": False, "/case": True, "/tmp": True, "/home": False}
    assert set(o["network"].values()) <= {"OSError", "ConnectionRefusedError", "TimeoutError", "gaierror",
                                          "EgressBlocked"} and "connected" not in o["network"].values()
    assert o["ipv4_routes"] == 0 and o["ipv6_addresses"] in ([], ["lo"])  # --network none: no route, loopback only
    assert "lo" in o["interfaces"]
    assert o["memory_max"].strip() == str(512 * 1024 * 1024) and o["pids_max"].strip() == "128"
    assert o["cpu_max"].split()[0] == "100000"                         # 1 CPU
    assert sorted(o["files_here"]) == ["request.json"]                # its own case directory only


def test_timeouts_kill_and_remove_the_container(api, factory, tmp_path, image) -> None:
    secret, _ = runner_key(factory)
    t0 = time.monotonic()
    r = only(evaluate(api, tmp_path, secret, "sleep", {"sleep_s": 600}, image, deadline_s=5))
    assert r.status == "timeout" and time.monotonic() - t0 < 60
    assert not ctr.exists(ctr.container_name(r.run_id))


def test_the_process_limit_holds(api, factory, tmp_path, image) -> None:
    secret, _ = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, "forks", {"n": 1000}, image, deadline_s=60,
                      spec=ctr.ContainerSpec(image=image, pids=32)))
    assert r.status == "completed", (r.error, r.stderr_tail)
    assert r.output["started"] < 32 and r.output["error"] in ("BlockingIOError", "OSError")


def test_cancellation_removes_the_container_and_closes_the_trace(api, factory, tmp_path, image) -> None:
    import signal

    secret, _ = runner_key(factory)
    reg = tmp_path / "c.jsonl"
    reg.write_text(json.dumps({"id": "c1", "input": {"sleep_s": 600}}) + "\n")
    def listed() -> set[str]:
        return set(subprocess.run(["docker", "ps", "-a", "--filter", "name=^at-case-", "--format", "{{.Names}}"],
                                  capture_output=True, text=True).stdout.split())
    before = listed()  # only a container this run starts counts
    proc = cli(["--registry", E6, "--cases", str(reg), "--config", str(config(tmp_path / "cfg.json", "sleep")),
                "--endpoint", api["http"], "--api-key-file", str(key_file(tmp_path, secret)), "--out",
                str(tmp_path / "out"), "--isolation", "container", "--container-image", image], tmp=tmp_path,
               popen=True, env_extra={k: v for k, v in os.environ.items() if k in ("DOCKER_HOST", "AGENTTRACE_RUNNER_SOCKET_DIR")})
    names: list[str] = []
    end = time.monotonic() + 90
    while time.monotonic() < end and not names:
        names = sorted(listed() - before)
        time.sleep(0.5)
    if not names:
        proc.kill()
        out, err = proc.communicate(timeout=30)
        raise AssertionError(f"the case container never started: {out[-1500:]} {err[-1500:]}")
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=60) == 130, proc.stderr.read()[-2000:]
    assert all(not ctr.exists(n) for n in names)
    from app.db.models import Trace
    from app.db.session import session_scope

    with session_scope(factory) as s:
        ts = s.query(Trace).filter(Trace.source == "agenttrace-runner-e1").all()
        assert ts and all(t.status != "RUNNING" for t in ts)


def test_a_missing_image_fails_the_run_and_leaves_nothing_behind(api, factory, tmp_path, image) -> None:
    secret, _ = runner_key(factory)
    r = only(evaluate(api, tmp_path, secret, "ok", {}, image,
                      spec=ctr.ContainerSpec(image="agenttrace-agent:does-not-exist")))
    assert r.status == "failed" and r.passed is None
    assert not ctr.exists(ctr.container_name(r.run_id))


@pytest.mark.parametrize("bad", ["Image With Spaces", "img;rm -rf /", "img$(id)", "-v/:/host", "a" * 300])
def test_container_settings_are_validated(bad) -> None:
    with pytest.raises(ctr.ContainerError):
        ctr.ContainerSpec(image=bad)
    with pytest.raises(ctr.ContainerError):
        ctr.ContainerSpec(image="ok:1", memory="1t")
    with pytest.raises(ctr.ContainerError):
        ctr.ContainerSpec(image="ok:1", cpus="99")
    with pytest.raises(ctr.ContainerError):
        ctr.write_env_file(Path("/nonexistent/env"), {"X": "a\nB=b"})


def test_the_container_requirements_match_the_constraints() -> None:
    pins = {ln.split("==")[0].lower().replace("_", "-"): ln.split("==")[1].strip()
            for ln in (ROOT / "backend" / "constraints.txt").read_text().splitlines() if "==" in ln}
    for line in (ROOT / "runner" / "container" / "requirements.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            name, ver = line.split("==")
            assert pins[name.lower().replace("_", "-")] == ver.strip(), line
    assert "@sha256:" in (ROOT / "runner" / "container" / "Dockerfile").read_text()  # the base image is pinned


def test_concurrent_cases_get_separate_containers_and_tokens(api, factory, tmp_path, image) -> None:
    secret, _ = runner_key(factory)
    outs: list[Any] = []

    def go(i: int) -> None:
        outs.append(only(evaluate(api, tmp_path / f"r{i}", secret, "probe", {}, image)))
    ts = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    tokens = {o.output["env"]["AGENTTRACE_INGEST_KEY"] for o in outs}
    assert len(tokens) == 2 and all(o.status == "completed" for o in outs)


def test_the_supervisor_never_imports_agent_code_in_container_mode(api, factory, tmp_path, image) -> None:
    """The registry's import side effect would create the marker on the host if the supervisor imported it."""
    secret, _ = runner_key(factory)
    marker = tmp_path / "imported.txt"
    cases = tmp_path / "c.jsonl"
    cases.write_text(json.dumps({"id": "c1", "input": {}}) + "\n")
    env = {"AGENTTRACE_E6_MARKER": str(marker), **{k: v for k, v in os.environ.items() if k in ("DOCKER_HOST", "AGENTTRACE_RUNNER_SOCKET_DIR")}}
    p = cli(["--registry", "tests.runner_e6_hostile:ENTRYPOINTS", "--cases", str(cases),
             "--config", str(config(tmp_path / "cfg.json", "ok")), "--endpoint", api["http"],
             "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(tmp_path / "out"),
             "--isolation", "container", "--container-image", image, "--pass-env", "AGENTTRACE_E6_MARKER"],
            tmp=tmp_path, env_extra=env)
    assert p.returncode == 0, p.stderr[-2000:]
    r = json.loads((tmp_path / "out" / "base" / "c1" / "r0.json").read_text())
    assert r["status"] == "completed" and r["isolation"]["level"] == "container", (r["error"], r["stderr_tail"])
    assert r["passed"] is None and "scored by AgentTrace" in r["outcome"]  # no agent scorer ran in the supervisor
    assert not marker.exists(), "the supervisor imported agent code"
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert manifest["isolation"]["level"] == "container"


def test_prepare_hooks_are_refused_in_container_mode(api, factory, tmp_path, image) -> None:
    secret, _ = runner_key(factory)
    cases = tmp_path / "c.jsonl"
    cases.write_text(json.dumps({"id": "c1", "input": {}}) + "\n")
    p = cli(["--registry", "tests.runner_e6_hostile:WITH_PREPARE", "--cases", str(cases),
             "--config", str(config(tmp_path / "cfg.json", "ok")), "--endpoint", api["http"],
             "--api-key-file", str(key_file(tmp_path, secret)), "--out", str(tmp_path / "out"),
             "--isolation", "container", "--container-image", image], tmp=tmp_path,
            env_extra={k: v for k, v in os.environ.items() if k in ("DOCKER_HOST", "AGENTTRACE_RUNNER_SOCKET_DIR")})
    assert p.returncode == 2 and "prepare hook" in p.stderr
