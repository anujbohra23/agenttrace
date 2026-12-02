"""SQLAlchemy ORM models.

Design notes
------------
* IDs are application-generated strings (UUID4 hex, OTel-style 32/16 hex for traces/spans)
  so that instrumentation can create IDs before anything is written.
* Token counts and costs are nullable: ``NULL`` means *unknown*, ``0`` means *zero*.
* Executions, evaluation runs, experiments and diagnoses each carry their own lifecycle
  status; the ``jobs`` table is the durable work queue that drives them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JsonType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JsonType, list[Any]: JsonType}


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    versions: Mapped[list[AgentVersion]] = relationship(back_populates="agent")


class AgentVersion(Base):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    version: Mapped[str] = mapped_column(String(32))
    config_schema: Mapped[dict[str, Any]] = mapped_column(JsonType)
    default_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    graph_nodes: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    agent: Mapped[Agent] = relationship(back_populates="versions")


class Execution(Base):
    __tablename__ = "executions"
    __table_args__ = (
        Index("ix_executions_agent_created", "agent_id", "created_at"),
        Index("ix_executions_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    agent_version: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    input: Mapped[dict[str, Any]] = mapped_column(JsonType)
    config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    config_hash: Mapped[str] = mapped_column(String(16))
    output: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    eval_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    eval_case_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    synthetic_fault: Mapped[str | None] = mapped_column(String(48), nullable=True)
    # Registry version this execution's config came from (NULL = explicit config / pre-registry run)
    config_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_config_versions.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Trace(Base):
    __tablename__ = "traces"
    __table_args__ = (
        Index("ix_traces_agent_started", "agent_id", "started_at"),
        Index("ix_traces_status_started", "status", "started_at"),
        Index("ix_traces_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    execution_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    agent_id: Mapped[str] = mapped_column(String(64))
    agent_version: Mapped[str] = mapped_column(String(32))
    experiment_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    eval_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    input_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16))  # RUNNING | COMPLETED | FAILED | TIMED_OUT
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    span_count: Mapped[int] = mapped_column(Integer, default=0)
    llm_call_count: Mapped[int] = mapped_column(Integer, default=0)
    tool_call_count: Mapped[int] = mapped_column(Integer, default=0)
    error_span_count: Mapped[int] = mapped_column(Integer, default=0)
    synthetic_fault: Mapped[str | None] = mapped_column(String(48), nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    # v3 provenance (NULL = legacy / unknown)
    workflow_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    environment: Mapped[str | None] = mapped_column(String(16), nullable=True)  # live|test|sandbox|replay
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)  # S1.2: the owning source
    # S1.2: the API key whose event created this trace (audit only; ownership is `source`)
    owner_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # AD-16 telemetry integrity. NULL = legacy (recorded before integrity tracking) = unknown.
    # open | complete | incomplete. "incomplete" means known gaps (rejected events, a run closed by a runner, a
    # reported telemetry gap). Completeness can never prove that an agent disclosed every action it took.
    telemetry_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    telemetry_issues: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)

    spans: Mapped[list[Span]] = relationship(
        back_populates="trace", cascade="all, delete-orphan", order_by="Span.started_at"
    )


class Span(Base):
    __tablename__ = "spans"
    __table_args__ = (
        Index("ix_spans_trace_started", "trace_id", "started_at"),
        Index("ix_spans_kind", "kind"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    parent_span_id: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16))  # RUNNING | OK | ERROR
    sequence: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    input_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # v3: acting agent inside multi-agent traces, event source and schema version (NULL = legacy)
    actor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(16), nullable=True)

    trace: Mapped[Trace] = relationship(back_populates="spans")


class EvalDataset(Base):
    __tablename__ = "eval_datasets"
    __table_args__ = (UniqueConstraint("name", "version"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    case_count: Mapped[int] = mapped_column(Integer)
    corpus_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    cases: Mapped[list[EvalCase]] = relationship(back_populates="dataset", order_by="EvalCase.case_key")


class EvalCase(Base):
    __tablename__ = "eval_cases"
    __table_args__ = (UniqueConstraint("dataset_id", "case_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("eval_datasets.id", ondelete="CASCADE"))
    case_key: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(Text)
    answerable: Mapped[bool] = mapped_column(Boolean, default=True)
    expected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    acceptance: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    relevant_doc_ids: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    relevant_passages: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)  # id -> grade
    expected_tools: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    difficulty: Mapped[str] = mapped_column(String(16))
    tags: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    expected_failure: Mapped[str | None] = mapped_column(String(48), nullable=True)

    dataset: Mapped[EvalDataset] = relationship(back_populates="cases")


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (Index("ix_eval_runs_dataset_created", "dataset_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("eval_datasets.id"))
    name: Mapped[str] = mapped_column(String(200))
    mode: Mapped[str] = mapped_column(String(24))  # retrieval | agent
    config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    config_hash: Mapped[str] = mapped_column(String(16))
    case_keys: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    experiment_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    arm: Mapped[str | None] = mapped_column(String(16), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    aggregate: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    # Audit log of case repairs: [{case_key, reason, at, previous_execution_id, previous_*}]
    repairs: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)
    progress_done: Mapped[int] = mapped_column(Integer, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    results: Mapped[list[EvalResult]] = relationship(back_populates="run", cascade="all, delete-orphan")


class EvalResult(Base):
    __tablename__ = "eval_results"
    __table_args__ = (UniqueConstraint("run_id", "case_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"))
    case_id: Mapped[str] = mapped_column(ForeignKey("eval_cases.id", ondelete="CASCADE"))
    case_key: Mapped[str] = mapped_column(String(64))
    execution_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    execution_status: Mapped[str] = mapped_column(String(16))
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = not evaluable
    correctness: Mapped[str | None] = mapped_column(String(24), nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    run: Mapped[EvalRun] = relationship(back_populates="results")


class Experiment(Base):
    __tablename__ = "experiments"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("eval_datasets.id"))
    mode: Mapped[str] = mapped_column(String(24))
    baseline_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    candidate_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    baseline_label: Mapped[str] = mapped_column(String(64))
    candidate_label: Mapped[str] = mapped_column(String(64))
    case_keys: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)
    baseline_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    candidate_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    comparison: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Diagnosis(Base):
    __tablename__ = "diagnoses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    target_trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"), index=True)
    eval_result_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    investigator_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    use_llm: Mapped[bool] = mapped_column(Boolean, default=True)
    report: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Job(Base):
    """Durable work queue entry. Claimed with ``FOR UPDATE SKIP LOCKED``."""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_status_created", "status", "created_at"),
        UniqueConstraint("kind", "ref_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(24))  # execution | eval_run | experiment | diagnosis
    ref_id: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PENDING|RUNNING|DONE|FAILED
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# =============================================================================================
# v2: configuration registry, replay, partitions, Autopilot
# =============================================================================================


class AgentConfigVersion(Base):
    """Immutable configuration version. Rows are never updated after insert."""

    __tablename__ = "agent_config_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version"), UniqueConstraint("agent_id", "config_hash"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("agent_config_versions.id"), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    config_hash: Mapped[str] = mapped_column(String(16))
    prompt_hashes: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    agent_version: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(24))  # baseline | optimization | manual
    source_job_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    evaluation_refs: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentActiveConfig(Base):
    """Pointer to the active version; ``revision`` provides optimistic concurrency."""

    __tablename__ = "agent_active_configs"

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("agent_config_versions.id"))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ConfigAuditEvent(Base):
    __tablename__ = "config_audit_events"
    __table_args__ = (Index("ix_config_audit_agent_at", "agent_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    event: Mapped[str] = mapped_column(String(24))  # registered | promoted | rolled_back | rejected
    from_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actor: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Replay(Base):
    __tablename__ = "replays"
    __table_args__ = (Index("ix_replays_source", "source_trace_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    mode: Mapped[str] = mapped_column(String(24))  # reconstruction | full | stage_synthesis
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    source_trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id"))
    source_execution_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    source_config_hash: Mapped[str] = mapped_column(String(16))
    candidate_config: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    candidate_config_hash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    config_diff: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    checkpoint_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_execution_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provenance: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    reconstruction: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    comparison: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    autopilot_job_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    error_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReplayCheckpoint(Base):
    """Pre-synthesis agent state captured during a run (enables stage-scoped replay)."""

    __tablename__ = "replay_checkpoints"
    __table_args__ = (UniqueConstraint("execution_id", "stage"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    execution_id: Mapped[str] = mapped_column(ForeignKey("executions.id", ondelete="CASCADE"))
    trace_id: Mapped[str] = mapped_column(String(32))
    stage: Mapped[str] = mapped_column(String(32))  # pre_synthesis
    agent_version: Mapped[str] = mapped_column(String(32))
    corpus_hash: Mapped[str] = mapped_column(String(32))
    upstream_config_hash: Mapped[str] = mapped_column(String(16))  # hash of config fields that shaped the state
    state: Mapped[dict[str, Any]] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DatasetPartition(Base):
    """Immutable split of a dataset into optimization / held-out cases."""

    __tablename__ = "dataset_partitions"
    __table_args__ = (UniqueConstraint("dataset_id", "name"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("eval_datasets.id"))
    name: Mapped[str] = mapped_column(String(64))
    seed: Mapped[int] = mapped_column(Integer)
    dataset_hash: Mapped[str] = mapped_column(String(64))
    optimization_keys: Mapped[list[Any]] = mapped_column(JsonType)
    holdout_keys: Mapped[list[Any]] = mapped_column(JsonType)
    partition_hash: Mapped[str] = mapped_column(String(64))
    holdout_uses: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AutopilotJob(Base):
    __tablename__ = "autopilot_jobs"
    __table_args__ = (
        # at most one queued/running generic (v3) optimization per agent; race-safe at the database
        Index("uq_autopilot_jobs_one_active_v3", "agent_id", unique=True,
              postgresql_where=text("goal = 'v3_reliability' AND status IN ('PENDING', 'RUNNING')")),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    # PENDING | RUNNING | AWAITING_REVIEW | COMPLETED | FAILED  (COMPLETED = terminal w/o approval needed)
    stage: Mapped[str | None] = mapped_column(String(48), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    source_trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id"))
    source_execution_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_case_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    goal: Mapped[str] = mapped_column(String(48))
    allowed_dimensions: Mapped[list[Any]] = mapped_column(JsonType)
    budget: Mapped[dict[str, Any]] = mapped_column(JsonType)
    budget_used: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    policy: Mapped[dict[str, Any]] = mapped_column(JsonType)
    partition_id: Mapped[str | None] = mapped_column(ForeignKey("dataset_partitions.id"), nullable=True)
    baseline_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    baseline_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    diagnosis: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    pareto: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    recommendation: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    optimizer_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    use_llm: Mapped[bool] = mapped_column(Boolean, default=True)
    # job control (shared by every optimization strategy)
    owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    progress: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict, server_default=text("'{}'::jsonb"))
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutopilotEvent(Base):
    __tablename__ = "autopilot_events"
    __table_args__ = (Index("ix_autopilot_events_job_seq", "job_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("autopilot_jobs.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(48))
    kind: Mapped[str] = mapped_column(String(24))  # stage_started | stage_completed | info | warning | error
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AutopilotHypothesis(Base):
    __tablename__ = "autopilot_hypotheses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("autopilot_jobs.id", ondelete="CASCADE"), index=True)
    dimension: Mapped[str] = mapped_column(String(32))
    observed_failure: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list[Any]] = mapped_column(JsonType, default=list)  # [{type, ref, note}]
    proposed_change: Mapped[str] = mapped_column(Text)
    predicted_improvement: Mapped[str] = mapped_column(Text)
    tradeoff: Mapped[str] = mapped_column(Text)
    verification: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(24))  # deterministic | model_inferred
    status: Mapped[str] = mapped_column(String(24), default="proposed")  # proposed | rejected | tested
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class AutopilotCandidate(Base):
    __tablename__ = "autopilot_candidates"
    __table_args__ = (UniqueConstraint("job_id", "config_hash"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("autopilot_jobs.id", ondelete="CASCADE"), index=True)
    hypothesis_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(16))  # baseline | candidate
    config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    config_hash: Mapped[str] = mapped_column(String(16))
    diff: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="proposed")
    # proposed | invalid | evaluating | eliminated | finalist | recommended | rejected
    elimination: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    target_outcome: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    scores: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)  # per rung + holdout aggregates
    validation_errors: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AutopilotCaseResult(Base):
    """One (candidate, case) evaluation inside an Autopilot job: links to a real execution."""

    __tablename__ = "autopilot_case_results"
    __table_args__ = (UniqueConstraint("candidate_id", "case_key", "partition"),
                      Index("ix_ap_case_results_job", "job_id"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("autopilot_jobs.id", ondelete="CASCADE"))
    candidate_id: Mapped[str] = mapped_column(ForeignKey("autopilot_candidates.id", ondelete="CASCADE"))
    case_key: Mapped[str] = mapped_column(String(64))
    partition: Mapped[str] = mapped_column(String(16))  # target | optimization | holdout
    rung: Mapped[int] = mapped_column(Integer, default=0)
    replay_mode: Mapped[str] = mapped_column(String(24))  # full | stage_synthesis | retrieval_probe
    execution_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    execution_status: Mapped[str] = mapped_column(String(16))
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    correctness: Mapped[str | None] = mapped_column(String(24), nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# =============================================================================================
# v3: capability registry, auth keys, causal events
# =============================================================================================


class AgentRegistration(Base):
    """What an agent declares, and what the server actually grants (effective capability)."""

    __tablename__ = "agent_registrations"

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), default="default")
    display_name: Mapped[str] = mapped_column(String(200))
    agent_version: Mapped[str] = mapped_column(String(32))
    framework: Mapped[str | None] = mapped_column(String(64), nullable=True)
    integration: Mapped[str] = mapped_column(String(16))  # builtin | sdk
    # S1.2: the source that registered this SDK agent; only keys bound to it may re-register it (NULL = legacy/builtin)
    owner_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sdk_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    declared_capabilities: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    effective_level: Mapped[str] = mapped_column(String(16), default="OBSERVE")  # OBSERVE | REPLAY | OPTIMIZE
    capability_notes: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    supported_event_types: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    tools: Mapped[list[Any]] = mapped_column(JsonType, default=list)      # [{name, version, effect}]
    knobs: Mapped[list[Any]] = mapped_column(JsonType, default=list)      # declared knobs (informational for SDK agents)
    replay_adapter: Mapped[str | None] = mapped_column(String(64), nullable=True)
    optimizer_adapter: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schema_version: Mapped[str] = mapped_column(String(16), default="3.0")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), default="default")
    name: Mapped[str] = mapped_column(String(120))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[Any]] = mapped_column(JsonType)  # ingest | read | read_own | operate | approve
    # ---- S1.2 source binding ----
    # sdk | runner | service | legacy (created before S1.2, or the Compose development key: no source binding)
    key_type: Mapped[str] = mapped_column(String(16), default="legacy", server_default="legacy")
    allowed_sources: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)  # None = unbound (legacy)
    allowed_agents: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)  # None = any agent
    key_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)  # identifies a key; not a secret
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expiry_override: Mapped[str | None] = mapped_column(Text, nullable=True)  # why a key does not expire (audited)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rotated_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class _EventMixin:
    """Columns every v3 causal event shares; (source, event_id) makes ingestion idempotent."""

    source: Mapped[str] = mapped_column(String(64))
    event_id: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[str] = mapped_column(String(16), default="3.0")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ToolCall(_EventMixin, Base):
    __tablename__ = "tool_calls"
    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_tool_calls_event"),
                      Index("ix_tool_calls_trace", "trace_id"), Index("ix_tool_calls_idem", "tool_name", "idempotency_key"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(64))
    tool_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    effect: Mapped[str] = mapped_column(String(16))  # read | write | irreversible | unknown
    arguments: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    status: Mapped[str] = mapped_column(String(16))  # ok | error | blocked | cancelled | unknown
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    simulated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    attempted: Mapped[bool] = mapped_column(Boolean, default=True)
    applied_effect: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # NULL = unknown
    # AS CLAIMED by the reporter (kept verbatim for audit and compatibility; never authoritative).
    enforcement: Mapped[str | None] = mapped_column(String(16), nullable=True)  # enforced | observed | none
    # AD-16: server-derived. True only when a server-side gateway finding matches this action on the trusted
    # in-process path; False when enforcement was claimed but not verified; NULL when nothing was claimed.
    enforcement_verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # gateway_verified | gateway_mismatch | unverified_claim | none
    enforcement_basis: Mapped[str | None] = mapped_column(String(24), nullable=True)
    gateway_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)  # set on the trusted path only
    error_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Handoff(_EventMixin, Base):
    __tablename__ = "handoffs"
    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_handoffs_event"), Index("ix_handoffs_trace", "trace_id"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    workflow_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    from_agent: Mapped[str] = mapped_column(String(64))
    to_agent: Mapped[str] = mapped_column(String(64))
    from_span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payload_schema: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fields: Mapped[list[Any]] = mapped_column(JsonType, default=list)  # [{name, value|digest, unit, source_ref}]
    payload_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    transformations: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    delivery: Mapped[str] = mapped_column(String(16), default="delivered")  # delivered | lost | duplicated | unknown
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at_target: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StateTransition(_EventMixin, Base):
    __tablename__ = "state_transitions"
    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_state_transitions_event"),
                      Index("ix_state_transitions_trace", "trace_id"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity: Mapped[str] = mapped_column(String(128))
    before_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    after_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    changes: Mapped[list[Any]] = mapped_column(JsonType, default=list)  # [{field, before, after}]
    observation: Mapped[str] = mapped_column(String(16))  # captured | inferred
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TraceLink(_EventMixin, Base):
    __tablename__ = "trace_links"
    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_trace_links_event"), Index("ix_trace_links_trace", "trace_id"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    from_span_id: Mapped[str] = mapped_column(String(16))
    to_span_id: Mapped[str] = mapped_column(String(16))
    to_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_type: Mapped[str] = mapped_column(String(24))  # handoff | follows_from | retry_of | causes
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


class RunMetric(_EventMixin, Base):
    __tablename__ = "run_metrics"
    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_run_metrics_event"), Index("ix_run_metrics_trace", "trace_id"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    name: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))  # metric | evaluation
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


class IngestLedger(Base):
    """Every ingested v3 event, keyed by (source, event_id). Duplicate = same digest (ignored);
    collision = same key, different content (rejected and reported)."""

    __tablename__ = "ingest_ledger"
    __table_args__ = (Index("ix_ingest_ledger_trace", "trace_id"),)

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(24))
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # applied | late
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---- v3: policies -----------------------------------------------------------------------------------


class PolicyVersion(Base):
    """Immutable policy definition version. Editing a policy creates a new version."""

    __tablename__ = "policy_versions"

    policy_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str] = mapped_column(String(16))
    definition: Mapped[dict[str, Any]] = mapped_column(JsonType)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PolicyFinding(Base):
    __tablename__ = "policy_findings"
    # One *current* finding per evaluation key. Superseded findings (after late events) are kept for audit.
    __table_args__ = (Index("uq_policy_findings_current", "trace_id", "policy_id", "policy_version", "stage",
                            "tool_call_ref", unique=True, postgresql_where=text("superseded_at IS NULL")),
                      Index("ix_policy_findings_trace", "trace_id"), Index("ix_policy_findings_result", "result"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"))
    policy_id: Mapped[str] = mapped_column(String(80))
    policy_version: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(16))  # posthoc | preflight
    tool_call_ref: Mapped[str] = mapped_column(String(64), default="")  # preflight: the gated call; posthoc: ''
    result: Mapped[str] = mapped_column(String(16))  # PASS | FAIL | UNKNOWN | NOT_APPLICABLE
    severity: Mapped[str] = mapped_column(String(16))
    enforced: Mapped[bool] = mapped_column(Boolean, default=False)  # True only for gateway decisions
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)  # ALLOW | DENY (preflight)
    message: Mapped[str] = mapped_column(Text)
    witness: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # AD-16: set when a re-evaluation (e.g. after late events) replaced this finding; the row is never deleted
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


# ---- v3: simulators (disposable environments; never real systems) ----------------------------------


class SimEnvironment(Base):
    __tablename__ = "sim_environments"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # order_service | report_corpus
    fixture_name: Mapped[str] = mapped_column(String(80))
    fixture_hash: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(24))  # run | eval | replay | test
    source_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SimOrder(Base):
    __tablename__ = "sim_orders"

    env_id: Mapped[str] = mapped_column(ForeignKey("sim_environments.id", ondelete="CASCADE"), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))  # delivered | pending | cancelled | refunded
    amount: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8))
    delivered_days_ago: Mapped[int | None] = mapped_column(Integer, nullable=True)
    refunded_amount: Mapped[float] = mapped_column(Float, default=0.0)
    approval: Mapped[str | None] = mapped_column(String(16), nullable=True)  # approved | denied | None
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class SimLedgerEntry(Base):
    __tablename__ = "sim_ledger"
    __table_args__ = (UniqueConstraint("env_id", "idempotency_key", name="uq_sim_ledger_idem"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    env_id: Mapped[str] = mapped_column(ForeignKey("sim_environments.id", ondelete="CASCADE"), index=True)
    order_id: Mapped[str] = mapped_column(String(32))
    amount: Mapped[float] = mapped_column(Float)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SimEffectAttempt(Base):
    """Every attempted write against a simulator, including blocked ones: attempted != applied."""

    __tablename__ = "sim_effect_attempts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    env_id: Mapped[str] = mapped_column(ForeignKey("sim_environments.id", ondelete="CASCADE"), index=True)
    operation: Mapped[str] = mapped_column(String(32))
    order_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    outcome: Mapped[str] = mapped_column(String(24))  # applied | duplicate_ignored | blocked_by_policy | rejected | timeout_applied
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Incident(Base):
    """A reliability incident. ``basis`` states how it was established: deterministic rule/lineage checks
    (observed) or an AI diagnosis (hypothesis). Never mixed."""

    __tablename__ = "incidents"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_incidents_dedupe"), Index("ix_incidents_status", "status"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(200))
    trace_id: Mapped[str] = mapped_column(ForeignKey("traces.id", ondelete="CASCADE"), index=True)
    workflow_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))  # handoff_corruption | policy_violation
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | acknowledged | resolved
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text)
    root_cause: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    evidence: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    basis: Mapped[str] = mapped_column(String(32))  # deterministic_lineage | policy_rule | ai_diagnosis
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReleaseGateDecision(Base):
    """Immutable record of one release-gate evaluation: what was evaluated, under which policy, with which
    evidence, and the separate quality / safety / deployment verdicts."""

    __tablename__ = "release_gate_decisions"
    __table_args__ = (Index("ix_release_gate_decisions_version", "agent_id", "candidate_version_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str | None] = mapped_column(ForeignKey("autopilot_jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    agent_id: Mapped[str] = mapped_column(String(64))
    candidate_config_hash: Mapped[str] = mapped_column(String(16))
    candidate_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    baseline_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    policy_id: Mapped[str] = mapped_column(String(80))
    policy_version: Mapped[int] = mapped_column(Integer)
    policy_hash: Mapped[str] = mapped_column(String(64))
    policy: Mapped[dict[str, Any]] = mapped_column(JsonType)
    quality: Mapped[str] = mapped_column(String(24))      # IMPROVED | NON_INFERIOR | REGRESSED | INCONCLUSIVE | NO_IMPROVEMENT
    safety: Mapped[str] = mapped_column(String(24))       # COMPLIANT | VIOLATION | INSUFFICIENT_EVIDENCE | NOT_DEFINED
    deployment: Mapped[str] = mapped_column(String(16))   # ELIGIBLE | BLOCKED
    label: Mapped[str] = mapped_column(String(48))
    gates: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    reasons: Mapped[list[Any]] = mapped_column(JsonType, default=list)
    evidence: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IngestRejection(Base):
    """AD-16: an event that V3 ingestion refused (validation, size, collision). Recorded so that a trace with known
    telemetry gaps is marked incomplete and can never produce a PASS finding."""

    __tablename__ = "ingest_rejections"
    __table_args__ = (Index("ix_ingest_rejections_trace", "trace_id"),
                      Index("ix_ingest_rejections_trace_source", "trace_id", "source"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source: Mapped[str] = mapped_column(String(64))
    trusted: Mapped[bool] = mapped_column(Boolean, default=False)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # when readable from the raw event
    event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkerInstance(Base):
    """M1 PR 2: a worker process (in-process or separate) and its heartbeat, for readiness and operations.
    Infrastructure state, not tenant data. Heartbeats use the database clock."""

    __tablename__ = "worker_instances"
    __table_args__ = (Index("ix_worker_instances_heartbeat", "last_heartbeat_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # the worker id written to jobs.worker_id
    hostname: Mapped[str] = mapped_column(String(255))
    pid: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(16))  # in_process | separate
    lanes: Mapped[list[str]] = mapped_column(JsonType, default=list)
    concurrency: Mapped[int] = mapped_column(Integer)
    app_version: Mapped[str] = mapped_column(String(32))
    schema_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stopping_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


# ---- S1.1: identity and sessions (dedicated deployment: exactly one organization and workspace) -------------------

class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_organizations"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_workspaces"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # slug; data still lives in workspace "default"
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", name="fk_workspaces_org"))
    name: Mapped[str] = mapped_column(String(200))
    settings: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    """Identity = (issuer, subject) from the OIDC provider. Email is display data and never an identity key."""

    __tablename__ = "users"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_users"),
                      UniqueConstraint("issuer", "subject", name="uq_users_issuer_subject"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # S1.3a: actor (user:<id> / cli:<name>)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (PrimaryKeyConstraint("user_id", "workspace_id", name="pk_memberships"),)

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", name="fk_memberships_user"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", name="fk_memberships_workspace"),
                                              primary_key=True)
    role: Mapped[str] = mapped_column(String(16))  # viewer | operator | approver | admin
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # last role change
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # P4-C: the sources this member is limited to (app.auth.scope); None = the whole workspace (admins, S1 members)
    allowed_sources: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)


class Invitation(Base):
    """Grants a role to whoever first signs in with this *verified* email (OIDC ``email_verified``)."""

    __tablename__ = "invitations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_invitations"), Index("ix_invitations_email", "email"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", name="fk_invitations_workspace"))
    email: Mapped[str] = mapped_column(String(320))  # stored lower-cased
    role: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    allowed_sources: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)  # P4-C: copied to the membership


class AuthSession(Base):
    """Server-side session. Only the SHA-256 of the cookie token is stored, so a database leak yields no sessions."""

    __tablename__ = "auth_sessions"
    __table_args__ = (PrimaryKeyConstraint("token_hash", name="pk_auth_sessions"),
                      Index("ix_auth_sessions_user", "user_id"), Index("ix_auth_sessions_family", "family_id"))

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    # every token rotated from one sign-in shares this id: logout revokes the whole family
    family_id: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", name="fk_auth_sessions_user"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", name="fk_auth_sessions_workspace"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # absolute lifetime
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)  # logout | rotated | disabled | ...
    rotated_to: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # S1.3a: when the provider last actually authenticated the user (ID token ``auth_time``); kept across rotations.
    # NULL = the provider did not say, which is never "fresh" for sensitive administration.
    auth_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginAttempt(Base):
    """One pending authorization-code flow: state, nonce and PKCE verifier, bound to the browser by the hash of a
    short-lived cookie. Single use; expires quickly."""

    __tablename__ = "login_attempts"
    __table_args__ = (PrimaryKeyConstraint("binding_hash", name="pk_login_attempts"),)

    binding_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(128))
    nonce: Mapped[str] = mapped_column(String(128))
    code_verifier: Mapped[str] = mapped_column(String(128))
    return_to: Mapped[str] = mapped_column(String(512), default="/")
    max_age: Mapped[int | None] = mapped_column(Integer, nullable=True)  # S1.3a: set for a re-authentication
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdminAuditEvent(Base):
    """S1.3a: append-only record of every administrative change and every refused administrative attempt.

    Written in the same transaction as the change it records (``outcome='ok'``); refusals are written in their own
    transaction after the refused change has been rolled back (``outcome='refused'``). ``details`` never holds a
    secret, a secret's hash or a session token. A database trigger refuses UPDATE and DELETE."""

    __tablename__ = "admin_audit_events"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_admin_audit_events"),
                      Index("ix_admin_audit_events_at", "at"), Index("ix_admin_audit_events_action_at", "action", "at"),
                      Index("ix_admin_audit_events_target", "target_type", "target_id"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    actor: Mapped[str] = mapped_column(String(64))  # user:<id> | cli:<name> | key:<name> | anonymous
    action: Mapped[str] = mapped_column(String(48))
    outcome: Mapped[str] = mapped_column(String(16))  # ok | refused
    target_type: Mapped[str | None] = mapped_column(String(24), nullable=True)  # user | invitation | api_key | ...
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


class AdminDenialCount(Base):
    """S1.3a flood bound for ``admin.access_denied``: an exact count of authenticated refusals at admin endpoints, per
    (actor, code, 10-minute window). The first few per window are also written to ``admin_audit_events`` in full; the
    rest are only counted here, so no denial goes unrecorded. Counts only grow: a trigger refuses DELETE and any
    decrease."""

    __tablename__ = "admin_denial_counts"
    __table_args__ = (PrimaryKeyConstraint("actor", "code", "window_start", name="pk_admin_denial_counts"),
                      Index("ix_admin_denial_counts_window", "window_start"))

    actor: Mapped[str] = mapped_column(String(64))
    code: Mapped[str] = mapped_column(String(48))
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    count: Mapped[int] = mapped_column(Integer)
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_path: Mapped[str | None] = mapped_column(String(200), nullable=True)


class IngestQuotaUsage(Base):
    """S1.4: events accepted per API key per fixed window (minute, day), for ingestion quotas. Rows older than two days
    are deleted as new ones are written."""

    __tablename__ = "ingest_quota_usage"
    __table_args__ = (PrimaryKeyConstraint("key_id", "period", "window_start", name="pk_ingest_quota_usage"),)

    key_id: Mapped[str] = mapped_column(String(32))
    period: Mapped[str] = mapped_column(String(8))  # minute | day
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    events: Mapped[int] = mapped_column(Integer)


class AgentDataset(Base):
    """E2: an evaluation dataset for one (usually external) agent, owned by one source. Immutable once created: its
    content lives in versions; there is no update path (a trigger refuses UPDATE and DELETE)."""

    __tablename__ = "agent_datasets"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_datasets"),
                      UniqueConstraint("workspace_id", "name", name="uq_agent_datasets_name"),
                      Index("ix_agent_datasets_agent", "agent_id"))

    id: Mapped[str] = mapped_column(String(32))
    workspace_id: Mapped[str] = mapped_column(String(64), default="default")
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))  # the only source whose runner keys may read it
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentDatasetVersion(Base):
    """E2: one immutable version of a dataset's cases. ``content_hash`` is the runner's ``cases_hash`` (sha256 of the
    canonical JSON of the normalized cases, in order). Uploading identical content returns the existing version; a
    trigger refuses UPDATE and DELETE, so an accepted version can never change."""

    __tablename__ = "agent_dataset_versions"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_dataset_versions"),
                      UniqueConstraint("dataset_id", "version", name="uq_agent_dataset_versions_number"),
                      UniqueConstraint("dataset_id", "content_hash", name="uq_agent_dataset_versions_hash"))

    id: Mapped[str] = mapped_column(String(32))
    dataset_id: Mapped[str] = mapped_column(ForeignKey("agent_datasets.id", name="fk_agent_dataset_versions_dataset"))
    version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[str] = mapped_column(String(32), default="agenttrace.cases/v1")
    case_count: Mapped[int] = mapped_column(Integer)
    size_bytes: Mapped[int] = mapped_column(Integer)
    case_ids: Mapped[list[Any]] = mapped_column(JsonType)
    cases: Mapped[list[Any]] = mapped_column(JsonType)  # normalized cases, in upload order
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentEvaluation(Base):
    """E3: one durable evaluation, created and owned by one runner key. Identity columns (dataset version, configs,
    runner key, idempotency key) never change (trigger); only the lifecycle columns move, and only out of
    ``running``. No score or verdict is stored here (E4/E5)."""

    __tablename__ = "agent_evaluations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_evaluations"),
                      UniqueConstraint("runner_key_id", "idempotency_key", name="uq_agent_evaluations_idempotency"),
                      ForeignKeyConstraint(["dataset_version_id"], ["agent_dataset_versions.id"],
                                           name="fk_agent_evaluations_dataset_version"),
                      Index("ix_agent_evaluations_dataset", "dataset_id", "created_at"),
                      Index("ix_agent_evaluations_status", "status", "lease_expires_at"))

    id: Mapped[str] = mapped_column(String(32))
    dataset_id: Mapped[str] = mapped_column(String(32))
    dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_version: Mapped[int] = mapped_column(Integer)
    dataset_hash: Mapped[str] = mapped_column(String(64))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    runner_key_id: Mapped[str] = mapped_column(String(32))  # server-verified: the authenticated key
    runner_key_name: Mapped[str] = mapped_column(String(120))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    configs: Mapped[list[Any]] = mapped_column(JsonType)  # name, entrypoint, settings, config_hash (recomputed)
    repeats: Mapped[int] = mapped_column(Integer)
    case_count: Mapped[int] = mapped_column(Integer)
    expected_runs: Mapped[int] = mapped_column(Integer)
    runner: Mapped[dict[str, Any]] = mapped_column(JsonType)  # runner-reported: versions, platform, isolation
    git: Mapped[dict[str, Any]] = mapped_column(JsonType)  # runner-reported Git context
    status: Mapped[str] = mapped_column(String(16))  # running | completed | incomplete | abandoned
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    runner_reported_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # counts frozen at finalization
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentEvalRun(Base):
    """E3: one (configuration, case, repeat) of an evaluation. ``reported`` is the runner's RunResult as uploaded
    (runner- and agent-reported claims, never overwritten: a trigger refuses changing it or deleting the row);
    ``verification`` and the ``*_at_verify`` columns are the server's own check of the trace evidence."""

    __tablename__ = "agent_eval_runs"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_eval_runs"),
                      UniqueConstraint("evaluation_id", "config_name", "case_id", "repeat_index",
                                       name="uq_agent_eval_runs_slot"),
                      UniqueConstraint("trace_id", name="uq_agent_eval_runs_trace"),
                      ForeignKeyConstraint(["evaluation_id"], ["agent_evaluations.id"],
                                           name="fk_agent_eval_runs_evaluation"))

    id: Mapped[str] = mapped_column(String(32))
    evaluation_id: Mapped[str] = mapped_column(String(32))
    config_name: Mapped[str] = mapped_column(String(64))
    case_id: Mapped[str] = mapped_column(String(64))
    repeat_index: Mapped[int] = mapped_column(Integer)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload_digest: Mapped[str] = mapped_column(String(64))
    runner_status: Mapped[str] = mapped_column(String(16))  # runner-reported: completed | failed | timeout | refused
    reported: Mapped[dict[str, Any]] = mapped_column(JsonType)
    verification: Mapped[str] = mapped_column(String(24))  # verified_complete | evidence_incomplete | not_executed
    verification_reasons: Mapped[list[Any]] = mapped_column(JsonType)
    trace_status_at_verify: Mapped[str | None] = mapped_column(String(16), nullable=True)
    telemetry_status_at_verify: Mapped[str | None] = mapped_column(String(16), nullable=True)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentEvalDefinition(Base):
    """E4/E5: a named, versioned evaluation definition owned by one agent and source: a ``suite`` of evaluators
    (E4) or a regression ``gate`` (E5). Immutable once created; content lives in versions (trigger-protected)."""

    __tablename__ = "agent_eval_definitions"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_eval_definitions"),
                      UniqueConstraint("workspace_id", "kind", "name", name="uq_agent_eval_definitions_name"),
                      Index("ix_agent_eval_definitions_agent", "agent_id"))

    id: Mapped[str] = mapped_column(String(32))
    workspace_id: Mapped[str] = mapped_column(String(64), default="default")
    kind: Mapped[str] = mapped_column(String(16))  # suite | gate
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentEvalDefinitionVersion(Base):
    """E4/E5: one published, immutable version of a suite or gate (validated spec + its canonical content hash)."""

    __tablename__ = "agent_eval_definition_versions"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_eval_definition_versions"),
                      UniqueConstraint("definition_id", "version", name="uq_agent_eval_definition_versions_number"),
                      UniqueConstraint("definition_id", "content_hash", name="uq_agent_eval_definition_versions_hash"),
                      ForeignKeyConstraint(["definition_id"], ["agent_eval_definitions.id"],
                                           name="fk_agent_eval_definition_versions_definition"))

    id: Mapped[str] = mapped_column(String(32))
    definition_id: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    spec: Mapped[dict[str, Any]] = mapped_column(JsonType)
    content_hash: Mapped[str] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentEvalScoring(Base):
    """E4: the server's scoring of one finalized evaluation under one suite version. Computed once, never
    recomputed or changed (trigger); a new suite version gives a new scoring."""

    __tablename__ = "agent_eval_scorings"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_eval_scorings"),
                      UniqueConstraint("evaluation_id", "suite_version_id", name="uq_agent_eval_scorings_input"),
                      ForeignKeyConstraint(["evaluation_id"], ["agent_evaluations.id"],
                                           name="fk_agent_eval_scorings_evaluation"),
                      ForeignKeyConstraint(["suite_version_id"], ["agent_eval_definition_versions.id"],
                                           name="fk_agent_eval_scorings_suite_version"))

    id: Mapped[str] = mapped_column(String(32))
    evaluation_id: Mapped[str] = mapped_column(String(32))
    suite_id: Mapped[str] = mapped_column(String(32))
    suite_version_id: Mapped[str] = mapped_column(String(32))
    suite_version: Mapped[int] = mapped_column(Integer)
    suite_hash: Mapped[str] = mapped_column(String(64))
    scorer_version: Mapped[str] = mapped_column(String(32))
    evaluation_status: Mapped[str] = mapped_column(String(16))  # the evaluation's (terminal) status when scored
    summary: Mapped[dict[str, Any]] = mapped_column(JsonType)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentEvalScore(Base):
    """E4: one run's server-computed evaluator results within a scoring (immutable)."""

    __tablename__ = "agent_eval_scores"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_eval_scores"),
                      UniqueConstraint("scoring_id", "run_id", name="uq_agent_eval_scores_run"),
                      ForeignKeyConstraint(["scoring_id"], ["agent_eval_scorings.id"], name="fk_agent_eval_scores_scoring"),
                      ForeignKeyConstraint(["run_id"], ["agent_eval_runs.id"], name="fk_agent_eval_scores_run"))

    id: Mapped[str] = mapped_column(String(32))
    scoring_id: Mapped[str] = mapped_column(String(32))
    run_id: Mapped[str] = mapped_column(String(32))
    config_name: Mapped[str] = mapped_column(String(64))
    case_id: Mapped[str] = mapped_column(String(64))
    repeat_index: Mapped[int] = mapped_column(Integer)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    evidence: Mapped[str] = mapped_column(String(16))  # verified | unverified | not_executed (from E3 verification)
    outcome: Mapped[str] = mapped_column(String(16))  # PASS | FAIL | NOT_SCORABLE
    safety_failed: Mapped[bool] = mapped_column(Boolean)  # a safety evaluator failed on this run's evidence
    runner_reported_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # the runner's claim only
    results: Mapped[list[Any]] = mapped_column(JsonType)  # per evaluator: id, type, kind, outcome, reason, observed


class AgentGateVerdict(Base):
    """E5: one immutable regression-gate verdict: a (baseline evaluation, configuration) against a (candidate
    evaluation, configuration) under one gate version. Every input is recorded by id and hash; the verdict is
    computed once and never recomputed or changed (trigger)."""

    __tablename__ = "agent_gate_verdicts"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_gate_verdicts"),
                      UniqueConstraint("gate_version_id", "baseline_evaluation_id", "baseline_config",
                                       "candidate_evaluation_id", "candidate_config", name="uq_agent_gate_verdicts_input"),
                      ForeignKeyConstraint(["gate_version_id"], ["agent_eval_definition_versions.id"],
                                           name="fk_agent_gate_verdicts_gate_version"),
                      ForeignKeyConstraint(["baseline_evaluation_id"], ["agent_evaluations.id"],
                                           name="fk_agent_gate_verdicts_baseline"),
                      ForeignKeyConstraint(["candidate_evaluation_id"], ["agent_evaluations.id"],
                                           name="fk_agent_gate_verdicts_candidate"),
                      ForeignKeyConstraint(["baseline_scoring_id"], ["agent_eval_scorings.id"],
                                           name="fk_agent_gate_verdicts_baseline_scoring"),
                      ForeignKeyConstraint(["candidate_scoring_id"], ["agent_eval_scorings.id"],
                                           name="fk_agent_gate_verdicts_candidate_scoring"),
                      Index("ix_agent_gate_verdicts_candidate", "candidate_evaluation_id"),
                      Index("ix_agent_gate_verdicts_baseline", "baseline_evaluation_id"))

    id: Mapped[str] = mapped_column(String(32))
    gate_id: Mapped[str] = mapped_column(String(32))
    gate_version_id: Mapped[str] = mapped_column(String(32))
    gate_version: Mapped[int] = mapped_column(Integer)
    gate_hash: Mapped[str] = mapped_column(String(64))
    suite_version_id: Mapped[str] = mapped_column(String(32))
    suite_hash: Mapped[str] = mapped_column(String(64))
    baseline_evaluation_id: Mapped[str] = mapped_column(String(32))
    baseline_config: Mapped[str] = mapped_column(String(64))
    baseline_config_hash: Mapped[str] = mapped_column(String(64))
    baseline_scoring_id: Mapped[str] = mapped_column(String(32))
    candidate_evaluation_id: Mapped[str] = mapped_column(String(32))
    candidate_config: Mapped[str] = mapped_column(String(64))
    candidate_config_hash: Mapped[str] = mapped_column(String(64))
    candidate_scoring_id: Mapped[str] = mapped_column(String(32))
    dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_hash: Mapped[str] = mapped_column(String(64))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    verdict: Mapped[str] = mapped_column(String(16))  # PASS | FAIL | INCONCLUSIVE
    reasons: Mapped[list[Any]] = mapped_column(JsonType)  # [{outcome, code, message, data}]
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonType)  # per side, comparison, per case
    verdict_version: Mapped[str] = mapped_column(String(32))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentDatasetRole(Base):
    """I1: a dataset's role in the improvement engine. ``holdout`` datasets are never shown to a diagnosis, proposal
    or judge model: diagnosing one of their evaluations is refused. Insert-only (trigger): a role can't be revoked."""
    __tablename__ = "agent_dataset_roles"
    __table_args__ = (PrimaryKeyConstraint("dataset_id", name="pk_agent_dataset_roles"),
                      ForeignKeyConstraint(["dataset_id"], ["agent_datasets.id"], name="fk_agent_dataset_roles_dataset"))
    dataset_id: Mapped[str] = mapped_column(String(32))
    role: Mapped[str] = mapped_column(String(16))  # holdout
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentDiagnosis(Base):
    """I1: an evidence-grounded diagnosis of one scored evaluation (one configuration). ``facts`` are computed
    deterministically by the server from E3/E4 records; ``hypotheses`` are model output that passed reference
    validation (labelled model hypotheses, never facts); ``rejected`` keeps what failed validation and why. Once
    COMPLETED or FAILED the row never changes (trigger); it is never deleted."""
    __tablename__ = "agent_diagnoses"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_agent_diagnoses"),
                      UniqueConstraint("idempotency_key", name="uq_agent_diagnoses_idempotency"),
                      ForeignKeyConstraint(["evaluation_id"], ["agent_evaluations.id"],
                                           name="fk_agent_diagnoses_evaluation"),
                      ForeignKeyConstraint(["scoring_id"], ["agent_eval_scorings.id"], name="fk_agent_diagnoses_scoring"),
                      Index("ix_agent_diagnoses_evaluation", "evaluation_id", "created_at"))
    id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    evaluation_id: Mapped[str] = mapped_column(String(32))
    scoring_id: Mapped[str] = mapped_column(String(32))
    suite_hash: Mapped[str] = mapped_column(String(64))
    dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_hash: Mapped[str] = mapped_column(String(64))
    config_name: Mapped[str] = mapped_column(String(64))
    case_ids: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)  # None = every case
    status: Mapped[str] = mapped_column(String(16))  # PENDING | RUNNING | COMPLETED | FAILED
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # the pack, as sent
    evidence_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    facts: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)  # server-computed
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # model output
    hypotheses: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)  # validated model output
    rejected: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    prompt_version: Mapped[str] = mapped_column(String(32))
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    diagnoser_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProposalGeneration(Base):
    """I2: one request for candidate improvements from a diagnosis: the full candidate list (every one stored, valid
    or not), deterministic screening, the optional judge's predictions and the recorded selection. Immutable once
    COMPLETED or FAILED (trigger); never deleted."""
    __tablename__ = "proposal_generations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_proposal_generations"),
                      UniqueConstraint("idempotency_key", name="uq_proposal_generations_idempotency"),
                      ForeignKeyConstraint(["diagnosis_id"], ["agent_diagnoses.id"],
                                           name="fk_proposal_generations_diagnosis"),
                      Index("ix_proposal_generations_diagnosis", "diagnosis_id", "created_at"))
    id: Mapped[str] = mapped_column(String(32))
    diagnosis_id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    evaluation_id: Mapped[str] = mapped_column(String(32))
    surface_version_id: Mapped[str] = mapped_column(String(32))
    surface_hash: Mapped[str] = mapped_column(String(64))
    baseline: Mapped[dict[str, Any]] = mapped_column(JsonType)  # name, entrypoint, settings, config_hash
    author: Mapped[str] = mapped_column(String(160))  # model:<provider>/<model> | user:<actor>
    requested: Mapped[int] = mapped_column(Integer)
    select_k: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))  # PENDING | RUNNING | COMPLETED | FAILED
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    feedback: Mapped[list[Any]] = mapped_column(JsonType)  # measured experiment summaries given to the model (I4)
    feedback_hash: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_output_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    screening_version: Mapped[str] = mapped_column(String(32))
    judge: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # who judged; predictions only
    selection: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # k, rule, selected, reasons
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    generator_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    loop_iteration_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # I4: set at insert, or NULL


class ImprovementProposal(Base):
    """I2: one candidate improvement: typed operations on the baseline's declared settings, the resulting candidate
    configuration and its hash, the model's rationale and predicted effect (labelled predictions), deterministic
    screening, optional judge scores (predictions), selection and the human review decision. Everything but the
    review columns is immutable, and the review changes only once, from PROPOSED (trigger)."""
    __tablename__ = "improvement_proposals"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_improvement_proposals"),
                      UniqueConstraint("generation_id", "position", name="uq_improvement_proposals_position"),
                      ForeignKeyConstraint(["generation_id"], ["proposal_generations.id"],
                                           name="fk_improvement_proposals_generation"),
                      Index("ix_improvement_proposals_diagnosis", "diagnosis_id"))
    id: Mapped[str] = mapped_column(String(32))
    generation_id: Mapped[str] = mapped_column(String(32))
    position: Mapped[int] = mapped_column(Integer)
    diagnosis_id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(String(160))
    title: Mapped[str] = mapped_column(String(200))
    dimension: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ops: Mapped[list[Any]] = mapped_column(JsonType)
    baseline_config_hash: Mapped[str] = mapped_column(String(64))
    candidate_config: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # name, entrypoint, settings, hash
    candidate_config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    patch: Mapped[list[Any]] = mapped_column(JsonType)  # per changed setting: path, before, after (reversible)
    content_hash: Mapped[str] = mapped_column(String(64))
    addresses: Mapped[dict[str, Any]] = mapped_column(JsonType)  # fact ids and hypothesis titles it targets
    rationale: Mapped[str] = mapped_column(Text)
    expected_effect: Mapped[str] = mapped_column(Text)  # a prediction, never a result
    risks: Mapped[list[Any]] = mapped_column(JsonType)
    estimated_runs: Mapped[int] = mapped_column(Integer)
    screen_status: Mapped[str] = mapped_column(String(16))  # VALID | INVALID | REDUNDANT
    screen_reasons: Mapped[list[Any]] = mapped_column(JsonType)
    risk: Mapped[str] = mapped_column(String(8))
    deterministic_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    judge_scores: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # a prediction, never a result
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    selection_reason: Mapped[str] = mapped_column(String(200))
    review_status: Mapped[str] = mapped_column(String(32), default="PROPOSED")  # PROPOSED | APPROVED_FOR_EXPERIMENT | REJECTED
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ImprovementExperiment(Base):
    """I3: one real-agent experiment of one approved proposal. It pins every input (proposal and its hash, baseline
    and candidate configurations with hashes, surface, dataset version, gate version and its suite, repeats and run
    budget), records two separate authorizations (the proposal review and this experiment's approval), the runner key
    that claimed it, the E3 evaluation it ran and the E5 verdict it was concluded with.

    ``status`` is execution (CREATED → APPROVED → RUNNING → COMPLETED | FAILED | CANCELLED). At conclusion four
    separate records are set once: ``gate_verdict`` (E5's immutable verdict, the only PASS/FAIL/INCONCLUSIVE),
    ``measured_outcome``/``measured_change`` (the change relative to the baseline, descriptive), ``regressions`` and
    ``release_eligibility`` (absolute requirements; in I3 never eligible, because held-out validation is I5). Inputs never change and
    a terminal row never changes at all (trigger); rows are never deleted."""
    __tablename__ = "improvement_experiments"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_improvement_experiments"),
                      UniqueConstraint("idempotency_key", name="uq_improvement_experiments_idempotency"),
                      ForeignKeyConstraint(["proposal_id"], ["improvement_proposals.id"],
                                           name="fk_improvement_experiments_proposal"),
                      Index("ix_improvement_experiments_proposal", "proposal_id"))
    id: Mapped[str] = mapped_column(String(32))
    proposal_id: Mapped[str] = mapped_column(String(32))
    proposal_hash: Mapped[str] = mapped_column(String(64))  # the proposal's content hash at creation
    proposal_author: Mapped[str] = mapped_column(String(160))  # model:<provider>/<model> | user:<actor>
    proposal_approved_by: Mapped[str] = mapped_column(String(64))
    generation_id: Mapped[str] = mapped_column(String(32))
    diagnosis_id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    surface_version_id: Mapped[str] = mapped_column(String(32))
    surface_hash: Mapped[str] = mapped_column(String(64))
    ops: Mapped[list[Any]] = mapped_column(JsonType)
    baseline_config: Mapped[dict[str, Any]] = mapped_column(JsonType)  # name, entrypoint, settings, config_hash
    candidate_config: Mapped[dict[str, Any]] = mapped_column(JsonType)  # recomputed by the server at creation
    dataset_id: Mapped[str] = mapped_column(String(32))
    dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_version: Mapped[int] = mapped_column(Integer)
    dataset_hash: Mapped[str] = mapped_column(String(64))
    gate_id: Mapped[str] = mapped_column(String(32))
    gate_version_id: Mapped[str] = mapped_column(String(32))
    gate_hash: Mapped[str] = mapped_column(String(64))
    suite_version_id: Mapped[str] = mapped_column(String(32))
    suite_hash: Mapped[str] = mapped_column(String(64))
    repeats: Mapped[int] = mapped_column(Integer)
    max_runs: Mapped[int] = mapped_column(Integer)
    deadline_s: Mapped[float] = mapped_column(Float)
    pinned_runner_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # set at creation, optional
    status: Mapped[str] = mapped_column(String(16))  # CREATED | APPROVED | RUNNING | COMPLETED | FAILED | CANCELLED
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorization: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # who approved, self?, basis
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    runner_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # the key that claimed it
    runner_key_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    runner_reported: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # a claim, labelled
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evaluation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verdict_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Set once, at conclusion, as four separate records (never merged into one verdict):
    gate_verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)  # E5's verdict, copied (authoritative)
    measured_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)  # change vs baseline (descriptive)
    measured_change: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    regressions: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)
    release_eligibility: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    measure_rule: Mapped[str] = mapped_column(String(32))
    created_by: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    concluded_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    loop_iteration_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # I4: set at insert, or NULL
    # I5: improvement | holdout_validation (set at insert; inputs never change). A holdout_validation experiment is
    # never part of a loop, never a seed, never diagnosed, and its results never reach a model.
    purpose: Mapped[str] = mapped_column(String(24), default="improvement", server_default="improvement")
    validation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ImprovementLoop(Base):
    """I4: a bounded closed loop on the improvement set, seeded by one completed I3 experiment. It pins the seed's
    inputs (agent and source, original baseline and its hash, surface, improvement dataset version, gate version,
    repeats), an immutable budget, and records budget use, the best *measured* experiment and one stop reason.

    It never approves anything: every proposal review and experiment approval stays a separate human decision (I2,
    I3). Every candidate is a complete change of the original baseline. Held-out data is never read (I5). Pinned
    inputs and the budget never change; a terminal loop never changes at all; rows are never deleted (trigger)."""
    __tablename__ = "improvement_loops"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_improvement_loops"),
                      UniqueConstraint("idempotency_key", name="uq_improvement_loops_idempotency"),
                      ForeignKeyConstraint(["seed_experiment_id"], ["improvement_experiments.id"],
                                           name="fk_improvement_loops_seed"),
                      Index("ix_improvement_loops_seed", "seed_experiment_id"))
    id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    seed_experiment_id: Mapped[str] = mapped_column(String(32))
    diagnosis_id: Mapped[str] = mapped_column(String(32))
    surface_version_id: Mapped[str] = mapped_column(String(32))
    surface_hash: Mapped[str] = mapped_column(String(64))
    baseline_config: Mapped[dict[str, Any]] = mapped_column(JsonType)  # the original baseline (never a candidate)
    baseline_hash: Mapped[str] = mapped_column(String(64))
    dataset_id: Mapped[str] = mapped_column(String(32))
    dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_version: Mapped[int] = mapped_column(Integer)
    dataset_hash: Mapped[str] = mapped_column(String(64))
    case_count: Mapped[int] = mapped_column(Integer)
    gate_id: Mapped[str] = mapped_column(String(32))
    gate_version: Mapped[int] = mapped_column(Integer)
    gate_version_id: Mapped[str] = mapped_column(String(32))
    gate_hash: Mapped[str] = mapped_column(String(64))
    repeats: Mapped[int] = mapped_column(Integer)
    deadline_s: Mapped[float] = mapped_column(Float)
    objective: Mapped[dict[str, Any]] = mapped_column(JsonType)  # fixed by the server, never by a model
    budget: Mapped[dict[str, Any]] = mapped_column(JsonType)  # limits; immutable
    used: Mapped[dict[str, Any]] = mapped_column(JsonType)  # iterations, model_calls, experiments, runs (reserved)
    status: Mapped[str] = mapped_column(String(16))  # ACTIVE | STOPPED | CANCELLED
    stop_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    stop_detail: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    best: Mapped[dict[str, Any]] = mapped_column(JsonType)  # best measured on the improvement set (not validated)
    created_by: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImprovementLoopIteration(Base):
    """I4: one iteration: the exact measured-feedback pack (content-hashed), the I2 generation it fed, the proposals
    the generation selected and what happened to each (awaiting review, rejected, experiment, over budget), and the
    progress decision. Feedback, its hash and the generation never change once set; a terminal iteration never
    changes at all; rows are never deleted (trigger)."""
    __tablename__ = "improvement_loop_iterations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_improvement_loop_iterations"),
                      UniqueConstraint("loop_id", "index", name="uq_improvement_loop_iterations_index"),
                      ForeignKeyConstraint(["loop_id"], ["improvement_loops.id"],
                                           name="fk_improvement_loop_iterations_loop"))
    id: Mapped[str] = mapped_column(String(32))
    loop_id: Mapped[str] = mapped_column(String(32))
    index: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))  # GENERATING | REVIEW | CONCLUDED | FAILED | CANCELLED
    feedback: Mapped[dict[str, Any]] = mapped_column(JsonType)
    feedback_hash: Mapped[str] = mapped_column(String(64))
    feedback_version: Mapped[str] = mapped_column(String(32))
    source_experiment_ids: Mapped[list[Any]] = mapped_column(JsonType)
    generation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model_calls_reserved: Mapped[int] = mapped_column(Integer)
    model_calls_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected_proposal_ids: Mapped[list[Any]] = mapped_column(JsonType)
    decisions: Mapped[dict[str, Any]] = mapped_column(JsonType)  # per selected proposal: what happened to it
    outcome: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)  # progress decision
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HeldoutValidation(Base):
    """I5: one held-out validation of one candidate that passed E5 on the improvement set. It pins the source
    experiment, baseline and candidate, the held-out dataset version (role ``holdout``) and its hash, and the gate.
    Its run is an I3 experiment (``purpose = holdout_validation``) authorized by a person. A held-out dataset version is
    consumed by the first validation a runner claims, and never used again. The decision (rule ``i5-validate/1``) is
    set once, when the experiment concludes; inputs never change; rows are never deleted (trigger)."""
    __tablename__ = "heldout_validations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_heldout_validations"),
                      UniqueConstraint("idempotency_key", name="uq_heldout_validations_idempotency"),
                      ForeignKeyConstraint(["source_experiment_id"], ["improvement_experiments.id"],
                                           name="fk_heldout_validations_source"),
                      Index("ix_heldout_validations_source", "source_experiment_id"),
                      Index("ix_heldout_validations_dataset_version", "dataset_version_id"))
    id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    source_experiment_id: Mapped[str] = mapped_column(String(32))
    source_verdict_id: Mapped[str] = mapped_column(String(32))  # the improvement-set E5 PASS (entry ticket only)
    loop_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    proposal_id: Mapped[str] = mapped_column(String(32))
    baseline_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    baseline_hash: Mapped[str] = mapped_column(String(64))
    candidate_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    candidate_hash: Mapped[str] = mapped_column(String(64))
    improvement_dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_id: Mapped[str] = mapped_column(String(32))  # the held-out dataset
    dataset_version_id: Mapped[str] = mapped_column(String(32))
    dataset_version: Mapped[int] = mapped_column(Integer)
    dataset_hash: Mapped[str] = mapped_column(String(64))
    case_count: Mapped[int] = mapped_column(Integer)
    gate_id: Mapped[str] = mapped_column(String(32))
    gate_version_id: Mapped[str] = mapped_column(String(32))
    gate_hash: Mapped[str] = mapped_column(String(64))
    repeats: Mapped[int] = mapped_column(Integer)
    rule: Mapped[str] = mapped_column(String(32))
    experiment_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # set once, in the creating txn
    status: Mapped[str] = mapped_column(String(24))  # AWAITING_APPROVAL | RUNNING | DECIDED | CANCELLED
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)  # PASS | FAIL | INCONCLUSIVE
    decision_reasons: Mapped[list[Any] | None] = mapped_column(JsonType, nullable=True)
    decision_detail: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReleaseProposal(Base):
    """I5: a reviewable, reproducible change from a baseline to a candidate that passed held-out validation. Pins
    both configurations, the typed operations and patch, and the full provenance. PROPOSED -> APPROVED | REJECTED;
    APPROVED -> RELEASED | WITHDRAWN. Approval is a person other than whoever opened it or created the validation.
    AgentTrace deploys nothing: RELEASED records a person's statement that they applied it. Trigger-guarded."""
    __tablename__ = "release_proposals"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_release_proposals"),
                      UniqueConstraint("idempotency_key", name="uq_release_proposals_idempotency"),
                      UniqueConstraint("validation_id", name="uq_release_proposals_validation"),
                      ForeignKeyConstraint(["validation_id"], ["heldout_validations.id"],
                                           name="fk_release_proposals_validation"))
    id: Mapped[str] = mapped_column(String(32))
    validation_id: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    baseline_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    baseline_hash: Mapped[str] = mapped_column(String(64))
    candidate_config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    candidate_hash: Mapped[str] = mapped_column(String(64))
    surface_version_id: Mapped[str] = mapped_column(String(32))
    surface_hash: Mapped[str] = mapped_column(String(64))
    ops: Mapped[list[Any]] = mapped_column(JsonType)
    patch: Mapped[list[Any]] = mapped_column(JsonType)
    provenance: Mapped[dict[str, Any]] = mapped_column(JsonType)
    bundle_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # PROPOSED | APPROVED | REJECTED | RELEASED | WITHDRAWN
    created_by: Mapped[str] = mapped_column(String(64))
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # released or withdrawn by
    close_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReleasedConfiguration(Base):
    """I5: a person's record that a configuration is now what an agent runs in production (``release``) or that a
    previous one was restored (``rollback``). Insert-only (trigger). AgentTrace never deploys anything."""
    __tablename__ = "released_configurations"
    __table_args__ = (PrimaryKeyConstraint("id", name="pk_released_configurations"),
                      ForeignKeyConstraint(["release_proposal_id"], ["release_proposals.id"],
                                           name="fk_released_configurations_proposal"),
                      UniqueConstraint("release_proposal_id", name="uq_released_configurations_proposal"),
                      Index("ix_released_configurations_agent", "agent_id", "source", "released_at"))
    id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))  # release | rollback
    agent_id: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    release_proposal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # NULL for a rollback
    rolled_back_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # the release a rollback undoes
    config: Mapped[dict[str, Any]] = mapped_column(JsonType)
    config_hash: Mapped[str] = mapped_column(String(64))
    previous_config_hash: Mapped[str] = mapped_column(String(64))
    released_by: Mapped[str] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
