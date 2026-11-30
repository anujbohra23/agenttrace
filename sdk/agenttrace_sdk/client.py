"""HTTP delivery with bounded batching, retries and an explicit delivery report.

Spans are buffered per trace and sent to ``POST /api/ingest/traces``. The server ingests
idempotently (re-sent spans are ignored), so retries are safe. If the server is unreachable the
agent keeps running; failed batches are counted and reported, never silently treated as delivered.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from agenttrace_sdk.redact import scrub_credentials

log = logging.getLogger("agenttrace_sdk")


@dataclass
class DeliveryReport:
    batches_sent: int = 0
    batches_failed: int = 0
    spans_accepted: int = 0
    spans_duplicate: int = 0
    errors: list[str] = field(default_factory=list)
    rejected_events: int = 0  # events the server refused (validation / collision); V3 client only

    @property
    def ok(self) -> bool:
        """No batch failed to be delivered (unchanged meaning, kept for compatibility)."""
        return self.batches_failed == 0

    @property
    def complete(self) -> bool:
        """Every event was delivered and accepted: no failed batch and no rejected event. Use this before treating
        the recorded telemetry as complete evidence (the server marks traces with rejected events incomplete)."""
        return self.batches_failed == 0 and self.rejected_events == 0


class AgentTraceClient:
    def __init__(self, *, endpoint: str = "http://127.0.0.1:8000", project: str = "external-agent",
                 agent_version: str = "unversioned", max_batch_spans: int = 200, max_retries: int = 3,
                 timeout_s: float = 5.0, backoff_s: float = 0.2, http_client: httpx.Client | None = None,
                 enabled: bool = True) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.project = project
        self.agent_version = agent_version
        self.max_batch_spans = max(1, min(max_batch_spans, 500))  # server limit: 500 spans per batch
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.enabled = enabled
        self._http = http_client or httpx.Client(timeout=timeout_s)
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, Any]] = {}  # trace_id -> {"trace": header, "spans": [...]}
        self.report = DeliveryReport()

    # called by the tracing layer
    def record_span(self, trace_header: dict[str, Any], span: dict[str, Any]) -> None:
        if not self.enabled:
            return
        with self._lock:
            entry = self._pending.setdefault(trace_header["trace_id"], {"trace": trace_header, "spans": []})
            entry["trace"] = trace_header
            entry["spans"].append(span)
            full = len(entry["spans"]) >= self.max_batch_spans
        if full:
            self._send(trace_header["trace_id"])

    def end_trace(self, trace_header: dict[str, Any]) -> None:
        if not self.enabled:
            return
        with self._lock:
            entry = self._pending.setdefault(trace_header["trace_id"], {"trace": trace_header, "spans": []})
            entry["trace"] = trace_header
        self._send(trace_header["trace_id"])

    def flush(self) -> DeliveryReport:
        for tid in list(self._pending):
            self._send(tid)
        return self.report

    def _send(self, trace_id: str) -> None:
        with self._lock:
            entry = self._pending.pop(trace_id, None)
        if entry is None:
            return
        spans = entry["spans"]
        chunks = [spans[i:i + self.max_batch_spans] for i in range(0, len(spans), self.max_batch_spans)] or [[]]
        for chunk in chunks:
            body = {**entry["trace"], "agent_id": self.project, "agent_version": self.agent_version, "spans": chunk}
            self._post(body)

    def _post(self, body: dict[str, Any]) -> None:
        last = ""
        for attempt in range(self.max_retries + 1):
            try:
                r = self._http.post(f"{self.endpoint}/api/ingest/traces", json=body)
                if r.status_code < 300:
                    data = r.json()
                    self.report.batches_sent += 1
                    self.report.spans_accepted += int(data.get("accepted", 0))
                    self.report.spans_duplicate += int(data.get("ignored_duplicates", 0))
                    return
                last = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code < 500 and r.status_code != 429:
                    break  # client error: retrying cannot help
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(self.backoff_s * (2 ** attempt))
        last = scrub_credentials(last, *(self._http.headers.get_list("authorization") if self._http else []))
        self.report.batches_failed += 1
        self.report.errors.append(last)
        log.warning("AgentTrace delivery failed (agent continues)", extra={"error": last})
