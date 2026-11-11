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
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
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
