"""Agent registrations: built-in agents are registered from code; SDK agents self-register (declared
capabilities only; effective capability is computed by the server from trusted adapters)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import stable_hash
from app.db.models import Agent, AgentConfigVersion, AgentRegistration, Execution, Trace
from app.execution.service import ExecutionRequestError
from app.v3.capabilities import describe, effective_capability
from app.v3.contracts import AgentRegistrationIn

BUILTIN: list[dict[str, Any]] = [
    {"agent_id": "research_agent", "display_name": "Research Agent", "framework": "langgraph",
     "declared": ["OBSERVE", "REPLAY", "OPTIMIZE"], "events": ["run", "span", "tool_call", "metric"],
     "tools": [{"name": "search_documents", "effect": "read"}, {"name": "retrieve_passages", "effect": "read"},
               {"name": "read_document", "effect": "read"}, {"name": "verify_citation", "effect": "read"}]},
    {"agent_id": "refund_agent", "display_name": "Refund Agent (simulated)", "framework": None, "version": "1.0.0",
     "declared": ["OBSERVE", "REPLAY", "OPTIMIZE"], "events": ["run", "span", "tool_call", "state_transition"],
     "tools": [{"name": "read_order", "effect": "read"}, {"name": "check_eligibility", "effect": "read"},
               {"name": "request_approval", "effect": "read"}, {"name": "issue_refund", "effect": "irreversible"}]},
    {"agent_id": "finance_report_workflow", "display_name": "Finance Report Workflow (Researcher → Analyst → Writer)",
     "framework": None, "version": "1.0.0", "declared": ["OBSERVE", "REPLAY", "OPTIMIZE"],
     "events": ["run", "span", "handoff"], "tools": []},
    {"agent_id": "retrieval_probe", "display_name": "Retrieval Probe (internal)", "framework": None,
     "declared": ["OBSERVE"], "events": ["run", "span"], "tools": []},
    {"agent_id": "failure_investigator", "display_name": "Failure Investigator (internal)", "framework": "langgraph",
     "declared": ["OBSERVE"], "events": ["run", "span"], "tools": []},
    {"agent_id": "autopilot_optimizer", "display_name": "Autopilot Optimizer (internal)", "framework": "langgraph",
     "declared": ["OBSERVE"], "events": ["run", "span"], "tools": []},
]


def _upsert(s: Session, *, agent_id: str, display_name: str, agent_version: str, framework: str | None,
            integration: str, sdk_version: str | None, declared: list[str], events: list[str],
            tools: list[dict[str, Any]], knobs: list[str]) -> AgentRegistration:
    s.execute(insert(Agent).values(id=agent_id, name=display_name, description=f"{integration} agent")
              .on_conflict_do_nothing(index_elements=["id"]))
    level, notes = effective_capability(agent_id, declared)
    adapters = {a["kind"]: a["adapter_id"] for a in describe(agent_id)}
    reg = s.get(AgentRegistration, agent_id)
    if reg is None:
        reg = AgentRegistration(agent_id=agent_id, integration=integration)
        s.add(reg)
    reg.display_name, reg.agent_version, reg.framework = display_name, agent_version, framework
    reg.integration, reg.sdk_version, reg.declared_capabilities = integration, sdk_version, declared
    reg.effective_level, reg.capability_notes, reg.supported_event_types = level, notes, events
    reg.tools, reg.knobs = tools, knobs
    reg.replay_adapter = adapters.get("replay") if level in ("REPLAY", "OPTIMIZE") else None
    reg.optimizer_adapter = adapters.get("optimizer") if level == "OPTIMIZE" else None
    reg.updated_at = datetime.now(UTC)
    s.flush()
    return reg


def sync_builtin(s: Session, extra: list[dict[str, Any]] | None = None) -> None:
    from app.execution.agents import get_agent
    from app.v3.adapters_install import install_all

    install_all()

    for b in [*BUILTIN, *(extra or [])]:
        agent = get_agent(b["agent_id"])
        version = agent.version if agent else b.get("version", "1.0.0")
        _upsert(s, agent_id=b["agent_id"], display_name=b["display_name"], agent_version=version,
                framework=b.get("framework"), integration="builtin", sdk_version=None, declared=b["declared"],
                events=b["events"], tools=b["tools"], knobs=b.get("knobs", []))


def sync_legacy(s: Session) -> int:
    """Agents that sent traces (e.g. through the v2 SDK) but never registered: OBSERVE, marked legacy."""
    known = set(s.scalars(select(AgentRegistration.agent_id)))
    names = {a.id: a.name for a in s.scalars(select(Agent))}
    candidates = set(names) | set(s.scalars(select(Trace.agent_id).distinct()))
    n = 0
    for agent_id in sorted(candidates - known):
        _upsert(s, agent_id=agent_id, display_name=names.get(agent_id, agent_id), agent_version="unknown", framework=None, integration="sdk",
                sdk_version="legacy (v2 or unregistered)", declared=["OBSERVE"], events=["run", "span"], tools=[], knobs=[])
        n += 1
    return n


def register_sdk_agent(s: Session, body: AgentRegistrationIn, *, owner_source: str | None = None) -> AgentRegistration:
    """``owner_source`` (S1.2, from the authenticated key): only that source may register or re-register the agent;
    a registration owned by another source, or with no recorded owner, is refused. None = unbound (legacy) caller."""
    existing = s.get(AgentRegistration, body.agent_id)
    if existing is not None and existing.integration == "builtin":
        raise ExecutionRequestError(f"'{body.agent_id}' is a built-in agent; SDK registration cannot replace it",
                                    status_code=409)
    if owner_source is not None and existing is not None and existing.owner_source != owner_source:
        why = "has no recorded owner" if existing.owner_source is None else "is owned by another source"
        raise ExecutionRequestError(f"agent '{body.agent_id}' {why}; it cannot be re-registered with this key",
                                    status_code=409, details={"code": "not_registration_owner"})
    reg = _upsert(s, agent_id=body.agent_id, display_name=body.display_name, agent_version=body.agent_version,
                   framework=body.framework, integration="sdk", sdk_version=body.sdk_version,
                   declared=list(body.declared_capabilities), events=body.supported_event_types,
                   tools=[t.model_dump() for t in body.tools], knobs=body.knobs)
    if owner_source is not None and reg.owner_source is None:
        reg.owner_source = owner_source
    return reg


def touch(s: Session, agent_id: str) -> None:
    reg = s.get(AgentRegistration, agent_id)
    if reg is not None:
        reg.last_seen_at = datetime.now(UTC)


def registration_json(r: AgentRegistration, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"agent_id": r.agent_id, "display_name": r.display_name, "agent_version": r.agent_version,
            "framework": r.framework, "integration": r.integration, "sdk_version": r.sdk_version,
            "declared_capabilities": r.declared_capabilities, "effective_level": r.effective_level,
            "capability_notes": r.capability_notes, "supported_event_types": r.supported_event_types,
            "tools": r.tools, "knobs": r.knobs, "replay_adapter": r.replay_adapter,
            "optimizer_adapter": r.optimizer_adapter, "adapters": describe(r.agent_id),
            "last_seen_at": r.last_seen_at, "created_at": r.created_at, **({"stats": stats} if stats is not None else {})}


def agent_stats(s: Session, agent_ids: list[str], sources: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Run counts per agent in a single grouped query (no N+1). ``sources`` (P4-C scoped member): count only runs
    owned by those sources."""
    q = (select(Trace.agent_id, func.count(), func.count().filter(Trace.status == "COMPLETED"),
                func.count().filter(Trace.status.in_(["FAILED", "TIMED_OUT"])), func.max(Trace.started_at))
         .where(Trace.agent_id.in_(agent_ids)))
    if sources is not None:
        q = q.where(Trace.source.in_(sources))
    rows = s.execute(q.group_by(Trace.agent_id)).all()
    out: dict[str, dict[str, Any]] = {a: {"runs": 0, "completed": 0, "failed": 0, "last_run_at": None} for a in agent_ids}
    for a, n, ok, bad, last in rows:
        out[a] = {"runs": n, "completed": ok, "failed": bad, "last_run_at": last}
    return out


# ---- readable configuration versions -------------------------------------------------------------------


def config_version_labels(s: Session, traces: list[Trace]) -> dict[str, dict[str, Any]]:
    """Human-readable config version per trace: registry version when the run was attributed to one,
    'matches vN' when its config hash equals a registered version, otherwise 'unversioned' (+hash)."""
    from app.execution.agents import get_agent

    ex_ids = [t.execution_id for t in traces if t.execution_id]
    ex_ver = dict(s.execute(select(Execution.id, Execution.config_version_id).where(Execution.id.in_(ex_ids))).all()) if ex_ids else {}
    versions = {v.id: v for v in s.scalars(select(AgentConfigVersion))}
    by_hash = {(v.agent_id, v.config_hash): v for v in versions.values()}
    out: dict[str, dict[str, Any]] = {}
    for t in traces:
        vid = ex_ver.get(t.execution_id) if t.execution_id else None
        if vid and vid in versions:
            out[t.id] = {"label": f"v{versions[vid].version}", "basis": "registry", "version_id": vid}
            continue
        v3 = (t.attributes or {}).get("v3") or {}
        if v3.get("config_version"):
            out[t.id] = {"label": str(v3["config_version"]), "basis": "reported by agent", "version_id": None}
            continue
        agent = get_agent(t.agent_id)
        h = None
        if agent is not None and t.config:
            try:
                h = stable_hash(agent.config_model.model_validate(t.config).model_dump(mode="json"))
            except Exception:
                h = None
        match = by_hash.get((t.agent_id, h)) if h else None
        if match is not None:
            out[t.id] = {"label": f"matches v{match.version}", "basis": "config hash match", "version_id": match.id}
        elif h:
            out[t.id] = {"label": f"unversioned · {h[:8]}", "basis": "not in registry", "version_id": None}
        else:
            out[t.id] = {"label": "unknown", "basis": "no configuration recorded", "version_id": None}
    return out
