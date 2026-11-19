"""Environment-based configuration.

All settings are read from environment variables prefixed with ``AGENTTRACE_`` (or a
``.env`` file at the repository root). Provider URLs are validated against an allow-list so
that a misconfigured or malicious setting cannot point the platform at arbitrary hosts.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]

ALLOWED_PROVIDER_HOSTS = {"127.0.0.1", "localhost", "::1", "host.docker.internal"}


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

    max_preview_chars: int = Field(default=2000, ge=100, le=20000)
    auth_mode: str = Field(default="local", pattern="^(local|token)$")
    log_level: str = "INFO"
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    @field_validator("ollama_base_url")
    @classmethod
    def _restrict_provider_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("provider URL must use http or https")
        if parsed.hostname not in ALLOWED_PROVIDER_HOSTS:
            raise ValueError(
                f"provider host {parsed.hostname!r} is not allowed; local-only deployment "
                f"accepts {sorted(ALLOWED_PROVIDER_HOSTS)}"
            )
        return value.rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
