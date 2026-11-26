"""E1: loopback telemetry relay. Agent processes send SDK telemetry here; the supervisor forwards it to AgentTrace
under the runner's key. The agent never holds that key.

Trust boundary (docs/architecture/e1-authenticated-runner.md §2): a 127.0.0.1 listener is reachable by every local
process, so every request must carry the current case's ephemeral token (256 bits, stored only as a SHA-256 hash,
revoked when the case ends). A token authorizes exactly one binding:

* ``POST /api/v3/ingest``: batch ``source`` and ``agent_id`` must be the binding's; every event must be of an
  allowed type, carry the binding's trace id, and must not claim ``closed_by`` or rewrite ``agenttrace.runner.*``
  provenance attributes;
* ``POST /api/v3/agents/register``: only for the binding's agent; the source is set to the binding's.

Nothing else is reachable (no proxying of arbitrary paths, methods or hosts). The forwarded request is rebuilt from
the validated fields only; no client header, path, query or forwarding field is used, so the destination and the
principal cannot be changed. Requests with ``Origin``/``Sec-Fetch-Site`` (browsers) or a foreign ``Host``
(DNS rebinding) are refused. Events are still agent-reported: the relay constrains where they go and who submits
them, not what they say.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socketserver
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_EVENTS = 1000
ALLOWED_EVENT_TYPES = frozenset({"run", "span", "tool_call", "handoff", "state_transition", "link", "metric"})
PROVENANCE_PREFIX = "agenttrace.runner."
INGEST_PATH = "/api/v3/ingest"
REGISTER_PATH = "/api/v3/agents/register"


@dataclass
class RelayStats:
    """What the relay itself observed for one case (supervisor-originated facts, not agent claims)."""

    batches_forwarded: int = 0
    batches_failed: int = 0  # transport errors and non-2xx answers from AgentTrace
    events_forwarded: int = 0
    events_accepted: int = 0
    events_rejected: int = 0  # rejected or colliding events reported by AgentTrace
    events_duplicate: int = 0
    registrations: int = 0
    upstream_status: dict[str, int] = field(default_factory=dict)
    violations: list[str] = field(default_factory=list)  # requests refused by the relay (nothing forwarded)
    auth_rejected: bool = False  # AgentTrace answered 401: the runner key is no longer valid

    @property
    def complete(self) -> bool:
        return not (self.batches_failed or self.events_rejected or self.violations)

    def public(self) -> dict[str, Any]:
        return {"batches_forwarded": self.batches_forwarded, "batches_failed": self.batches_failed,
                "events_forwarded": self.events_forwarded, "events_accepted": self.events_accepted,
                "events_rejected": self.events_rejected, "events_duplicate": self.events_duplicate,
                "registrations": self.registrations, "upstream_status": dict(self.upstream_status),
                "violations": list(self.violations[:20]), "auth_rejected": self.auth_rejected}


@dataclass
class Binding:
    trace_id: str
    source: str
    agent_id: str
    run_attributes: Mapping[str, Any]
    stats: RelayStats = field(default_factory=RelayStats)
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TelemetryRelay:
    """Start with ``with TelemetryRelay(http, endpoint) as relay:``; the listener and every binding are gone
    afterwards."""

    def __init__(self, upstream: httpx.Client, endpoint: str, *, host: str = "127.0.0.1",
                 unix_socket: Path | None = None) -> None:
        """``unix_socket`` (E6, container mode): also serve on this Unix socket (mode 0666, inside the runner's private
        0700 work directory). Containers without any network reach the relay only through it; requests are checked
        exactly as on TCP (the same per-case tokens, Host and path rules)."""
        self._upstream = upstream  # the supervisor's client: the runner key is fixed at construction
        self._endpoint = endpoint.rstrip("/")  # the destination is fixed too: never taken from a request
        self._bindings: dict[str, Binding] = {}
        self._lock = threading.Lock()
        self._key_rejected = False  # set on the first 401 from AgentTrace: nothing more is sent with that key
        relay = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "agenttrace-relay"
            sys_version = ""
            timeout = 30

            def log_message(self, fmt: str, *args: Any) -> None:  # never log requests (they carry tokens)
                pass

            def do_POST(self) -> None:
                relay._handle(self)

            def _refuse_method(self) -> None:
                relay._send(self, 405, {"error": {"code": "method_not_allowed", "message": "POST only"}})

            do_GET = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _refuse_method

        self._server = ThreadingHTTPServer((host, 0), Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, name="agenttrace-relay", daemon=True)
        self.unix_socket = unix_socket
        self._uds: socketserver.ThreadingUnixStreamServer | None = None
        self._uds_thread: threading.Thread | None = None
        if unix_socket is not None:
            self._uds = socketserver.ThreadingUnixStreamServer(str(unix_socket), Handler)
            self._uds.daemon_threads = True
            os.chmod(unix_socket, 0o666)  # the container's user (nobody) must connect; the token authenticates
            self._uds_thread = threading.Thread(target=self._uds.serve_forever, name="agenttrace-relay-uds",
                                                daemon=True)

    # ---- lifecycle ------------------------------------------------------------------------------------------------
    def __enter__(self) -> TelemetryRelay:
        self._thread.start()
        if self._uds_thread is not None:
            self._uds_thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._bindings.clear()
        self._server.shutdown()
        self._server.server_close()
        if self._uds is not None:
            self._uds.shutdown()
            self._uds.server_close()
            if self.unix_socket is not None:
                self.unix_socket.unlink(missing_ok=True)
        self._thread.join(timeout=5)

    def bind(self, *, trace_id: str, source: str, agent_id: str, run_attributes: Mapping[str, Any]) -> tuple[str, Binding]:
        token = secrets.token_urlsafe(32)
        b = Binding(trace_id=trace_id, source=source, agent_id=agent_id, run_attributes=dict(run_attributes))
        with self._lock:
            self._bindings[_token_hash(token)] = b
        return token, b

    def unbind(self, token: str) -> RelayStats:
        with self._lock:
            b = self._bindings.pop(_token_hash(token), None)
        return b.stats if b is not None else RelayStats()

    @property
    def active_bindings(self) -> int:
        with self._lock:
            return len(self._bindings)

    # ---- request handling -----------------------------------------------------------------------------------------
    @staticmethod
    def _send(h: BaseHTTPRequestHandler, status: int, body: Any, raw: bytes | None = None) -> None:
        data = raw if raw is not None else json.dumps(body).encode()
        h.send_response(status)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", "no-store")
        h.end_headers()
        h.wfile.write(data)

    def _lookup(self, h: BaseHTTPRequestHandler) -> Binding:
        auth = h.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            raise _Refused(401, "unauthenticated", "a case token is required")
        digest = _token_hash(auth[7:].strip())
        with self._lock:
            for known, b in self._bindings.items():
                if hmac.compare_digest(known, digest):
                    return b
        raise _Refused(401, "unauthenticated", "unknown or expired case token")

    def _handle(self, h: BaseHTTPRequestHandler) -> None:
        binding: Binding | None = None
        try:
            # authenticate first: an unauthenticated caller learns nothing (401 for anything), and every refusal of an
            # authenticated request is recorded against its case (so the run is never scored)
            binding = self._lookup(h)
            if h.headers.get("Origin") is not None or h.headers.get("Sec-Fetch-Site") is not None:
                raise _Refused(403, "browser_request", "browser requests are not accepted")
            if (h.headers.get("Host") or "") != f"127.0.0.1:{self.port}":
                raise _Refused(421, "wrong_host", "requests must be addressed to the relay's own address")
            path = h.path
            if path not in (INGEST_PATH, REGISTER_PATH):
                raise _Refused(404, "not_found", "the relay forwards telemetry only")
            if h.headers.get("Transfer-Encoding"):
                raise _Refused(411, "length_required", "chunked bodies are not accepted")
            try:
                length = int(h.headers.get("Content-Length") or "-1")
            except ValueError:
                length = -1
            if length < 0:
                raise _Refused(411, "length_required", "Content-Length is required")
            if length > MAX_BODY_BYTES:
                raise _Refused(413, "too_large", f"body larger than {MAX_BODY_BYTES} bytes")
            try:
                body = json.loads(h.rfile.read(length) or b"null")
            except ValueError as exc:
                raise _Refused(400, "invalid_json", "the body is not JSON") from exc
            if path == INGEST_PATH:
                self._forward_ingest(h, binding, body)
            else:
                self._forward_register(h, binding, body)
        except _Refused as exc:
            if binding is not None and exc.status != 401:
                with binding.lock:
                    binding.stats.violations.append(f"{exc.code}: {exc.message}"[:200])
            self._send(h, exc.status, {"error": {"code": f"relay_{exc.code}", "message": exc.message}})

    def _check_events(self, b: Binding, events: Any) -> list[dict[str, Any]]:
        if not isinstance(events, list) or len(events) > MAX_EVENTS:
            raise _Refused(400, "invalid_batch", f"events must be a list of at most {MAX_EVENTS}")
        for i, ev in enumerate(events):
            if not isinstance(ev, dict):
                raise _Refused(400, "invalid_event", f"event {i} is not an object")
            etype = ev.get("type")
            if etype not in ALLOWED_EVENT_TYPES:
                raise _Refused(403, "event_type", f"event {i}: type {etype!r} is not relayed")
            if ev.get("trace_id") != b.trace_id:
                raise _Refused(403, "trace", f"event {i} is not for this case's trace")
            if etype == "run":
                if ev.get("agent_id") not in (None, b.agent_id):
                    raise _Refused(403, "agent", f"event {i} names another agent")
                if ev.get("closed_by") is not None:
                    raise _Refused(403, "closed_by", f"event {i}: only the runner supervisor closes a trace")
            attrs = ev.get("attributes")
            if isinstance(attrs, dict):
                for k, v in attrs.items():
                    if str(k).startswith(PROVENANCE_PREFIX) and b.run_attributes.get(k) != v:
                        raise _Refused(403, "provenance", f"event {i} rewrites runner provenance attribute {k!r}")
        return events

    def _post_upstream(self, b: Binding, path: str, payload: dict[str, Any]) -> tuple[int, bytes]:
        if self._key_rejected:  # revoked or expired: stop at once, for every case, instead of retrying a dead key
            with b.lock:  # counted as a failed batch by the caller (a non-2xx answer)
                b.stats.auth_rejected = True
                b.stats.upstream_status["not_sent"] = b.stats.upstream_status.get("not_sent", 0) + 1
            return 401, json.dumps({"error": {"code": "relay_key_rejected", "message": "AgentTrace refused the "
                                              "runner key; nothing more is forwarded"}}).encode()
        try:
            r = self._upstream.post(f"{self._endpoint}{path}", json=payload)  # nothing here comes from the child
        except httpx.TimeoutException:
            with b.lock:
                b.stats.batches_failed += 1
                b.stats.upstream_status["timeout"] = b.stats.upstream_status.get("timeout", 0) + 1
            return 504, json.dumps({"error": {"code": "relay_upstream_timeout", "message": "AgentTrace timed out"}}).encode()
        except httpx.HTTPError as exc:
            with b.lock:
                b.stats.batches_failed += 1
                b.stats.upstream_status["unreachable"] = b.stats.upstream_status.get("unreachable", 0) + 1
            return 502, json.dumps({"error": {"code": "relay_upstream_unreachable",
                                              "message": f"AgentTrace unreachable ({type(exc).__name__})"}}).encode()
        with b.lock:
            key = str(r.status_code)
            b.stats.upstream_status[key] = b.stats.upstream_status.get(key, 0) + 1
            if r.status_code == 401:
                b.stats.auth_rejected = True
                self._key_rejected = True
        return r.status_code, r.content[:MAX_BODY_BYTES]

    def _forward_ingest(self, h: BaseHTTPRequestHandler, b: Binding, body: Any) -> None:
        if not isinstance(body, dict):
            raise _Refused(400, "invalid_batch", "the batch must be an object")
        if body.get("source") != b.source:
            raise _Refused(403, "source", "the batch source is not this case's source")
        if body.get("agent_id") != b.agent_id:
            raise _Refused(403, "agent", "the batch agent is not this case's agent")
        events = self._check_events(b, body.get("events"))
        payload = {"schema_version": str(body.get("schema_version", "3.0"))[:16], "source": b.source,
                   "agent_id": b.agent_id, "events": events}
        status, raw = self._post_upstream(b, INGEST_PATH, payload)
        with b.lock:
            b.stats.events_forwarded += len(events)
            if 200 <= status < 300:
                b.stats.batches_forwarded += 1
                try:
                    out = json.loads(raw)
                    b.stats.events_accepted += int(out.get("accepted", 0))
                    b.stats.events_duplicate += int(out.get("duplicates", 0))
                    b.stats.events_rejected += len(out.get("rejected", [])) + len(out.get("collisions", []))
                except (ValueError, AttributeError, TypeError):
                    b.stats.events_rejected += len(events)  # an unreadable answer is not proof of acceptance
            elif status not in (502, 504):  # transport failures were counted in _post_upstream
                b.stats.batches_failed += 1
        self._send(h, status, None, raw=raw)

    def _forward_register(self, h: BaseHTTPRequestHandler, b: Binding, body: Any) -> None:
        if not isinstance(body, dict) or body.get("agent_id") != b.agent_id:
            raise _Refused(403, "agent", "registration is only for this case's agent")
        payload = {**body, "source": b.source}
        status, raw = self._post_upstream(b, REGISTER_PATH, payload)
        with b.lock:
            if 200 <= status < 300:
                b.stats.registrations += 1
        self._send(h, status, None, raw=raw)
