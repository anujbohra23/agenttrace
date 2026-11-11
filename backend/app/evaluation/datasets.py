"""Versioned evaluation datasets.

A dataset file is validated (schema + every referenced passage exists in the corpus), hashed,
and synced into the database. A (name, version) pair is *frozen*: re-syncing different content
under an existing version is rejected, so experiment comparisons always refer to identical cases.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import EvalCase, EvalDataset
from app.retrieval.corpus import Corpus


class DatasetIntegrityError(Exception):
    pass


class CaseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_key: str = Field(pattern=r"^[a-z0-9\-]+$", max_length=64)
    question: str = Field(min_length=3, max_length=1000)
    answerable: bool = True
    expected_answer: str | None = None
    acceptance: dict[str, Any] = Field(default_factory=dict)
    relevant_passages: dict[str, int] = Field(default_factory=dict)
    relevant_doc_ids: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    difficulty: str = Field(pattern="^(easy|medium|hard)$")
    tags: list[str] = Field(default_factory=list)
    expected_failure: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> CaseSpec:
        if self.answerable and not self.acceptance.get("must_include"):
            raise ValueError(f"{self.case_key}: answerable cases need acceptance.must_include")
        if self.answerable and not self.relevant_passages:
            raise ValueError(f"{self.case_key}: answerable cases need relevant_passages")
        if any(g not in (1, 2) for g in self.relevant_passages.values()):
            raise ValueError(f"{self.case_key}: relevance grades must be 1 or 2")
        return self


class DatasetFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    version: str
    description: str
    corpus: str
    cases: list[CaseSpec]

    @model_validator(mode="after")
    def _unique(self) -> DatasetFile:
        keys = [c.case_key for c in self.cases]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate case_key in dataset")
        return self


def load_dataset_file(path: Path, corpus: Corpus) -> tuple[DatasetFile, str]:
    data = json.loads(path.read_text())
    ds = DatasetFile.model_validate(data)
    for case in ds.cases:
        for pid in case.relevant_passages:
            if not corpus.has_passage(pid):
                raise DatasetIntegrityError(f"{case.case_key}: unknown passage {pid!r}")
    return ds, stable_hash(data, length=64)


def sync_dataset(session: Session, ds: DatasetFile, content_hash: str, corpus_hash: str) -> EvalDataset:
    existing = session.scalar(select(EvalDataset).where(EvalDataset.name == ds.name,
                                                        EvalDataset.version == ds.version))
    if existing is not None:
        if existing.content_hash != content_hash:
            raise DatasetIntegrityError(
                f"dataset {ds.name}@{ds.version} already exists with different content; bump the version")
        return existing
    row = EvalDataset(id=new_id(), name=ds.name, version=ds.version, description=ds.description,
                      content_hash=content_hash, case_count=len(ds.cases), corpus_hash=corpus_hash)
    session.add(row)
    for c in ds.cases:
        session.add(EvalCase(
            id=new_id(), dataset_id=row.id, case_key=c.case_key, question=c.question, answerable=c.answerable,
            expected_answer=c.expected_answer, acceptance=c.acceptance, relevant_doc_ids=c.relevant_doc_ids,
            relevant_passages=c.relevant_passages, expected_tools=c.expected_tools, difficulty=c.difficulty,
            tags=c.tags, expected_failure=c.expected_failure,
        ))
    session.flush()
    return row


def sync_all_datasets(session: Session, directory: Path, corpus: Corpus) -> list[EvalDataset]:
    out = []
    for path in sorted(directory.glob("*.json")):
        ds, h = load_dataset_file(path, corpus)
        out.append(sync_dataset(session, ds, h, corpus.content_hash))
    return out
