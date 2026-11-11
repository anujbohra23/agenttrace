"""Markdown corpus loader.

Each document is a markdown file with a simple ``key: value`` front-matter block. Every
``## Heading`` section becomes one passage with a stable ID ``{doc_id}#{n}`` (1-based), so
evaluation relevance judgements and citations can refer to exact passage locations.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Passage:
    passage_id: str
    doc_id: str
    doc_title: str
    doc_type: str
    doc_date: str
    heading: str
    text: str
    position: int

    @property
    def index_text(self) -> str:
        """Text used for indexing: document title and heading give each passage context."""
        return f"{self.doc_title}. {self.heading}. {self.text}"


@dataclass(frozen=True)
class Document:
    doc_id: str
    title: str
    doc_type: str
    date: str
    source: str
    passages: tuple[Passage, ...]


@dataclass
class Corpus:
    documents: dict[str, Document]
    passages: list[Passage]
    content_hash: str

    def __post_init__(self) -> None:
        self._by_id = {p.passage_id: p for p in self.passages}

    def get_passage(self, passage_id: str) -> Passage | None:
        return self._by_id.get(passage_id)

    def has_passage(self, passage_id: str) -> bool:
        return passage_id in self._by_id


_FRONT = re.compile(r"^---\n(.*?)\n---\n", re.S)


def parse_document(text: str, fallback_id: str) -> Document:
    meta: dict[str, str] = {}
    body = text
    m = _FRONT.match(text)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        body = text[m.end():]
    doc_id = meta.get("id", fallback_id)
    title = meta.get("title", doc_id)
    sections = re.split(r"^## +(.+)$", body, flags=re.M)
    passages: list[Passage] = []
    # re.split with a group yields [preamble, h1, body1, h2, body2, ...]
    for i in range(1, len(sections) - 1, 2):
        heading = sections[i].strip()
        content = " ".join(sections[i + 1].split())
        if not content:
            continue
        pos = len(passages) + 1
        passages.append(Passage(
            passage_id=f"{doc_id}#{pos}", doc_id=doc_id, doc_title=title,
            doc_type=meta.get("doc_type", "document"), doc_date=meta.get("date", ""),
            heading=heading, text=content, position=pos,
        ))
    return Document(doc_id=doc_id, title=title, doc_type=meta.get("doc_type", "document"),
                    date=meta.get("date", ""), source=meta.get("source", ""), passages=tuple(passages))


def load_corpus(directory: Path) -> Corpus:
    files = sorted(directory.glob("*.md"))
    if not files:
        raise FileNotFoundError(f"no corpus documents found in {directory}")
    h = hashlib.sha256()
    docs: dict[str, Document] = {}
    for f in files:
        raw = f.read_text(encoding="utf-8")
        h.update(f.name.encode())
        h.update(raw.encode())
        doc = parse_document(raw, f.stem)
        if doc.doc_id in docs:
            raise ValueError(f"duplicate document id {doc.doc_id!r}")
        docs[doc.doc_id] = doc
    passages = [p for d in docs.values() for p in d.passages]
    return Corpus(documents=docs, passages=passages, content_hash=h.hexdigest()[:16])
