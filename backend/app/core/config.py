"""Environment-based configuration.

All settings are read from environment variables prefixed with ``AGENTTRACE_`` (or a
``.env`` file at the repository root). Provider URLs are validated against an allow-list so
that a misconfigured or malicious setting cannot point the platform at arbitrary hosts.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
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
    # I1/I2 model roles (improvement engine). Each role names a model on the improvement provider; None = the
    # default model (diagnosis, proposal) or no LLM judge (judge: deterministic screening only). Only the local
    # Ollama provider exists; remote OpenAI-compatible providers are a later, opt-in milestone.
    improve_provider: Literal["ollama"] = "ollama"
    diagnosis_model: str | None = None
    proposal_model: str | None = None
    judge_model: str | None = None
    # I3: an experiment's creator may also approve it only when this is set (single-developer machines). Never in
    # oidc mode, whatever this says. Every approval records whether it was a self-approval and on what basis.
    allow_self_approval: bool = False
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
    # ---- S1.4 dedicated deployment ----
    # "dedicated": a customer-facing single-tenant deployment. The API and worker refuse to start on any unsafe
    # development setting (validate_deployment_settings). "development" changes nothing.
    deployment_profile: Literal["development", "dedicated"] = "development"
    database_url_file: Path | None = None  # the full database URL in a file (a Docker secret), instead of the env
    # built-in demo agents (research, refund, finance, retrieval probe) on synthetic data; None = on except in oidc
    demo_agents: bool | None = None
    # request body limit (bytes); None = development default (no limit) or 8 MiB when dedicated
    max_request_bytes: int | None = Field(default=None, ge=65_536, le=67_108_864)
    # per-API-key ingestion quotas (events); None = development default (none) or the dedicated defaults below
    ingest_events_per_minute: int | None = Field(default=None, ge=1)
    ingest_events_per_day: int | None = Field(default=None, ge=1)
    oidc_ca_file: Path | None = None  # extra CA bundle for the identity provider's TLS (private or test CAs)
    # ---- P4-C pilot ----
    # "source": every non-admin member must have sources assigned and sees only those (app.auth.scope). "workspace":
    # unchanged S1 behaviour (a member without sources sees the whole workspace; assigned sources still scope).
    member_isolation: Literal["workspace", "source"] = "workspace"
    # model-dependent features (diagnosis hypotheses, proposal generation, improvement loops). False: refused with
    # 409 model_features_disabled and shown as disabled in the UI; deterministic features are unaffected.
    model_features: bool = True
    # ask the provider for auth_time explicitly (OIDC `claims` request parameter). Some providers (Google: "session
    # age claims") only send auth_time when requested this way; without it re-authenticated actions fail closed.
    oidc_request_auth_time: bool = False

    @model_validator(mode="after")
    def _database_url_from_file(self) -> Settings:
        if self.database_url_file is not None:
            self.database_url = self.database_url_file.read_text().strip()
        return self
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


DEDICATED_MAX_REQUEST_BYTES = 8 * 1024 * 1024
DEDICATED_EVENTS_PER_MINUTE = 6_000
DEDICATED_EVENTS_PER_DAY = 2_000_000
_DEV_DB_PASSWORDS = {"", "agenttrace", "agenttrace_local", "postgres", "password", "changeme", "secret"}


def demo_agents_enabled(s: Settings) -> bool:
    return s.demo_agents if s.demo_agents is not None else s.auth_mode != "oidc"


def effective_max_request_bytes(s: Settings) -> int | None:
    if s.max_request_bytes is not None:
        return s.max_request_bytes
    return DEDICATED_MAX_REQUEST_BYTES if s.deployment_profile == "dedicated" else None


def effective_ingest_quotas(s: Settings) -> tuple[int | None, int | None]:
    dedicated = s.deployment_profile == "dedicated"
    per_min = s.ingest_events_per_minute or (DEDICATED_EVENTS_PER_MINUTE if dedicated else None)
    per_day = s.ingest_events_per_day or (DEDICATED_EVENTS_PER_DAY if dedicated else None)
    return per_min, per_day


def validate_deployment_settings(s: Settings) -> None:
    """S1.4: a ``dedicated`` deployment refuses to start with development settings. Raises RuntimeError naming every
    problem at once. Nothing is checked for the development profile (unchanged behaviour)."""
    if s.deployment_profile != "dedicated":
        return
    problems = []
    if s.auth_mode != "oidc":
        problems.append("AGENTTRACE_AUTH_MODE must be oidc (users sign in; machines use source-bound API keys)")
    if s.oidc_allow_insecure_localhost:
        problems.append("AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST must be false")
    if urlparse(s.public_url or "").scheme != "https":
        problems.append("AGENTTRACE_PUBLIC_URL must be the deployment's https origin")
    if s.oidc_client_secret is not None or s.oidc_client_secret_file is None:
        problems.append("the OIDC client secret must come from AGENTTRACE_OIDC_CLIENT_SECRET_FILE, not the environment")
    if s.database_url_file is None:
        problems.append("the database URL (with its password) must come from AGENTTRACE_DATABASE_URL_FILE")
    db = urlparse(s.database_url.replace("postgresql+psycopg://", "postgresql://", 1))
    if (db.password or "") in _DEV_DB_PASSWORDS or len(db.password or "") < 16:
        problems.append("the database password is a development default or shorter than 16 characters")
    if s.require_source_binding is False:
        problems.append("AGENTTRACE_REQUIRE_SOURCE_BINDING cannot be disabled")
    if demo_agents_enabled(s):
        problems.append("built-in demo agents (synthetic data) cannot be enabled (AGENTTRACE_DEMO_AGENTS)")
    if any(o == "*" or urlparse(o).scheme != "https" for o in s.cors_origins):
        problems.append("AGENTTRACE_CORS_ORIGINS may list https origins only (normally empty: the UI is same-origin)")
    if s.max_request_bytes is not None and s.max_request_bytes > 32 * 1024 * 1024:
        problems.append("AGENTTRACE_MAX_REQUEST_BYTES above 32 MiB is not allowed")
    if problems:
        raise RuntimeError("dedicated deployment refused to start: " + "; ".join(problems))


def source_binding_required(s: Settings) -> bool:
    return s.require_source_binding if s.require_source_binding is not None else s.auth_mode == "oidc"


class ModelFeaturesDisabled(Exception):
    """P4-C: a model-dependent feature was requested while AGENTTRACE_MODEL_FEATURES is false."""

    code = "model_features_disabled"
    message = ("model-dependent features (diagnosis hypotheses, proposal generation, improvement loops) are disabled "
               "in this deployment; no model output is produced or shown. Deterministic results are unaffected.")


def require_model_features(s: Settings | None = None) -> None:
    if not (s or get_settings()).model_features:
        raise ModelFeaturesDisabled()


def oidc_client_secret(s: Settings) -> str:
    if s.oidc_client_secret_file is not None:
        return s.oidc_client_secret_file.read_text().strip()
    return s.oidc_client_secret.get_secret_value() if s.oidc_client_secret else ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
