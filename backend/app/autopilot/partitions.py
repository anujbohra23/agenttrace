"""Immutable dataset partitions: optimization cases vs held-out validation cases.

Splits are deterministic (seeded, stratified by primary tag) and frozen on first creation with a
content hash. A partition can never be silently re-drawn: the same (dataset, name) returns the
stored membership, and a changed dataset hash is rejected.
"""

from __future__ import annotations

import random
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import DatasetPartition, EvalCase, EvalDataset
from app.execution.service import ExecutionRequestError

DEFAULT_NAME = "default-v1"
DEFAULT_SEED = 2026
HOLDOUT_FRACTION = 0.3


def split(cases: list[EvalCase], seed: int, holdout_fraction: float) -> tuple[list[str], list[str]]:
    by_tag: dict[str, list[str]] = {}
    for c in sorted(cases, key=lambda c: c.case_key):
        by_tag.setdefault((c.tags or ["untagged"])[0], []).append(c.case_key)
    rng = random.Random(seed)
    opt, hold = [], []
    for tag in sorted(by_tag):
        keys = by_tag[tag][:]
        rng.shuffle(keys)
        n_hold = round(len(keys) * holdout_fraction)
        hold += keys[:n_hold]
        opt += keys[n_hold:]
    return sorted(opt), sorted(hold)


def get_or_create(session: Session, dataset_id: str, name: str = DEFAULT_NAME, seed: int = DEFAULT_SEED,
                  holdout_fraction: float = HOLDOUT_FRACTION) -> DatasetPartition:
    ds = session.get(EvalDataset, dataset_id)
    if ds is None:
        raise ExecutionRequestError("unknown dataset", status_code=404)
    existing = session.scalar(select(DatasetPartition).where(DatasetPartition.dataset_id == dataset_id,
                                                             DatasetPartition.name == name))
    if existing is not None:
        if existing.dataset_hash != ds.content_hash:
            raise ExecutionRequestError("dataset content changed since this partition was frozen", status_code=409)
        return existing
    cases = list(session.scalars(select(EvalCase).where(EvalCase.dataset_id == dataset_id)))
    opt, hold = split(cases, seed, holdout_fraction)
    p = DatasetPartition(id=new_id(), dataset_id=dataset_id, name=name, seed=seed, dataset_hash=ds.content_hash,
                         optimization_keys=opt, holdout_keys=hold,
                         partition_hash=stable_hash({"opt": opt, "hold": hold, "ds": ds.content_hash}, length=64))
    session.add(p)
    session.flush()
    return p


def ordered(keys: list[str], seed: int) -> list[str]:
    """Deterministic evaluation order (so successive-halving rungs are nested and reproducible)."""
    ks = sorted(keys)
    random.Random(seed).shuffle(ks)
    return ks


def partition_json(p: DatasetPartition) -> dict[str, Any]:
    return {"partition_id": p.id, "dataset_id": p.dataset_id, "name": p.name, "seed": p.seed,
            "dataset_hash": p.dataset_hash, "partition_hash": p.partition_hash,
            "optimization_cases": len(p.optimization_keys), "holdout_cases": len(p.holdout_keys),
            "optimization_keys": p.optimization_keys, "holdout_uses": p.holdout_uses}
