"""SDK credential handling (P2 follow-up). The failure path: a key file with two lines (or any key with whitespace)
made httpx raise ``LocalProtocolError("Illegal header value b'Bearer <key>'")``, and the SDK stored that message,
with the whole key, in its ``DeliveryReport.errors``. Callers print and log those errors."""

from __future__ import annotations

import logging

import httpx
import pytest
from agenttrace_sdk import AgentTraceClient, V3Client
from agenttrace_sdk.redact import checked_api_key, scrub_credentials

SECRET = "atk_" + "S3cr3tV4lu3" * 4  # synthetic, never a real key


def leaks(text: str) -> bool:
    return SECRET in text or SECRET[4:20] in text


def test_a_malformed_key_is_refused_without_showing_it() -> None:
    for bad in (f"atk_prefix\n{SECRET}", f"{SECRET} trailing words", f"{SECRET}\x00", "a\tb"):
        with pytest.raises(ValueError) as exc:
            V3Client(endpoint="http://127.0.0.1:9", agent_id="a", source="s", api_key=bad)
        assert not leaks(str(exc.value)) and "not shown" in str(exc.value)
    assert checked_api_key(f"  {SECRET}\n") == SECRET  # a key file's trailing newline is fine
    assert checked_api_key("") is None and checked_api_key(None) is None


def test_delivery_errors_never_contain_the_key(caplog) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:  # what httpx raises for an unusable header value
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {SECRET}\\nmore'")
    c = V3Client(endpoint="http://127.0.0.1:9", agent_id="a", source="s", api_key=SECRET, max_retries=0,
                 backoff_s=0, http_client=httpx.Client(transport=httpx.MockTransport(refuse)))
    c.register(display_name="x")
    c.emit({"type": "run", "event_id": "e1", "trace_id": "a" * 32, "agent_id": "a", "status": "completed",
            "started_at": "2026-11-29T00:00:00Z"})
    rep = c.flush()
    assert rep.errors and all("LocalProtocolError" in e for e in rep.errors)
    assert not any(leaks(e) for e in rep.errors), rep.errors
    assert all("<redacted>" in e for e in rep.errors)

    def server_echo(request: httpx.Request) -> httpx.Response:  # even a server that echoes the header
        return httpx.Response(401, text=f"bad key {request.headers['authorization']}")
    c2 = V3Client(endpoint="http://127.0.0.1:9", agent_id="a", source="s", api_key=SECRET, max_retries=0,
                  backoff_s=0, http_client=httpx.Client(transport=httpx.MockTransport(server_echo)))
    c2.register(display_name="x")
    assert c2.report.errors and not any(leaks(e) for e in c2.report.errors)

    legacy = AgentTraceClient(endpoint="http://127.0.0.1:9", max_retries=0, backoff_s=0, http_client=httpx.Client(
        headers={"Authorization": f"Bearer {SECRET}"}, transport=httpx.MockTransport(refuse)))
    with caplog.at_level(logging.WARNING, logger="agenttrace_sdk"):
        legacy._post({"trace": {}, "spans": []})
    assert legacy.report.errors and not any(leaks(e) for e in legacy.report.errors)
    assert not any(leaks(str(getattr(r, "error", ""))) for r in caplog.records)


def test_scrub_credentials() -> None:
    assert scrub_credentials(f"x {SECRET} y", SECRET) == "x <redacted> y"
    assert "<redacted>" in scrub_credentials(f"b'Bearer {SECRET}\\nother'")
    assert scrub_credentials("token atk_abcdefghij123") == "token atk_<redacted>"
    assert scrub_credentials("HTTP 500: upstream error") == "HTTP 500: upstream error"  # nothing else changes
