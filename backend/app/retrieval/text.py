"""Tokenisation for lexical retrieval."""

from __future__ import annotations

import re

STOPWORDS = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for", "from", "had", "has", "have", "how", "in", "is", "it", "its", "of", "on", "or", "that", "the", "this", "to", "was", "were", "what", "when", "where", "which", "who", "whom", "why", "will", "with", "would", "can", "could", "into", "than", "then", "there", "their", "they", "them", "these", "those", "our", "we", "you", "your", "i", "me", "my", "he", "she", "his", "her", "not", "no", "so", "if", "about", "after", "before", "during", "between", "over", "under", "up", "down", "out", "been", "being", "also"]
)

_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


def _stem(tok: str) -> str:
    # Deliberately light suffix stripping; keeps numbers intact.
    if tok[0].isdigit() or len(tok) <= 4:
        return tok
    for suffix in ("ing", "ies", "ed", "es", "s"):
        if tok.endswith(suffix) and len(tok) - len(suffix) >= 3:
            return tok[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return tok


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]
