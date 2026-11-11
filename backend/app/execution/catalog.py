"""Synchronise the in-code agent registry into the database (agents + versions)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Agent, AgentVersion
from app.execution.agents import get_agent_registry


def sync_agents(session: Session) -> None:
    for agent in get_agent_registry().values():
        session.execute(insert(Agent).values(id=agent.id, name=agent.name, description=agent.description)
                        .on_conflict_do_update(index_elements=["id"],
                                               set_={"name": agent.name, "description": agent.description}))
        exists = session.scalar(select(AgentVersion.id).where(AgentVersion.agent_id == agent.id,
                                                              AgentVersion.version == agent.version))
        if exists is None:
            session.add(AgentVersion(
                agent_id=agent.id, version=agent.version,
                config_schema=agent.config_model.model_json_schema(),
                default_config=agent.config_model().model_dump(mode="json"),
                graph_nodes=agent.graph_nodes,
            ))
