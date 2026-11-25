"""E1: the runner supervisor's identity: its API key, the AgentTrace endpoint, and a preflight identity check.

* The key comes from ``--api-key-file`` (a regular file you own, mode 0600 or stricter) or from
  ``AGENTTRACE_RUNNER_API_KEY``. The variable is removed from this process's environment as soon as it is read, and
  there is deliberately no command-line flag (argv is visible to every local user).
* ``https://`` is required; ``http://`` only for a loopback host (development). TLS is always verified (public CAs plus
  an optional ``--ca-file``); proxies and certificate settings from the environment are ignored (``trust_env=False``).
* ``preflight`` asks the server who this key is (``GET /api/v3/runner/identity``) before anything runs.
"""

from __future__ import annotations

import ipaddress
import os
import re
import ssl
import stat
import sys
from collections.abc import Iterable, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

ENV_KEY = "AGENTTRACE_RUNNER_API_KEY"
_KEY_SHAPE = re.compile(r"^[\x21-\x7e]{32,512}$")  # printable, no whitespace
REQUIRED_SCOPES = frozenset({"ingest", "read_own", "evaluate"})


class CredentialError(Exception):
    """The runner's credential, endpoint or identity is unusable. Nothing has been executed."""


class RunnerCredential:
    """Holds the secret; never prints it (repr/str are redacted)."""

    __slots__ = ("_secret",)

    def __init__(self, secret: str) -> None:
        if not _KEY_SHAPE.match(secret):
            raise CredentialError("the runner API key is empty or malformed")
        self._secret = secret

    def reveal(self) -> str:
        return self._secret

    def __repr__(self) -> str:
        return "RunnerCredential(<redacted>)"

    __str__ = __repr__


def load_credential(path: Path | None, environ: MutableMapping[str, str] | None = None) -> RunnerCredential | None:
    env = os.environ if environ is None else environ
    from_env = env.pop(ENV_KEY, None)  # removed whatever happens next: it must not reach any child process
    if path is not None and from_env is not None:
        raise CredentialError(f"give the runner key either with --api-key-file or {ENV_KEY}, not both")
    if path is None:
        return RunnerCredential(from_env.strip()) if from_env is not None else None
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise CredentialError(f"cannot read the runner key file: {exc.strerror}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise CredentialError("the runner key file must be a regular file (not a link, directory or device)")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise CredentialError("the runner key file must be owned by the user running the runner")
    if st.st_mode & 0o077:
        raise CredentialError("the runner key file must not be accessible to group or others (chmod 600)")
    return RunnerCredential(path.read_text().strip())


def read_credential_fd(fd: int) -> RunnerCredential:
    """The key handed over through an anonymous pipe by ``reexec_without_credential`` (read once, then closed)."""
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise CredentialError("--api-key-fd must be the runner's own credential pipe")
        chunks = []
        while chunk := os.read(fd, 4096):
            chunks.append(chunk)
    except OSError as exc:
        raise CredentialError(f"cannot read the runner credential pipe: {exc.strerror}") from exc
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    return RunnerCredential(b"".join(chunks).decode().strip())


def strip_credential_args(argv: list[str]) -> list[str]:
    """argv without anything that names or carries the credential (the key file path, a credential fd)."""
    rest, skip = [], False
    for i, arg in enumerate(argv):
        if skip:
            skip = False
            continue
        if arg in ("--api-key-file", "--api-key-fd"):
            skip = i + 1 < len(argv)
            continue
        if arg.startswith(("--api-key-file=", "--api-key-fd=")) or arg == "--delete-api-key-file":
            continue
        rest.append(arg)
    return rest


def reexec_without_credential(credential: RunnerCredential, argv: list[str]) -> None:
    """Replace this process with a copy whose argv and environment hold neither the key nor its file path.

    A process's *initial* environment and argv stay readable by other processes of the same user (Linux
    ``/proc/<pid>/environ`` and ``/proc/<pid>/cmdline``, macOS ``ps -E``) even after ``os.environ`` is changed, and
    agent processes are children of this one. After ``execve`` the original blocks are gone; the key travels only
    through an anonymous pipe, read once by the new image. Never returns."""
    rest = strip_credential_args(argv)
    r, w = os.pipe()
    os.write(w, credential.reveal().encode())
    os.close(w)
    os.set_inheritable(r, True)
    env = {k: v for k, v in os.environ.items() if k != ENV_KEY}
    # keep the interpreter's own flags (-I, -X …) from the original command line; never anything after them
    orig = list(getattr(sys, "orig_argv", []))
    flags = []
    for arg in orig[1:]:
        if arg in ("-m", "-c") or not arg.startswith("-"):
            break
        flags.append(arg)
    try:
        os.execve(sys.executable, [sys.executable, *flags, "-m", "agenttrace_runner", *rest, "--api-key-fd", str(r)],
                  env)
    except OSError as exc:  # nothing has run yet: fail closed, never continue with the key in the environment
        os.close(r)
        raise CredentialError(f"could not restart the runner without its credential: {exc.strerror}") from exc


def harden_process() -> bool:
    """Linux: make this process non-dumpable, so other processes of the same user (agents included) can no longer
    read its /proc/<pid>/environ, /proc/<pid>/mem or attach a debugger to it. Returns True if applied."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        return int(libc.prctl(4, 0, 0, 0, 0)) == 0  # PR_SET_DUMPABLE = 4
    except (OSError, AttributeError):
        return False


def _loopback(host: str | None) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def validate_endpoint(url: str) -> str:
    """The normalized endpoint base URL, or CredentialError. https anywhere; http only on loopback."""
    p = urlparse(url.strip())
    if p.scheme not in ("https", "http") or not p.hostname:
        raise CredentialError(f"the AgentTrace endpoint must be an https:// URL: {url!r}")
    if p.username or p.password or p.query or p.fragment or p.path not in ("", "/"):
        raise CredentialError("the AgentTrace endpoint must be a bare origin (no credentials, path, query or fragment)")
    if p.scheme == "http" and not _loopback(p.hostname):
        raise CredentialError("plaintext http is only allowed for a loopback endpoint (development); use https://")
    if p.scheme == "http" and p.hostname == "localhost" and not _resolves_to_loopback_only(p.hostname, p.port or 80):
        # a hosts file or DNS search domain could point "localhost" elsewhere: never send a key in plaintext there
        raise CredentialError("'localhost' does not resolve to loopback addresses only; use 127.0.0.1 or https://")
    return f"{p.scheme}://{p.netloc}"


def _resolves_to_loopback_only(host: str, port: int) -> bool:
    import socket

    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(addrs) and all(_loopback(str(a).split("%")[0]) for a in addrs)


def tls_context(ca_file: Path | None) -> ssl.SSLContext:
    import certifi

    ctx = ssl.create_default_context(cafile=certifi.where())
    if ca_file is not None:
        ctx.load_verify_locations(cafile=str(ca_file))
    return ctx  # CERT_REQUIRED and hostname checking: never disabled


def supervisor_client(endpoint: str, credential: RunnerCredential | None, *, ca_file: Path | None = None,
                      timeout_s: float = 30.0) -> httpx.Client:
    headers = {"User-Agent": "agenttrace-runner"}
    if credential is not None:
        headers["Authorization"] = f"Bearer {credential.reveal()}"
    return httpx.Client(base_url=endpoint, headers=headers, timeout=timeout_s, verify=tls_context(ca_file),
                        trust_env=False, follow_redirects=False)


@dataclass(frozen=True)
class RunnerIdentity:
    key_id: str
    name: str
    prefix: str | None
    type: str
    scopes: tuple[str, ...]
    sources: tuple[str, ...]
    agents: tuple[str, ...] | None
    expires_at: str | None

    def public(self) -> dict[str, Any]:
        """For manifests and results: attributable, never secret."""
        return {"key_id": self.key_id, "name": self.name, "prefix": self.prefix, "type": self.type,
                "scopes": list(self.scopes), "sources": list(self.sources),
                "agents": list(self.agents) if self.agents is not None else None, "expires_at": self.expires_at}


def preflight(http: httpx.Client, *, sources: Iterable[str], agents: Iterable[str]) -> RunnerIdentity:
    """Confirm the key is an active runner key with the needed scopes and bindings. CredentialError otherwise."""
    try:
        r = http.get("/api/v3/runner/identity")
    except httpx.HTTPError as exc:
        raise CredentialError(f"AgentTrace is unreachable for the identity check: {type(exc).__name__}") from exc
    if r.status_code == 401:
        raise CredentialError("AgentTrace refused the runner key (invalid, revoked or expired)")
    if r.status_code == 403:
        raise CredentialError("the API key is not a runner key with the 'evaluate' scope; create a runner key "
                              "(python -m app.keys create --type runner --sources …)")
    if r.status_code != 200:
        raise CredentialError(f"identity check failed: HTTP {r.status_code}")
    d = r.json()
    ident = RunnerIdentity(key_id=d["key_id"], name=d["name"], prefix=d.get("prefix"), type=d.get("type") or "",
                           scopes=tuple(d.get("scopes") or ()), sources=tuple(d.get("sources") or ()),
                           agents=tuple(d["agents"]) if d.get("agents") is not None else None,
                           expires_at=d.get("expires_at"))
    if ident.type != "runner":
        raise CredentialError(f"the key is a {ident.type or 'legacy'} key; the runner needs a runner key")
    missing = REQUIRED_SCOPES - set(ident.scopes)
    if missing:
        raise CredentialError(f"the runner key lacks scope(s) {sorted(missing)}")
    unbound = sorted(set(sources) - set(ident.sources))
    if unbound:
        raise CredentialError(f"the runner key is not bound to source(s) {unbound} used by the selected entrypoints")
    if ident.agents is not None:
        not_allowed = sorted(set(agents) - set(ident.agents))
        if not_allowed:
            raise CredentialError(f"the runner key may not write agent(s) {not_allowed}")
    return ident
