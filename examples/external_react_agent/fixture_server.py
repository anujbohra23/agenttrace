"""Local, loopback-only stand-in for the Tavily search HTTP API (test fixture).

The upstream agent's ``search`` tool really executes: ``langchain_tavily`` builds and sends a real HTTP
request; only the server is local. Results come from ``fixtures/search_index.json``, or from the documents a
dataset case supplies (``documents=``, e.g. ``Case.fixtures["search"]``), and are labelled synthetic. ``mode="http_500"`` makes every request fail with HTTP 500 (a deliberately injected fault).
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


MAX_DOCUMENTS = 20


def validate_documents(documents: Any) -> list[dict[str, Any]]:
    """Case-supplied search documents: a list of {keywords, title, url, content}, all strings, bounded."""
    if not isinstance(documents, list) or not 0 < len(documents) <= MAX_DOCUMENTS:
        raise ValueError(f"search documents must be a list of 1-{MAX_DOCUMENTS} documents")
    out = []
    for d in documents:
        if not isinstance(d, dict) or set(d) != {"keywords", "title", "url", "content"}:
            raise ValueError("each search document needs exactly keywords, title, url and content")
        kws = d["keywords"]
        if (not isinstance(kws, list) or not kws or len(kws) > 20
                or not all(isinstance(k, str) and k == k.lower() and 0 < len(k) <= 40 for k in kws)):
            raise ValueError("keywords: 1-20 lowercase strings")
        if not all(isinstance(d[k], str) and 0 < len(d[k]) <= (4000 if k == "content" else 200)
                   for k in ("title", "url", "content")):
            raise ValueError("title/url (<= 200 chars) and content (<= 4000 chars) must be non-empty strings")
        out.append({"keywords": list(kws), "title": d["title"], "url": d["url"], "content": d["content"]})
    return out


class FixtureSearchServer:
    def __init__(self, mode: Mode = "ok", documents: list[dict[str, Any]] | None = None) -> None:
        if mode not in ("ok", "http_500"):
            raise ValueError(f"unknown fixture mode {mode!r}")
        self.mode: Mode = mode
        self.documents = validate_documents(documents) if documents is not None else INDEX["documents"]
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
        hits = [d for d in self.documents if words & set(d["keywords"])]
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
