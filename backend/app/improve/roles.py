"""Model roles of the improvement engine: diagnosis (I1), proposal (I2) and an optional proposal judge (I2).

The roles are logically separate. Each resolves to (provider, model, call settings), so they can use different
models, or later different providers, without changing callers. Only the local Ollama provider exists: traces never
leave the machine by default, and a remote provider will be an explicit, opt-in milestone. The judge role is None
unless ``AGENTTRACE_JUDGE_MODEL`` is set, so deterministic screening never depends on a second model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.core.config import get_settings
from app.llm.provider import LLMProvider
from app.llm.structured import LLMSettings

Role = Literal["diagnosis", "proposal", "judge"]
_CALL = {"diagnosis": LLMSettings(model="", timeout_s=300.0, num_ctx=16384, max_tokens=1600),
         "proposal": LLMSettings(model="", timeout_s=300.0, num_ctx=16384, max_tokens=2000),
         "judge": LLMSettings(model="", timeout_s=240.0, num_ctx=16384, max_tokens=1200)}


@dataclass(frozen=True)
class RoleModel:
    role: Role
    provider_name: str
    model: str
    settings: LLMSettings


def resolve(role: Role) -> RoleModel | None:
    """The model for a role, or None (only possible for the judge: no LLM judge configured)."""
    st = get_settings()
    model = {"diagnosis": st.diagnosis_model or st.default_model, "proposal": st.proposal_model or st.default_model,
             "judge": st.judge_model}[role]
    if not model:
        return None
    base = _CALL[role]
    return RoleModel(role=role, provider_name=st.improve_provider, model=model,
                     settings=LLMSettings(model=model, timeout_s=base.timeout_s, temperature=0.0,
                                          num_ctx=base.num_ctx, max_tokens=base.max_tokens))


def provider_for(rm: RoleModel) -> LLMProvider:
    if rm.provider_name != "ollama":  # pragma: no cover - the settings type admits only "ollama"
        raise ValueError(f"unsupported improvement provider {rm.provider_name!r}")
    from app.execution.runtime import get_provider

    return get_provider()
