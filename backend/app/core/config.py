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

from pydantic import Field, SecretStr, ValidationInfo, field_validator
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
    # local: loopback only, no login (development). token: scoped API keys. oidc (S1.1): signed-in users via an
    # OpenID Connect provider (server-side sessions) + scoped API keys for machine clients.
    auth_mode: str = Field(default="local", pattern="^(local|token|oidc)$")
    # ---- S1.1 OIDC (used only when auth_mode == "oidc"; checked by validate_auth_settings) ----
    oidc_issuer: str | None = None  # e.g. https://accounts.example.com (discovery: <issuer>/.well-known/openid-configuration)
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_client_secret_file: Path | None = None  # preferred over the env value (Docker secret)
    oidc_scopes: str = "openid email profile"
    oidc_token_auth_method: str = Field(default="client_secret_basic", pattern="^(client_secret_basic|client_secret_post)$")
    # The browser-facing origin of the UI (its /api proxy serves the callback), e.g. https://agenttrace.example.com
    public_url: str | None = None
    # Only for local testing against a provider on http://localhost / 127.0.0.1. Never set in a deployment.
    oidc_allow_insecure_localhost: bool = False
    session_absolute_ttl_s: int = Field(default=12 * 3600, ge=300, le=7 * 24 * 3600)
    session_idle_ttl_s: int = Field(default=2 * 3600, ge=60, le=24 * 3600)
    session_rotate_after_s: int = Field(default=15 * 60, ge=60, le=24 * 3600)
    login_attempt_ttl_s: int = Field(default=600, ge=60, le=3600)
    # ---- S1.2 source-bound API keys ----
    # None = on in oidc mode, off in local/token development (an unbound legacy key then behaves as before).
    require_source_binding: bool | None = None
    key_default_expiry_days: int = Field(default=90, ge=1, le=3650)
    # ---- S1.3a administration ----
    # creating/rotating API keys, changing roles, re-enabling users and inviting admins need a provider
    # authentication (ID token auth_time) at most this old; never more than 15 minutes
    admin_reauth_window_s: int = Field(default=900, ge=60, le=900)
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


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _https_or_local(url: str | None, allow_local: bool) -> bool:
    if not url:
        return False
    p = urlparse(url)
    return p.scheme == "https" or (allow_local and p.scheme == "http" and p.hostname in _LOCAL_HOSTS)


def validate_auth_settings(s: Settings) -> None:
    """Refuse to start an authenticated deployment that is misconfigured (S1.1). Raises RuntimeError."""
    if s.auth_mode != "oidc":
        return
    problems = []
    if s.oidc_allow_insecure_localhost:
        # the testing exception exists only for a provider and UI both on this machine; never for a real deployment
        for name, url in (("AGENTTRACE_OIDC_ISSUER", s.oidc_issuer), ("AGENTTRACE_PUBLIC_URL", s.public_url)):
            if urlparse(url or "").hostname not in _LOCAL_HOSTS:
                problems.append(f"AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST is only allowed when {name} is a localhost URL")
    if not _https_or_local(s.oidc_issuer, s.oidc_allow_insecure_localhost):
        problems.append("AGENTTRACE_OIDC_ISSUER must be an https URL")
    if not _https_or_local(s.public_url, s.oidc_allow_insecure_localhost):
        problems.append("AGENTTRACE_PUBLIC_URL must be the UI's https origin")
    if not s.oidc_client_id:
        problems.append("AGENTTRACE_OIDC_CLIENT_ID is required")
    if not (s.oidc_client_secret_file or s.oidc_client_secret):
        problems.append("AGENTTRACE_OIDC_CLIENT_SECRET_FILE (or _SECRET) is required")
    if s.session_idle_ttl_s > s.session_absolute_ttl_s:
        problems.append("session idle timeout cannot exceed the absolute lifetime")
    if problems:
        raise RuntimeError("oidc auth mode is misconfigured: " + "; ".join(problems))


def source_binding_required(s: Settings) -> bool:
    return s.require_source_binding if s.require_source_binding is not None else s.auth_mode == "oidc"


def oidc_client_secret(s: Settings) -> str:
    if s.oidc_client_secret_file is not None:
        return s.oidc_client_secret_file.read_text().strip()
    return s.oidc_client_secret.get_secret_value() if s.oidc_client_secret else ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
