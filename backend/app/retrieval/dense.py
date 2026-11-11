"""Dense retrieval with sentence-transformer embeddings and cosine similarity.

Passage embeddings are cached on disk keyed by (model, corpus hash), so restarts do not
re-encode the corpus and a changed corpus can never reuse stale vectors.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from app.retrieval.models import get_embedder


class DenseIndex:
    def __init__(self, ids: Sequence[str], texts: Sequence[str], model_name: str, corpus_hash: str,
                 cache_dir: Path | None = None) -> None:
        self.ids = list(ids)
        self.model_name = model_name
        self._lock = threading.Lock()
        key = hashlib.sha256(f"{model_name}|{corpus_hash}".encode()).hexdigest()[:16]
        cache_file = cache_dir / f"emb_{key}.npy" if cache_dir else None
        if cache_file is not None and cache_file.exists():
            vecs = np.load(cache_file)
            if vecs.shape[0] != len(self.ids):
                vecs = self._encode(texts)
        else:
            vecs = self._encode(texts)
            if cache_file is not None:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                np.save(cache_file, vecs)
        self.vectors = vecs.astype(np.float32)

    def _encode(self, texts: Sequence[str]) -> np.ndarray:
        model = get_embedder(self.model_name)
        with self._lock:
            return np.asarray(model.encode(list(texts), batch_size=32, normalize_embeddings=True,
                                           show_progress_bar=False))

    def search(self, query: str, k: int, allowed: set[str] | None = None) -> list[tuple[str, float]]:
        model = get_embedder(self.model_name)
        with self._lock:
            q = np.asarray(model.encode([query], normalize_embeddings=True, show_progress_bar=False))[0]
        sims = self.vectors @ q.astype(np.float32)
        order = np.argsort(-sims)
        out: list[tuple[str, float]] = []
        for i in order:
            pid = self.ids[int(i)]
            if allowed is not None and pid not in allowed:
                continue
            out.append((pid, float(sims[int(i)])))
            if len(out) >= k:
                break
        return out
