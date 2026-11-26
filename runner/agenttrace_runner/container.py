"""E6: run one case's agent code in a locked-down container (``--isolation container``).

The supervisor (this package, on the host) keeps the runner's AgentTrace key and the telemetry relay. The container
gets only: the trusted runner and SDK code and the agent's code (read-only), its own case directory (read-write), a
small ``/tmp`` tmpfs, the relay's Unix socket, and an environment file with the per-case relay token. It has no
network (``--network none``), runs as ``nobody`` without capabilities or privilege escalation, on a read-only root
filesystem, with memory, CPU, process and time limits. Containers are named per case and always force-removed.

This is a container boundary, not a VM: container escapes and kernel exploits are out of scope. AgentTrace does not
verify the boundary: the isolation label stays ``verified: false`` and records the flags that were applied.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agenttrace_runner.interface import Entrypoint

CASE_DIR, CODE_DIR, SOCKET = "/case", "/code", "/run/agenttrace/relay.sock"
NOBODY = "65534:65534"
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,254}$")
_MEMORY = re.compile(r"^[1-9][0-9]{0,5}[mg]$")
_CPUS = re.compile(r"^(0\.[1-9]|[1-9](\.[0-9])?|1[0-6])$")


class ContainerError(Exception):
    pass


@dataclass(frozen=True)
class ContainerSpec:
    image: str
    memory: str = "512m"
    cpus: str = "1"
    pids: int = 128
    tmpfs_mb: int = 64

    def __post_init__(self) -> None:
        if not _IMAGE.match(self.image):
            raise ContainerError("container image: lowercase name[:tag][@sha256:digest]")
        if not _MEMORY.match(self.memory):
            raise ContainerError("container memory: e.g. 512m or 2g")
        if not _CPUS.match(self.cpus):
            raise ContainerError("container cpus: 0.1 to 16")
        if not 16 <= self.pids <= 4096:
            raise ContainerError("container pids limit: 16 to 4096")
        if not 8 <= self.tmpfs_mb <= 1024:
            raise ContainerError("container tmpfs: 8 to 1024 MB")

    def mechanisms(self) -> list[str]:
        return [f"container:{self.image}", "network:none", f"user:non-root({container_user()})", "cap_drop:ALL", "no_new_privileges",
                "read_only_rootfs", f"tmpfs:/tmp:{self.tmpfs_mb}m:noexec,nosuid", f"memory:{self.memory}",
                f"cpus:{self.cpus}", f"pids:{self.pids}", "code:read_only", "relay:unix_socket_only",
                "deadline", "force_removed"]


def isolation(spec: ContainerSpec) -> Any:
    from agenttrace_runner.contract import Isolation

    return Isolation(level="container", verified=False, mechanisms=spec.mechanisms(),
                     notes="Each case ran in a container started by the runner (no network, non-root, no capabilities, "
                           "no privilege escalation, read-only root, resource and time limits). The runner applied "
                           "these flags; AgentTrace does not verify the container boundary. Not a VM.")


def docker() -> str:
    path = shutil.which("docker")
    if path is None:
        raise ContainerError("--isolation container needs the docker CLI on PATH")
    return path


def supported() -> str | None:
    """Why container isolation cannot run here, or None. Linux only: the relay's Unix socket must be bind-mounted into
    the container, which Docker Desktop on macOS and Windows does not support reliably."""
    if not sys.platform.startswith("linux"):
        return f"container isolation needs a Linux host (this is {sys.platform}); Docker Desktop cannot share the relay's socket"
    return None


def available() -> bool:
    if supported() is not None:
        return False
    try:
        return subprocess.run([docker(), "info", "--format", "{{.ServerVersion}}"], capture_output=True,
                              timeout=20).returncode == 0
    except (ContainerError, OSError, subprocess.TimeoutExpired):
        return False


def container_name(run_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ContainerError("run ids are 32 hex characters")
    return f"at-case-{run_id}"


def write_env_file(path: Path, env: Mapping[str, str]) -> None:
    """``--env-file`` (outside the mounted case directory, 0600): values never appear on a command line."""
    lines = []
    for k, v in env.items():
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,127}", k) or "\n" in v or "\r" in v or "\0" in v:
            raise ContainerError(f"environment variable {k!r} cannot be passed to the container")
        lines.append(f"{k}={v}")
    path.touch(mode=0o600, exist_ok=False)
    path.write_text("\n".join(lines) + "\n")


def _safe(p: Path) -> str:
    s = str(p)
    if any(c in s for c in ":,\n"):
        raise ContainerError(f"path not usable as a container mount: {s!r}")
    return s


def container_user() -> str:
    """The host runner's own non-root uid:gid (so the runner can always clean up what the agent wrote in its case
    directory); never root: a runner started as root runs agents as nobody."""
    uid, gid = os.getuid(), os.getgid()
    return NOBODY if uid == 0 else f"{uid}:{gid}"


def argv(spec: ContainerSpec, *, name: str, case_dir: Path | None, relay_socket: Path | None,
         code_paths: Sequence[str], env_file: Path, registry: str,
         module: str = "agenttrace_runner.case_worker") -> tuple[list[str], str]:
    """(the ``docker run`` argv, the code path inside the container). Nothing here goes through a shell."""
    mounts: list[str] = []
    inner: list[str] = []
    for i, p in enumerate(code_paths):
        host = Path(p).resolve()
        if not host.is_dir():
            continue
        mounts += ["--mount", f"type=bind,source={_safe(host)},target={CODE_DIR}/{i},readonly"]
        inner.append(f"{CODE_DIR}/{i}")
    cmd = [docker(), "run", "--rm", "--name", name, "--init",
           "--network", "none", "--user", container_user(), "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "--read-only", "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={spec.tmpfs_mb}m",
           "--memory", spec.memory, "--memory-swap", spec.memory, "--cpus", spec.cpus,
           "--pids-limit", str(spec.pids), "--ulimit", "nofile=1024:1024", "--stop-timeout", "2",
           "--workdir", CASE_DIR if case_dir is not None else "/tmp", "--env-file", str(env_file)]
    if case_dir is not None:
        cmd += ["--mount", f"type=bind,source={_safe(case_dir.resolve())},target={CASE_DIR}"]
    if relay_socket is not None:
        # sockets need -v (a single-socket bind); the runner made this path
        cmd += ["-v", f"{_safe(relay_socket.resolve())}:{SOCKET}"]
    cmd += mounts
    # `python -I`: no PYTHON* variables, no user site, no current directory on sys.path; the bootstrap puts only the
    # read-only mounted code on sys.path (AGENTTRACE_CODE_PATH) and runs the module.
    args = ["--registry", registry]
    if module == "agenttrace_runner.case_worker":
        args += ["--request", f"{CASE_DIR}/request.json", "--result", f"{CASE_DIR}/result.json"]
    cmd += [spec.image, "python", "-I", "-c", _bootstrap(module), *args]
    return cmd, ":".join(inner)


def _bootstrap(module: str) -> str:
    if module not in ("agenttrace_runner.case_worker", "agenttrace_runner.describe"):
        raise ContainerError(f"unexpected module {module!r}")
    return ("import os,runpy,sys;sys.path[:0]=[p for p in os.environ.get('AGENTTRACE_CODE_PATH','').split(':') if p];"
            f"sys.argv=[{module!r},*sys.argv[1:]];runpy.run_module({module!r},run_name='__main__',alter_sys=True)")


def describe_registry(spec: ContainerSpec, *, registry: str, code_paths: Sequence[str], workdir: Path,
                      timeout_s: float = 120) -> dict[str, Entrypoint]:
    """The registry's entrypoints as inert stubs, read inside a locked-down container (no network, no relay): the
    supervisor never imports agent code. The JSON is agent-declared, so it is validated strictly."""
    from pydantic import BaseModel, ConfigDict, Field, ValidationError

    from agenttrace_runner.contract import ToolDecl

    class Desc(BaseModel):
        model_config = ConfigDict(extra="forbid")
        name: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")
        version: str = Field(max_length=64)
        agent_id: str = Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
        agent_version: str = Field(max_length=64)
        display_name: str = Field(max_length=200)
        source: str = Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
        run_name: str = Field(max_length=120)
        tools: list[ToolDecl] = Field(max_length=100)
        instrumentation: str = Field(pattern=r"^(runner|self)$")
        has_prepare: bool
        has_make_client: bool
        external: bool

    name = f"at-describe-{os.urandom(8).hex()}"
    env_file = workdir / f"{name}.env"
    cmd, code_path = argv(spec, name=name, case_dir=None, relay_socket=None, code_paths=code_paths,
                          env_file=env_file, registry=registry, module="agenttrace_runner.describe")
    write_env_file(env_file, {"AGENTTRACE_CODE_PATH": code_path, "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        raise ContainerError("describing the registry timed out") from exc
    finally:
        remove(name)
        env_file.unlink(missing_ok=True)
    line = next((ln for ln in reversed(r.stdout.splitlines()) if ln.startswith("AGENTTRACE-REGISTRY ")), None)
    if r.returncode != 0 or line is None or len(line) > 1_000_000:
        raise ContainerError(f"could not describe the registry in the container (exit {r.returncode}): "
                             f"{r.stderr.strip()[-400:]}")
    try:
        descs = [Desc.model_validate(d) for d in json.loads(line.removeprefix("AGENTTRACE-REGISTRY "))]
    except (ValueError, ValidationError) as exc:
        raise ContainerError(f"the registry description is invalid: {str(exc)[:300]}") from exc

    def never(*_: Any) -> Any:
        raise RuntimeError("container mode: agent code never runs in the supervisor")

    def not_scored(case: Any, result: Any) -> tuple[None, str, list[Any]]:
        return None, "scored by AgentTrace (container mode: no agent scorer runs in the supervisor)", []
    from agenttrace_runner.interface import Entrypoint

    return {d.name: Entrypoint(name=d.name, version=d.version, agent_id=d.agent_id, agent_version=d.agent_version,
                               display_name=d.display_name, source=d.source, run_name=d.run_name, tools=tuple(d.tools),
                               instrumentation=d.instrumentation, fn=never, scorer=not_scored,  # type: ignore[arg-type]
                               prepare=never if d.has_prepare else None, external=d.external)
            for d in descs}


def remove(name: str) -> None:
    """Force-remove the case's container (whatever state it is in). Never raises."""
    try:
        subprocess.run([docker(), "rm", "-f", name], capture_output=True, timeout=30)
    except (ContainerError, OSError, subprocess.TimeoutExpired):
        pass


def exists(name: str) -> bool:
    try:
        r = subprocess.run([docker(), "ps", "-aq", "--filter", f"name=^{name}$"], capture_output=True, text=True,
                           timeout=20)
        return bool(r.stdout.strip())
    except (ContainerError, OSError, subprocess.TimeoutExpired):
        return False
