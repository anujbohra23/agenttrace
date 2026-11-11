"""Process-wide shared resources (retrieval engine, LLM provider)."""

from __future__ import annotations

import threading

from app.core.config import get_settings
from app.llm.provider import OllamaProvider
from app.retrieval.corpus import load_corpus
from app.retrieval.pipeline import RetrievalEngine

_lock = threading.Lock()
_engine: RetrievalEngine | None = None


def get_retrieval_engine() -> RetrievalEngine:
    global _engine
    with _lock:
        if _engine is None:
            s = get_settings()
            _engine = RetrievalEngine(load_corpus(s.corpus_dir), s.embedding_model, s.reranker_model,
                                      cache_dir=s.cache_dir / "embeddings")
        return _engine


def get_provider() -> OllamaProvider:
    return OllamaProvider(get_settings().ollama_base_url)
