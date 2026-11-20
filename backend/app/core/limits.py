"""S1.4 request limits.

* ``BodyLimitMiddleware``: refuses a request body larger than the limit with 413: by ``Content-Length`` before
  reading, or for a streamed (chunked) body after reading at most limit + 1 bytes, so memory stays bounded.
* ``DEMO_ROUTES``: the write routes that start work on the built-in demo agents (synthetic data). They answer 403
  ``demo_disabled`` when demo agents are off (the default in oidc mode and required in dedicated deployments).
"""

from __future__ import annotations

import json
import re
from typing import Any

DEMO_ROUTES = frozenset({
    ("POST", "/api/executions"), ("POST", "/api/executions/{execution_id}/evaluate"),
    ("POST", "/api/eval-runs"), ("POST", "/api/eval-runs/{run_id}/resume"),
    ("POST", "/api/experiments"), ("POST", "/api/experiments/{experiment_id}/repair"),
    ("POST", "/api/experiments/{experiment_id}/resume"), ("POST", "/api/replays"),
    ("POST", "/api/autopilot/jobs"), ("POST", "/api/autopilot/jobs/{job_id}/resume"),
    ("POST", "/api/v3/agents/{agent_id}/optimize"), ("POST", "/api/v3/refund/run"), ("POST", "/api/v3/workflow/run"),
    ("POST", "/api/v3/traces/{trace_id}/replay"),
    # configuration versions exist only for built-in agents (external agents are OBSERVE-only)
    ("POST", "/api/agents/{agent_id}/promotions"), ("POST", "/api/agents/{agent_id}/rollback"),
})


_DEMO_PATTERNS = [(m, re.compile("^" + re.sub(r"\{[^/}]+\}", "[^/]+", p) + "/?$")) for m, p in DEMO_ROUTES]


def is_demo_route(method: str, path: str) -> bool:
    """Matched on the request's own path (independent of how routers were included)."""
    return any(method == m and rx.match(path) for m, rx in _DEMO_PATTERNS)


class BodyLimitMiddleware:
    """A body with ``Content-Length`` above the limit is refused unread. A body without one (chunked) is read here,
    at most limit + 1 bytes, refused if larger, otherwise replayed to the application: memory stays bounded by the
    limit, and an oversized stream is never handed to (and misreported by) the framework's body parser."""

    def __init__(self, app: Any, limit: int) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None:
            if not length.isdigit() or int(length) > self.limit:
                await self._refuse(send)
                return
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        seen, more = 0, True
        while more:
            msg = await receive()
            if msg["type"] != "http.request":
                return  # client went away
            body = msg.get("body", b"")
            seen += len(body)
            if seen > self.limit:
                await self._refuse(send)
                return
            chunks.append(body)
            more = msg.get("more_body", False)
        replayed = False

        async def replay() -> Any:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def _refuse(self, send: Any) -> None:
        body = json.dumps({"error": {"code": "payload_too_large", "details": {"limit_bytes": self.limit},
                                     "message": f"request body larger than {self.limit} bytes"}}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})
