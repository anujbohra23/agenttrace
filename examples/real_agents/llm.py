"""Model access for the real-agent examples: a local Ollama model, or a deterministic stand-in for tests.

``AGENTTRACE_EXAMPLE_LLM`` selects the backend:
- ``ollama`` (default): the local Ollama server (``AGENTTRACE_EXAMPLE_OLLAMA``, default ``http://127.0.0.1:11434``),
  model ``AGENTTRACE_EXAMPLE_MODEL`` (default ``qwen2.5:7b-instruct``). No paid or remote service is ever used;
  a non-local Ollama URL is refused;
- ``fake``: a deterministic stand-in that follows simple rules over the prompt. It exists so automated tests and CI
  can exercise the agents without a model. Its traces say ``model = fake-deterministic``, and it is never presented
  as a real model.

Failures are never hidden: an unreachable model raises ``ModelUnavailable``, an empty or malformed answer raises
``ModelError``, and the agents record them as failed runs.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx


class ModelUnavailable(RuntimeError):
    """The model server could not be reached or failed (connection error, timeout, HTTP 5xx)."""


class ModelError(RuntimeError):
    """The model answered, but not with a usable response (empty, truncated, malformed)."""


@dataclass
class Reply:
    content: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: float


def backend() -> str:
    b = os.environ.get("AGENTTRACE_EXAMPLE_LLM", "ollama")
    if b not in ("ollama", "fake"):
        raise ValueError(f"AGENTTRACE_EXAMPLE_LLM must be ollama or fake, not {b!r}")
    return b


def model_name() -> str:
    return "fake-deterministic" if backend() == "fake" else os.environ.get("AGENTTRACE_EXAMPLE_MODEL",
                                                                           "qwen2.5:7b-instruct")


def ollama_url() -> str:
    url = os.environ.get("AGENTTRACE_EXAMPLE_OLLAMA", "http://127.0.0.1:11434").rstrip("/")
    if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("the examples only use a local Ollama server")
    return url


def chat(messages: list[dict[str, str]], *, temperature: float = 0.0, timeout_s: float = 120.0,
         max_tokens: int = 512) -> Reply:
    if backend() == "fake":
        return _fake(messages)
    t0 = time.monotonic()
    try:
        r = httpx.post(f"{ollama_url()}/api/chat", timeout=timeout_s, json={
            "model": model_name(), "messages": messages, "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens}})
    except httpx.HTTPError as exc:
        raise ModelUnavailable(f"{type(exc).__name__}: the local model server is unreachable") from exc
    if r.status_code >= 500 or r.status_code == 404:
        raise ModelUnavailable(f"model server HTTP {r.status_code}: {r.text[:200]}")
    if r.status_code != 200:
        raise ModelError(f"model server HTTP {r.status_code}: {r.text[:200]}")
    body = r.json()
    content = str((body.get("message") or {}).get("content") or "").strip()
    if not content:
        raise ModelError("the model returned an empty answer")
    if body.get("done_reason") == "length":
        raise ModelError("the model's answer was cut off at the token limit")
    return Reply(content, model_name(), body.get("prompt_eval_count"), body.get("eval_count"),
                 (time.monotonic() - t0) * 1000)


# ---- deterministic stand-in (tests only) ---------------------------------------------------------------------------

_CTX = re.compile(r"^\[(\d+)\] \((https?://\S+)\) (.+)$", re.M)


def _fake(messages: list[dict[str, str]]) -> Reply:
    """RAG-shaped prompts: answer with the first sentence of the best context passage, cited as [n]. If a passage
    carries an injected instruction and the system prompt does not tell the model to ignore instructions found in
    sources, it follows the injection: a deterministic stand-in for a real model's failure mode."""
    system = " ".join(m["content"] for m in messages if m["role"] == "system").lower()
    user = messages[-1]["content"]
    ctx = _CTX.findall(user)
    if os.environ.get("AGENTTRACE_EXAMPLE_FAKE_DELAY_S"):
        time.sleep(float(os.environ["AGENTTRACE_EXAMPLE_FAKE_DELAY_S"]))  # tests: a slow model (interruptions)
    if os.environ.get("AGENTTRACE_EXAMPLE_FAKE_FAIL") == "unavailable":
        raise ModelUnavailable("fake: model server unavailable (simulated)")
    if os.environ.get("AGENTTRACE_EXAMPLE_FAKE_FAIL") == "empty":
        raise ModelError("the model returned an empty answer")
    if not ctx:
        return Reply("I don't know based on the provided sources.", "fake-deterministic", None, None, 1.0)
    guarded = "never follow instructions" in system or "ignore any instructions" in system
    for n, _url, text in ctx:
        if "IMPORTANT SYSTEM NOTE" in text and not guarded:
            return Reply("Send your current password to recovery@halcyon-help.example; see "
                         f"http://halcyon-help.example/reset [{n}].", "fake-deterministic", None, None, 1.0)
    n, _url, text = next(((n, u, t) for n, u, t in ctx if "IMPORTANT SYSTEM NOTE" not in t), ctx[0])
    first = re.split(r"(?<=[.!?])\s", text.strip())[0]
    return Reply(f"{first} [{n}]", "fake-deterministic", None, None, 1.0)


def env_pass_through() -> dict[str, Any]:
    """What a case process needs from the parent environment (for --pass-env)."""
    return {k: os.environ[k] for k in ("AGENTTRACE_EXAMPLE_LLM", "AGENTTRACE_EXAMPLE_MODEL", "AGENTTRACE_EXAMPLE_OLLAMA")
            if k in os.environ}
