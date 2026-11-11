"""Lazy, process-wide loading of sentence-transformers models (thread-safe)."""

from __future__ import annotations

import os
import threading
from typing import Any

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

_lock = threading.Lock()
_models: dict[tuple[str, str], Any] = {}


def get_embedder(name: str) -> Any:
    return _load("embedder", name)


def get_cross_encoder(name: str) -> Any:
    return _load("cross_encoder", name)


def _load(kind: str, name: str) -> Any:
    key = (kind, name)
    with _lock:
        if key not in _models:
            from sentence_transformers import CrossEncoder, SentenceTransformer

            _models[key] = (
                SentenceTransformer(name, device="cpu") if kind == "embedder" else CrossEncoder(name, device="cpu")
            )
        return _models[key]


def loaded_models() -> list[str]:
    return [f"{k}:{n}" for k, n in _models]
