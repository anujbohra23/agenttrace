"""Integration 3: an existing agent behind HTTP, in your environment.

Two halves, both yours to run:

1. **The service traces itself.** Add ``trace_run`` to the request handler, and pass the caller's W3C
   ``traceparent`` header as ``parent_traceparent``, so a caller's trace (for example the runner's, during an
   evaluation) links to the service's own trace. This file includes a minimal standard-library service::

       PYTHONPATH=sdk:examples python -m onboarding.http_agent serve --port 8765 \\
           --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/sdk.key --agent-id my-agent --source my-source

2. **A client sends a test request** (and, during an evaluation, the runner's entrypoint does the same)::

       PYTHONPATH=sdk:examples python -m onboarding.http_agent send-test-trace --url http://127.0.0.1:8765/triage \\
           --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/sdk.key --agent-id my-agent --source my-source

AgentTrace never calls your service and is never a proxy in front of it: the service runs where it runs today, and
only telemetry reaches AgentTrace. The service accepts loopback connections only unless you pass ``--host``.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
from agenttrace_sdk import V3Client, start_span, trace_run, trace_tool, traceparent

from onboarding import common
from onboarding.agent import local_lookup, triage

MAX_BODY = 64 * 1024


@trace_tool("lookup_order", effect="read")
def lookup_order(order_id: str) -> dict[str, Any]:
    return local_lookup(order_id)


def make_server(client: V3Client, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Your existing service, plus ``trace_run`` in its handler."""
    lock = threading.Lock()  # the example's SDK client is shared by request threads

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/triage":
                return self._send(404, {"error": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self._send(413, {"error": "body too large"})
            try:
                ticket = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(ticket, dict):
                    raise ValueError("a JSON object is required")
            except ValueError as exc:
                return self._send(400, {"error": f"invalid JSON: {exc}"})
            parent = self.headers.get("traceparent")  # malformed values are ignored by the SDK, never trusted
            trace_id = None
            try:
                with lock, trace_run(client, "triage-http", input=ticket, environment="live", agent_version="1.0.0",
                                     parent_traceparent=parent) as root:
                    trace_id = root.trace_id
                    out = triage(ticket, lookup_order, {})
                    root.set_output(out)
            except Exception as exc:  # the agent failed: the trace records it as failed; the caller gets a 500
                client.flush()
                return self._send(500, {"error": type(exc).__name__, "trace_id": trace_id})
            client.flush()
            self._send(200, {**out, "trace_id": trace_id})

        def _send(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # quiet; your service keeps its own logging
            pass

    return ThreadingHTTPServer((host, port), Handler)


def call_service(url: str, ticket: dict[str, Any], timeout_s: float = 30.0,
                 flush: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Call the service with the current span's ``traceparent`` (inside a trace) so the two traces link.

    ``flush`` (the caller's ``client.flush``) sends the caller's buffered events first: AgentTrace records the link
    when the service's trace arrives, so the caller's trace must already be there."""
    headers = {"traceparent": tp} if (tp := traceparent()) else {}
    if flush is not None:
        flush()
    with start_span("http.triage", "tool", input={"url": url}) as sp:
        r = httpx.post(url, json=ticket, headers=headers, timeout=timeout_s)
        r.raise_for_status()
        body = dict(r.json())
        sp.set_output({"status_code": r.status_code, "service_trace_id": body.get("trace_id")})
        return body


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("serve", "send-test-trace"):
        print("usage: python -m onboarding.http_agent serve|send-test-trace [options]", file=sys.stderr)
        return 2
    cmd, rest = args[0], args[1:]
    ap = common.parser(f"onboarding HTTP agent: {cmd}")
    if cmd == "serve":
        ap.add_argument("--host", default="127.0.0.1")
        ap.add_argument("--port", type=int, default=8765)
        a = ap.parse_args(rest)
        client = common.client(a)
        client.register(display_name="Onboarding example (HTTP service)", agent_version="1.0.0", framework="http",
                        tools=[{"name": "lookup_order", "effect": "read"}])
        srv = make_server(client, a.host, a.port)
        print(f"serving POST http://{a.host}:{srv.server_port}/triage (Ctrl-C to stop)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
            client.flush()
        return 0
    ap.add_argument("--url", required=True)
    a = ap.parse_args(rest)
    client = common.client(a)
    with trace_run(client, "triage-http-client", input={"url": a.url}, environment="live") as root:
        out = call_service(a.url, {"order_id": "A-100", "text": "refund my order"}, flush=client.flush)
        root.set_output(out)
    print(f"service answered: {out}")
    print(f"the service's own trace {out.get('trace_id')} links to this caller trace {root.trace_id}")
    return common.report(client.flush(), root.trace_id, a)


if __name__ == "__main__":
    raise SystemExit(main())
