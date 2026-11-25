"""E3: durable evaluations (additive: two new tables).

Triggers keep the evidence append-only: an evaluation's identity (dataset version, configurations, runner key,
idempotency key) never changes and a finalized or abandoned evaluation never changes at all; an accepted run record
never changes (only the server's verification columns may be refreshed) and is never deleted.

Revision ID: a60f686160d0
Revises: 6b00102ee15f
Create Date: 2026-11-25 10:44:56.063888

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a60f686160d0'
down_revision: Union[str, Sequence[str], None] = '6b00102ee15f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_GUARD_FN = """
CREATE OR REPLACE FUNCTION agent_evaluations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'agent_evaluations rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.status <> 'running' THEN
    RAISE EXCEPTION 'evaluation % is %, and a closed evaluation never changes', OLD.id, OLD.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (NEW.id, NEW.dataset_id, NEW.dataset_version_id, NEW.dataset_version, NEW.dataset_hash, NEW.agent_id,
      NEW.source, NEW.runner_key_id, NEW.idempotency_key, NEW.request_digest, NEW.repeats, NEW.case_count,
      NEW.expected_runs, NEW.created_at)
     IS DISTINCT FROM
     (OLD.id, OLD.dataset_id, OLD.dataset_version_id, OLD.dataset_version, OLD.dataset_hash, OLD.agent_id,
      OLD.source, OLD.runner_key_id, OLD.idempotency_key, OLD.request_digest, OLD.repeats, OLD.case_count,
      OLD.expected_runs, OLD.created_at)
     OR NEW.configs::text IS DISTINCT FROM OLD.configs::text OR NEW.runner::text IS DISTINCT FROM OLD.runner::text
     OR NEW.git::text IS DISTINCT FROM OLD.git::text THEN
    RAISE EXCEPTION 'an evaluation''s identity columns are immutable' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""

_RUNS_FN = """
CREATE OR REPLACE FUNCTION agent_eval_runs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'agent_eval_runs rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (NEW.id, NEW.evaluation_id, NEW.config_name, NEW.case_id, NEW.repeat_index, NEW.trace_id, NEW.payload_digest,
      NEW.runner_status, NEW.recorded_at)
     IS DISTINCT FROM
     (OLD.id, OLD.evaluation_id, OLD.config_name, OLD.case_id, OLD.repeat_index, OLD.trace_id, OLD.payload_digest,
      OLD.runner_status, OLD.recorded_at)
     OR NEW.reported::text IS DISTINCT FROM OLD.reported::text THEN
    RAISE EXCEPTION 'an accepted run record is immutable (only server verification may be refreshed)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (SELECT status FROM agent_evaluations WHERE id = OLD.evaluation_id) <> 'running' THEN
    RAISE EXCEPTION 'the runs of a closed evaluation never change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('agent_evaluations',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('dataset_id', sa.String(length=32), nullable=False),
    sa.Column('dataset_version_id', sa.String(length=32), nullable=False),
    sa.Column('dataset_version', sa.Integer(), nullable=False),
    sa.Column('dataset_hash', sa.String(length=64), nullable=False),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=64), nullable=False),
    sa.Column('runner_key_id', sa.String(length=32), nullable=False),
    sa.Column('runner_key_name', sa.String(length=120), nullable=False),
    sa.Column('idempotency_key', sa.String(length=128), nullable=False),
    sa.Column('request_digest', sa.String(length=64), nullable=False),
    sa.Column('configs', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('repeats', sa.Integer(), nullable=False),
    sa.Column('case_count', sa.Integer(), nullable=False),
    sa.Column('expected_runs', sa.Integer(), nullable=False),
    sa.Column('runner', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('git', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('status_reason', sa.Text(), nullable=True),
    sa.Column('runner_reported_status', sa.String(length=16), nullable=True),
    sa.Column('summary', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_activity_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finalized_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['dataset_version_id'], ['agent_dataset_versions.id'], name='fk_agent_evaluations_dataset_version'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_evaluations'),
    sa.UniqueConstraint('runner_key_id', 'idempotency_key', name='uq_agent_evaluations_idempotency')
    )
    op.create_index('ix_agent_evaluations_dataset', 'agent_evaluations', ['dataset_id', 'created_at'], unique=False)
    op.create_index('ix_agent_evaluations_status', 'agent_evaluations', ['status', 'lease_expires_at'], unique=False)
    op.create_table('agent_eval_runs',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('evaluation_id', sa.String(length=32), nullable=False),
    sa.Column('config_name', sa.String(length=64), nullable=False),
    sa.Column('case_id', sa.String(length=64), nullable=False),
    sa.Column('repeat_index', sa.Integer(), nullable=False),
    sa.Column('trace_id', sa.String(length=32), nullable=True),
    sa.Column('payload_digest', sa.String(length=64), nullable=False),
    sa.Column('runner_status', sa.String(length=16), nullable=False),
    sa.Column('reported', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('verification', sa.String(length=24), nullable=False),
    sa.Column('verification_reasons', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('trace_status_at_verify', sa.String(length=16), nullable=True),
    sa.Column('telemetry_status_at_verify', sa.String(length=16), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['evaluation_id'], ['agent_evaluations.id'], name='fk_agent_eval_runs_evaluation'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_eval_runs'),
    sa.UniqueConstraint('evaluation_id', 'config_name', 'case_id', 'repeat_index', name='uq_agent_eval_runs_slot'),
    sa.UniqueConstraint('trace_id', name='uq_agent_eval_runs_trace')
    )

    op.execute(_GUARD_FN)
    op.execute("CREATE TRIGGER trg_agent_evaluations_guard BEFORE UPDATE OR DELETE ON agent_evaluations "
               "FOR EACH ROW EXECUTE FUNCTION agent_evaluations_guard()")
    op.execute(_RUNS_FN)
    op.execute("CREATE TRIGGER trg_agent_eval_runs_append_only BEFORE UPDATE OR DELETE ON agent_eval_runs "
               "FOR EACH ROW EXECUTE FUNCTION agent_eval_runs_append_only()")

def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_agent_eval_runs_append_only ON agent_eval_runs")
    op.execute("DROP TRIGGER IF EXISTS trg_agent_evaluations_guard ON agent_evaluations")
    op.execute("DROP FUNCTION IF EXISTS agent_eval_runs_append_only()")
    op.execute("DROP FUNCTION IF EXISTS agent_evaluations_guard()")
    op.drop_table('agent_eval_runs')
    op.drop_index('ix_agent_evaluations_status', table_name='agent_evaluations')
    op.drop_index('ix_agent_evaluations_dataset', table_name='agent_evaluations')
    op.drop_table('agent_evaluations')
