"""Local, loopback-only stand-in for the Tavily search HTTP API (test fixture).

The upstream agent's ``search`` tool really executes: ``langchain_tavily`` builds and sends a real HTTP
request; only the server is local. Results come from ``fixtures/search_index.json`` and are labelled
synthetic. ``mode="http_500"`` makes every request fail with HTTP 500 (a deliberately injected fault).
Every request and the status served are logged, so the harness can show what the server really did.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal

INDEX = json.loads((Path(__file__).parent / "fixtures" / "search_index.json").read_text())
Mode = Literal["ok", "http_500"]


class FixtureSearchServer:
    def __init__(self, mode: Mode = "ok") -> None:
        if mode not in ("ok", "http_500"):
            raise ValueError(f"unknown fixture mode {mode!r}")
        self.mode: Mode = mode
        self.log: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # quiet
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    body = {}
                query = str(body.get("query", ""))
                if self.path != "/search":
                    status, payload = 404, {"detail": "not found"}
                elif server.mode == "http_500":
                    status, payload = 500, {"detail": "injected fixture fault: internal server error"}
                else:
                    status, payload = 200, server._search(query, int(body.get("max_results") or 5))
                with server._lock:
                    server.log.append({"at": datetime.now(UTC).isoformat(), "path": self.path, "query": query,
                                       "status": status, "results": len(payload.get("results", []))})
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # loopback only, ephemeral port
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="fixture-tavily", daemon=True)

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def _search(self, query: str, max_results: int) -> dict[str, Any]:
        words = {w.strip(".,?!'\"").lower() for w in query.split()}
        hits = [d for d in INDEX["documents"] if words & set(d["keywords"])]
        return {"query": query, "follow_up_questions": None, "answer": None, "images": [],
                "results": [{"title": d["title"], "url": d["url"], "content": d["content"], "score": 0.9,
                             "raw_content": None} for d in hits[:max_results]],
                "response_time": 0.01, "fixture": "synthetic"}

    def __enter__(self) -> FixtureSearchServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            statuses: dict[str, int] = {}
            for e in self.log:
                statuses[str(e["status"])] = statuses.get(str(e["status"]), 0) + 1
            return {"mode": self.mode, "requests": len(self.log), "statuses": statuses, "log": list(self.log)}
