"""LLM provider abstraction with a local Ollama implementation.

The provider talks to Ollama's ``/api/chat`` endpoint directly through HTTPX so that timeouts,
error classification and token accounting are explicit rather than hidden in a framework.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.core.errors import (
    ProviderConnectionError,
    ProviderResponseError,
    ProviderTimeoutError,
    RateLimitedError,
)


@dataclass
class LLMResult:
    content: str
    model: str
    provider: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: float
    done_reason: str | None = None
    provider_meta: dict[str, Any] = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str

    def chat(self, messages: list[dict[str, str]], *, model: str, json_schema: dict[str, Any] | None = None,
             temperature: float = 0.0, timeout_s: float = 60.0, max_tokens: int = 1024,
             num_ctx: int = 8192, seed: int | None = 7) -> LLMResult: ...

    def list_models(self, timeout_s: float = 3.0) -> list[str]: ...


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    def _client(self, timeout_s: float) -> httpx.Client:
        timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        return httpx.Client(base_url=self.base_url, timeout=timeout, transport=self._transport)

    def list_models(self, timeout_s: float = 3.0) -> list[str]:
        try:
            with self._client(timeout_s) as c:
                r = c.get("/api/tags")
                r.raise_for_status()
                return sorted(m["name"] for m in r.json().get("models", []))
        except httpx.TimeoutException as e:
            raise ProviderTimeoutError(f"Ollama did not answer /api/tags within {timeout_s}s") from e
        except httpx.ConnectError as e:
            raise ProviderConnectionError(f"Cannot connect to Ollama at {self.base_url}") from e

    def chat(self, messages: list[dict[str, str]], *, model: str, json_schema: dict[str, Any] | None = None,
             temperature: float = 0.0, timeout_s: float = 60.0, max_tokens: int = 1024,
             num_ctx: int = 8192, seed: int | None = 7) -> LLMResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": "5m",  # free ~5 GB of RAM soon after the last call
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": num_ctx},
        }
        if seed is not None:
            body["options"]["seed"] = seed
        if json_schema is not None:
            body["format"] = json_schema
        t0 = time.perf_counter()
        try:
            with self._client(timeout_s) as c:
                r = c.post("/api/chat", json=body)
        except httpx.TimeoutException as e:
            raise ProviderTimeoutError(
                f"Ollama model {model!r} did not respond within {timeout_s}s",
                details={"timeout_s": timeout_s, "model": model},
            ) from e
        except httpx.ConnectError as e:
            raise ProviderConnectionError(
                f"Cannot connect to Ollama at {self.base_url}", details={"base_url": self.base_url}
            ) from e
        except httpx.TransportError as e:
            # e.g. RemoteProtocolError: the server (or its model runner) dropped the connection mid-request
            raise ProviderConnectionError(
                f"Ollama connection failed during the request: {type(e).__name__}: {e}",
                details={"base_url": self.base_url, "transport_error": type(e).__name__},
            ) from e
        latency_ms = (time.perf_counter() - t0) * 1000
        if r.status_code == 429:
            raise RateLimitedError("Provider returned HTTP 429 (rate limited)",
                                   details={"status_code": 429, "retry_after": r.headers.get("retry-after")})
        if r.status_code >= 400:
            raise ProviderResponseError(
                f"Ollama returned HTTP {r.status_code}: {r.text[:300]}",
                details={"status_code": r.status_code, "model": model},
            )
        try:
            data = r.json()
        except json.JSONDecodeError as e:
            raise ProviderResponseError("Ollama returned a non-JSON response body") from e
        content = (data.get("message") or {}).get("content", "")
        return LLMResult(
            content=content,
            model=data.get("model", model),
            provider=self.name,
            # Ollama omits counts in some cases (e.g. cached prompt) -> keep None = unknown.
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            latency_ms=latency_ms,
            done_reason=data.get("done_reason"),
            provider_meta={
                k: data.get(k)
                for k in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration")
                if data.get(k) is not None
            },
        )
