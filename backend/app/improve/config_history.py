"""W4 (plan G3): configuration history for runner and SDK agents, which have no configuration registry.

A configuration is identified by its content hash. Its history is assembled, read-only, from the records that
already name it, each kept with its kind and id:

* ``evaluation``: an evaluation ran it (runner-reported name, entrypoint and settings; hash recomputed by the server);
* ``proposal_candidate``: a reviewed proposal's candidate (its baseline hash is the parent);
* ``experiment_baseline`` / ``experiment_candidate``: an improvement experiment compared it;
* ``release_baseline`` / ``release_candidate``: a release proposal named it;
* ``released`` / ``rolled_back_to``: someone recorded applying it (AgentTrace never deploys).

Settings are shown only from a record that stores them; ``parents`` only from recorded relationships (a proposal's
baseline → candidate, a release's previous → released hash). Nothing is inferred from names or timestamps.
Visibility: evaluations as ``evaluations.readable``; experiments as ``experiments.visible``; release records as
``releases.visible`` / ``released_visible``. Records the caller can't read contribute nothing.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    AgentEvaluation,
    ImprovementExperiment,
    ImprovementProposal,
    ProposalGeneration,
    ReleasedConfiguration,
    ReleaseProposal,
)

MAX_RECORDS = 500  # per record kind: a bounded history (the response says when a limit was reached)


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


def history(s: Session, auth: dict[str, Any], agent_id: str, source: str | None = None) -> dict[str, Any]:
    from app.auth.scope import restrict
    from app.improve import experiments as xp
    from app.improve import releases as rel
    from app.v3 import evaluations as evs

    configs: dict[str, dict[str, Any]] = {}
    truncated: list[str] = []

    def touch(h: str | None, *, kind: str, record_id: str, at: datetime | None, src: str, name: str | None = None,
              entrypoint: str | None = None, settings: dict[str, Any] | None = None, status: str | None = None,
              parent: str | None = None, by: str | None = None, ref: str | None = None) -> None:
        if not h:
            return
        c = configs.setdefault(h, {"config_hash": h, "names": [], "sources": [], "entrypoint": None, "settings": None,
                                   "settings_from": None, "parents": [], "first_seen": None, "last_seen": None,
                                   "released": False, "origins": []})
        if name and name not in c["names"]:
            c["names"].append(name)
        if src not in c["sources"]:
            c["sources"].append(src)
        if entrypoint and not c["entrypoint"]:
            c["entrypoint"] = entrypoint
        if isinstance(settings, dict) and c["settings"] is None:
            c["settings"], c["settings_from"] = settings, f"{kind}:{record_id}"
        if parent and parent != h and parent not in c["parents"]:
            c["parents"].append(parent)
        t = _iso(at)
        if t:
            c["first_seen"] = min(filter(None, [c["first_seen"], t]))
            c["last_seen"] = max(filter(None, [c["last_seen"], t]))
        if kind == "released":
            c["released"] = True
        c["origins"].append({"kind": kind, "id": record_id, "at": t, "status": status, "by": by,
                             **({"ref": ref} if ref else {})})

    def capped(kind: str, rows: list[Any]) -> list[Any]:
        if len(rows) > MAX_RECORDS:
            truncated.append(kind)
            return rows[:MAX_RECORDS]
        return rows

    q = select(AgentEvaluation).where(AgentEvaluation.agent_id == agent_id)
    if source:
        q = q.where(AgentEvaluation.source == source)
    q = restrict(q, auth, AgentEvaluation.source)  # P4-C: a scoped member's sources (and caps)
    if auth.get("evaluate_only"):
        q = q.where(AgentEvaluation.runner_key_id == auth.get("key_id"))
    readable_evals: set[str] = set()
    for ev in capped("evaluations", list(s.scalars(q.order_by(AgentEvaluation.created_at.desc()).limit(MAX_RECORDS + 1)))):
        if not evs.readable(s, auth, ev):
            continue
        readable_evals.add(ev.id)
        for c in ev.configs or []:
            touch(c.get("config_hash"), kind="evaluation", record_id=ev.id, at=ev.created_at, src=ev.source,
                  name=c.get("name"), entrypoint=c.get("entrypoint"), settings=c.get("settings"), status=ev.status)

    q2 = (select(ImprovementProposal, ProposalGeneration)
          .join(ProposalGeneration, ProposalGeneration.id == ImprovementProposal.generation_id)
          .where(ImprovementProposal.agent_id == agent_id, ImprovementProposal.candidate_config_hash.is_not(None)))
    if source:
        q2 = q2.where(ImprovementProposal.source == source)
    q2 = restrict(q2, auth, ImprovementProposal.source)  # P4-C: a scoped member's sources (and caps)
    for p, g in capped("proposals", list(s.execute(q2.order_by(ImprovementProposal.created_at.desc()).limit(MAX_RECORDS + 1)).all())):
        if g.evaluation_id not in readable_evals and not evs.readable(s, auth, s.get(AgentEvaluation, g.evaluation_id)):
            continue
        cc = p.candidate_config or {}
        touch(p.candidate_config_hash, kind="proposal_candidate", record_id=p.id, at=p.created_at, src=p.source,
              name=cc.get("name"), entrypoint=cc.get("entrypoint"), settings=cc.get("settings"), status=p.review_status,
              parent=p.baseline_config_hash, by=p.author, ref=g.id)  # ref: the generation (its page)

    q3 = select(ImprovementExperiment).where(ImprovementExperiment.agent_id == agent_id)
    if source:
        q3 = q3.where(ImprovementExperiment.source == source)
    q3 = restrict(q3, auth, ImprovementExperiment.source)  # P4-C: a scoped member's sources (and caps)
    for x in capped("experiments", list(s.scalars(q3.order_by(ImprovementExperiment.created_at.desc()).limit(MAX_RECORDS + 1)))):
        if not xp.visible(s, auth, x):
            continue
        for kind, cfg in (("experiment_baseline", x.baseline_config), ("experiment_candidate", x.candidate_config)):
            cfg = cfg or {}
            touch(cfg.get("config_hash"), kind=kind, record_id=x.id, at=x.created_at, src=x.source, name=cfg.get("name"),
                  entrypoint=cfg.get("entrypoint"), settings=cfg.get("settings"), status=x.status,
                  parent=(x.baseline_config or {}).get("config_hash") if kind == "experiment_candidate" else None)

    if not (auth.get("key_type") == "runner" or auth.get("evaluate_only")):  # release records: never runner keys
        q4 = select(ReleaseProposal).where(ReleaseProposal.agent_id == agent_id)
        if source:
            q4 = q4.where(ReleaseProposal.source == source)
        q4 = restrict(q4, auth, ReleaseProposal.source)  # P4-C: a scoped member's sources (and caps)
        for rp in capped("release_proposals", list(s.scalars(q4.order_by(ReleaseProposal.created_at.desc()).limit(MAX_RECORDS + 1)))):
            if not rel.visible(s, auth, rp):
                continue
            touch(rp.baseline_hash, kind="release_baseline", record_id=rp.id, at=rp.created_at, src=rp.source,
                  name=(rp.baseline_config or {}).get("name"), settings=(rp.baseline_config or {}).get("settings"),
                  status=rp.status)
            touch(rp.candidate_hash, kind="release_candidate", record_id=rp.id, at=rp.created_at, src=rp.source,
                  name=(rp.candidate_config or {}).get("name"), settings=(rp.candidate_config or {}).get("settings"),
                  status=rp.status, parent=rp.baseline_hash, by=rp.created_by)
        q5 = select(ReleasedConfiguration).where(ReleasedConfiguration.agent_id == agent_id)
        if source:
            q5 = q5.where(ReleasedConfiguration.source == source)
        q5 = restrict(q5, auth, ReleasedConfiguration.source)  # P4-C: a scoped member's sources (and caps)
        for rc in capped("released", list(s.scalars(q5.order_by(ReleasedConfiguration.released_at.desc()).limit(MAX_RECORDS + 1)))):
            if not rel.released_visible(s, auth, rc):
                continue
            touch(rc.config_hash, kind="released" if rc.kind == "release" else "rolled_back_to", record_id=rc.id,
                  at=rc.released_at, src=rc.source, name=(rc.config or {}).get("name"),
                  settings=(rc.config or {}).get("settings"), status=rc.kind, parent=rc.previous_config_hash,
                  by=rc.released_by)

    items = sorted(configs.values(), key=lambda c: (c["first_seen"] or "", c["config_hash"]))
    for c in items:
        c["origins"].sort(key=lambda o: (o["at"] or "", o["kind"], o["id"]))
    return {"agent_id": agent_id, "source": source, "items": items, "truncated": truncated,
            "labels": {"settings": "as recorded by the named record; null when no readable record stores them",
                       "parents": "only from recorded relationships (proposal baseline → candidate, previous → "
                                  "released); never inferred",
                       "released": "someone recorded applying this configuration; AgentTrace never deploys"}}
