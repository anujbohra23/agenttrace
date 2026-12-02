"""E2: versioned evaluation datasets for external agents.

* A dataset belongs to one agent and one source; only runner keys bound to that source (and, if restricted, that
  agent) may read it. People need the ``read`` scope to view it and ``operate`` to create datasets and versions.
* A version is an immutable, normalized list of cases. Its ``content_hash`` equals the runner's ``cases_hash``
  (sha256 of the canonical JSON of the normalized cases in order), so an evaluation can prove which cases it ran.
  Uploading identical content returns the existing version; anything else creates a new version. Nothing ever
  changes an accepted version (no update path; a database trigger refuses UPDATE and DELETE).
* Cases are validated like the runner's contract, and stricter: ``live`` tool modes are refused at upload, because
  the runner would refuse to run them anyway.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import AgentDataset, AgentDatasetVersion, AgentRegistration

SCHEMA_VERSION = "agenttrace.cases/v1"
MAX_CASES = 5000
MAX_CASE_BYTES = 64 * 1024
MAX_VERSION_BYTES = 8 * 1024 * 1024
NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")

SafeToolMode = Literal["fixture", "fixture_http_500", "sandbox", "deny"]


class DatasetCase(BaseModel):
    """The runner's ``Case`` (agenttrace_runner.contract), field for field, so normalized dumps hash identically."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    input: dict[str, Any]
    expected: dict[str, Any] = Field(default_factory=dict)
    tool_modes: dict[str, SafeToolMode] = Field(default_factory=dict)
    fixtures: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None


class DatasetError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def canonical_hash(value: Any) -> str:
    """Identical to the runner's ``contract.canonical_hash``."""
    canon = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


def parse_cases(*, jsonl: str | None = None, cases: list[Any] | None = None) -> list[dict[str, Any]]:
    """Validate and normalize. Errors name the line (JSONL) or index; the first 20 are reported."""
    if (jsonl is None) == (cases is None):
        raise DatasetError("invalid_upload", "give the cases either as `jsonl` text or as a `cases` list")
    raw: list[tuple[int, Any]] = []
    if jsonl is not None:
        if len(jsonl.encode()) > MAX_VERSION_BYTES:
            raise DatasetError("too_large", f"a version may hold at most {MAX_VERSION_BYTES} bytes", status=413)
        for n, line in enumerate(jsonl.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                raw.append((n, json.loads(line)))
            except ValueError:
                raw.append((n, _BadJson()))
    else:
        raw = list(enumerate(cases or [], start=1))
    if not raw:
        raise DatasetError("empty", "a dataset version needs at least one case")
    if len(raw) > MAX_CASES:
        raise DatasetError("too_many_cases", f"a version may hold at most {MAX_CASES} cases")
    errors: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    where = "line" if jsonl is not None else "index"
    for n, item in raw:
        if isinstance(item, _BadJson):
            errors.append({where: n, "error": "not valid JSON"})
            continue
        if len(json.dumps(item, default=str)) > MAX_CASE_BYTES:
            errors.append({where: n, "error": f"case larger than {MAX_CASE_BYTES} bytes"})
            continue
        modes = item.get("tool_modes") if isinstance(item, dict) else None
        if isinstance(modes, dict) and "live" in modes.values():
            errors.append({where: n, "error": "tool mode 'live' is never allowed in an evaluation dataset"})
            continue
        try:
            case = DatasetCase.model_validate(item)
        except ValidationError as exc:
            e = exc.errors()[0]
            errors.append({where: n, "error": f"{'.'.join(map(str, e['loc']))}: {e['msg']}"})
            continue
        if case.id in seen:
            errors.append({where: n, "error": f"duplicate case id {case.id!r}"})
            continue
        seen.add(case.id)
        out.append(case.model_dump(mode="json"))
    if errors:
        raise DatasetError("invalid_cases", f"{len(errors)} invalid case(s)", details=errors[:20])
    return out


class _BadJson:
    pass


# ---- access -----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Reader:
    """Who is reading: ``None`` bindings = a person or unbound key with the ``read`` scope (sees everything)."""

    sources: frozenset[str] | None = None
    agents: frozenset[str] | None = None

    @classmethod
    def from_auth(cls, auth: dict[str, Any] | None) -> Reader:
        a = auth or {}
        if a.get("member_sources") is not None:  # P4-C: a source-scoped member reads their sources' datasets only
            return cls(sources=frozenset(a["member_sources"]))
        if not a.get("evaluate_only"):
            return cls()
        agents = a.get("allowed_agents")
        return cls(sources=frozenset(a.get("allowed_sources") or ()),
                   agents=frozenset(agents) if agents is not None else None)

    def may_read(self, d: AgentDataset) -> bool:
        if self.sources is None:
            return True
        return d.source in self.sources and (self.agents is None or d.agent_id in self.agents)


# ---- service ----------------------------------------------------------------------------------------------------

def create_dataset(s: Session, *, name: str, agent_id: str, source: str, description: str | None,
                   actor: str) -> AgentDataset:
    from app.v3.ingest import is_reserved_source

    if not NAME.match(name):
        raise DatasetError("invalid_name", "dataset names are lowercase letters, digits, '.', '_' and '-'")
    if not ID.match(agent_id) or not ID.match(source):
        raise DatasetError("invalid_binding", "invalid agent id or source name")
    if is_reserved_source(source):
        raise DatasetError("reserved_source", f"source {source!r} is reserved for AgentTrace itself")
    reg = s.get(AgentRegistration, agent_id)
    if reg is not None and reg.integration == "builtin":
        raise DatasetError("builtin_agent", f"{agent_id!r} is a built-in agent; its datasets are managed separately",
                           status=409)
    if reg is not None and reg.owner_source is not None and reg.owner_source != source:
        raise DatasetError("agent_owned_elsewhere", f"agent {agent_id!r} belongs to another source", status=409)
    if s.scalar(select(AgentDataset.id).where(AgentDataset.workspace_id == "default", AgentDataset.name == name)):
        raise DatasetError("exists", f"a dataset named {name!r} already exists", status=409)
    d = AgentDataset(id=new_id(), name=name, agent_id=agent_id, source=source,
                     description=(description or "")[:2000] or None, created_by=actor[:64])
    s.add(d)
    s.flush()
    return d


def add_version(s: Session, d: AgentDataset, cases: list[dict[str, Any]], *, note: str | None,
                actor: str) -> tuple[AgentDatasetVersion, bool]:
    """(version, created). Identical content returns the existing version (created=False); never modifies one."""
    h = canonical_hash(cases)
    s.execute(select(AgentDataset.id).where(AgentDataset.id == d.id).with_for_update())  # serializes numbering
    existing = s.scalar(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == d.id,
                                                         AgentDatasetVersion.content_hash == h))
    if existing is not None:
        return existing, False
    n = (s.scalar(select(func.max(AgentDatasetVersion.version)).where(AgentDatasetVersion.dataset_id == d.id)) or 0) + 1
    v = AgentDatasetVersion(id=new_id(), dataset_id=d.id, version=n, content_hash=h, schema_version=SCHEMA_VERSION,
                            case_count=len(cases), size_bytes=len(json.dumps(cases)), case_ids=[c["id"] for c in cases],
                            cases=cases, note=(note or "")[:2000] or None, created_by=actor[:64])
    s.add(v)
    s.flush()
    return v, True


def dataset_json(d: AgentDataset, versions: list[AgentDatasetVersion] | None = None) -> dict[str, Any]:
    latest = max(versions, key=lambda v: v.version) if versions else None
    return {"id": d.id, "name": d.name, "description": d.description, "agent_id": d.agent_id, "source": d.source,
            "created_by": d.created_by, "created_at": d.created_at, "version_count": len(versions or []),
            "latest_version": version_json(latest) if latest else None}


def version_json(v: AgentDatasetVersion, *, with_cases: bool = False) -> dict[str, Any]:
    out = {"id": v.id, "dataset_id": v.dataset_id, "version": v.version, "content_hash": v.content_hash,
           "schema_version": v.schema_version, "case_count": v.case_count, "size_bytes": v.size_bytes,
           "case_ids": v.case_ids, "note": v.note, "created_by": v.created_by, "created_at": v.created_at}
    if with_cases:
        out["cases"] = v.cases
    return out


def get_version(s: Session, d: AgentDataset, version: int) -> AgentDatasetVersion | None:
    return s.scalar(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == d.id,
                                                      AgentDatasetVersion.version == version))
