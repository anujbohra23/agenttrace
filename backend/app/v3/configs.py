"""Typed configuration models for V3 agents that live outside the V1/V2 execution catalog (installed by code)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel


@dataclass(frozen=True)
class ConfigSpec:
    agent_id: str
    version: str
    model: type[BaseModel]


_SPECS: dict[str, ConfigSpec] = {}


def register(spec: ConfigSpec) -> None:
    _SPECS[spec.agent_id] = spec


def get(agent_id: str) -> ConfigSpec | None:
    return _SPECS.get(agent_id)
