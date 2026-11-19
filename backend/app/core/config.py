"""Environment-based configuration.

All settings are read from environment variables prefixed with ``AGENTTRACE_`` (or a
``.env`` file at the repository root). Provider URLs are validated against an allow-list so
that a misconfigured or malicious setting cannot point the platform at arbitrary hosts.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]

ALLOWED_PROVIDER_HOSTS = {"127.0.0.1", "localhost", "::1", "host.docker.internal"}
# M1 PR 3: extra provider hosts may only be single-label names (a Compose service such as "ollama"): never a dotted
# domain, an IP address or a URL, so the setting cannot point the platform at an internet host.
_SINGLE_LABEL = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTTRACE_",
        env_file=str(REPO_ROOT / ".env"),
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://agenttrace:agenttrace_local@127.0.0.1:5433/agenttrace"
    test_database_url: str = (
        "postgresql+psycopg://agenttrace:agenttrace_local@127.0.0.1:5433/agenttrace_test"
    )

    # Declared before ollama_base_url, whose validator reads it.
    extra_provider_hosts: list[str] = Field(default_factory=list)
    ollama_base_url: str = "http://127.0.0.1:11434"
    default_model: str = "qwen2.5:7b-instruct"
    llm_timeout_s: float = Field(default=90.0, gt=0, le=600)

    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    corpus_dir: Path = REPO_ROOT / "examples" / "research_agent" / "corpus"
    datasets_dir: Path = REPO_ROOT / "evals" / "datasets"
    results_dir: Path = REPO_ROOT / "evals" / "results"
    cache_dir: Path = REPO_ROOT / ".cache"

    worker_enabled: bool = True
    worker_concurrency: int = Field(default=1, ge=1, le=4)
    worker_poll_interval_s: float = 0.5
    job_lease_s: float = 60.0
    # M1 PR 2. Shutdown: stop claiming, let running jobs finish for this long, then request cooperative cancellation
    # and wait worker_cancel_grace_s more. Jobs still running after that are "hung": their leases are never released
    # for reassignment while the process lives (a separate worker process exits; recovery follows lease expiry).
    worker_shutdown_grace_s: float = Field(default=30.0, ge=0)
    worker_cancel_grace_s: float = Field(default=10.0, ge=0)
    # Optional: request cooperative cancellation of a job running longer than this. None = no limit.
    worker_max_job_runtime_s: float | None = Field(default=None, gt=0)
    # M1 PR 3: optional file the worker heartbeat touches (container health check: file age < job_lease_s / 2).
    worker_heartbeat_file: Path | None = None

    max_preview_chars: int = Field(default=2000, ge=100, le=20000)
    auth_mode: str = Field(default="local", pattern="^(local|token)$")
    log_level: str = "INFO"
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    @field_validator("extra_provider_hosts")
    @classmethod
    def _single_label_hosts(cls, value: list[str]) -> list[str]:
        bad = [h for h in value if not _SINGLE_LABEL.match(h)]
        if bad:
            raise ValueError(f"extra provider hosts must be single-label service names (e.g. 'ollama'), got {bad}")
        return value

    @field_validator("ollama_base_url")
    @classmethod
    def _restrict_provider_url(cls, value: str, info: ValidationInfo) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("provider URL must use http or https")
        allowed = ALLOWED_PROVIDER_HOSTS | set(info.data.get("extra_provider_hosts") or [])
        if parsed.hostname not in allowed:
            raise ValueError(
                f"provider host {parsed.hostname!r} is not allowed; local-only deployment "
                f"accepts {sorted(allowed)}"
            )
        return value.rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
