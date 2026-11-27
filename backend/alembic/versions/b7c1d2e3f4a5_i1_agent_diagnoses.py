"""I1: evidence-grounded diagnoses of scored evaluations, and dataset roles (holdout) (additive: two new tables).

``agent_dataset_roles`` is insert-only (a holdout can't be un-marked). ``agent_diagnoses`` rows are never deleted,
and never change once COMPLETED or FAILED.

Revision ID: b7c1d2e3f4a5
Revises: d414b0b0943b
Create Date: 2026-11-26
"""
from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'b7c1d2e3f4a5'
down_revision: Union[str, Sequence[str], None] = 'd414b0b0943b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ROLES_FN = """
CREATE OR REPLACE FUNCTION agent_dataset_roles_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'agent_dataset_roles rows are immutable (% refused)', TG_OP USING ERRCODE = 'insufficient_privilege';
END $$
"""
_DIAG_FN = """
CREATE OR REPLACE FUNCTION agent_diagnoses_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'agent_diagnoses rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.status IN ('COMPLETED', 'FAILED') THEN
    RAISE EXCEPTION 'a % diagnosis is immutable', OLD.status USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.id <> OLD.id OR NEW.evaluation_id <> OLD.evaluation_id OR NEW.scoring_id <> OLD.scoring_id
     OR NEW.config_name <> OLD.config_name OR NEW.case_ids IS DISTINCT FROM OLD.case_ids
     OR NEW.requested_by <> OLD.requested_by OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key THEN
    RAISE EXCEPTION 'a diagnosis''s inputs never change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""


def upgrade() -> None:
    op.create_table(
        'agent_dataset_roles',
        sa.Column('dataset_id', sa.String(length=32), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['dataset_id'], ['agent_datasets.id'], name='fk_agent_dataset_roles_dataset'),
        sa.PrimaryKeyConstraint('dataset_id', name='pk_agent_dataset_roles'),
    )
    op.create_table(
        'agent_diagnoses',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('agent_id', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=64), nullable=False),
        sa.Column('evaluation_id', sa.String(length=32), nullable=False),
        sa.Column('scoring_id', sa.String(length=32), nullable=False),
        sa.Column('suite_hash', sa.String(length=64), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=32), nullable=False),
        sa.Column('dataset_hash', sa.String(length=64), nullable=False),
        sa.Column('config_name', sa.String(length=64), nullable=False),
        sa.Column('case_ids', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('evidence', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
        sa.Column('evidence_hash', sa.String(length=64), nullable=True),
        sa.Column('facts', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
        sa.Column('summary', sa.Text(), nullable=True),
        sa.Column('hypotheses', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
        sa.Column('rejected', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('model', sa.String(length=128), nullable=False),
        sa.Column('prompt_version', sa.String(length=32), nullable=False),
        sa.Column('input_tokens', sa.Integer(), nullable=True),
        sa.Column('output_tokens', sa.Integer(), nullable=True),
        sa.Column('latency_ms', sa.Float(), nullable=True),
        sa.Column('diagnoser_trace_id', sa.String(length=32), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('requested_by', sa.String(length=64), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['evaluation_id'], ['agent_evaluations.id'], name='fk_agent_diagnoses_evaluation'),
        sa.ForeignKeyConstraint(['scoring_id'], ['agent_eval_scorings.id'], name='fk_agent_diagnoses_scoring'),
        sa.PrimaryKeyConstraint('id', name='pk_agent_diagnoses'),
        sa.UniqueConstraint('idempotency_key', name='uq_agent_diagnoses_idempotency'),
    )
    op.create_index('ix_agent_diagnoses_evaluation', 'agent_diagnoses', ['evaluation_id', 'created_at'])
    op.execute(_ROLES_FN)
    op.execute("CREATE TRIGGER trg_agent_dataset_roles_immutable BEFORE UPDATE OR DELETE ON agent_dataset_roles "
               "FOR EACH ROW EXECUTE FUNCTION agent_dataset_roles_immutable()")
    op.execute(_DIAG_FN)
    op.execute("CREATE TRIGGER trg_agent_diagnoses_guard BEFORE UPDATE OR DELETE ON agent_diagnoses "
               "FOR EACH ROW EXECUTE FUNCTION agent_diagnoses_guard()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_agent_diagnoses_guard ON agent_diagnoses")
    op.execute("DROP FUNCTION IF EXISTS agent_diagnoses_guard()")
    op.execute("DROP TRIGGER IF EXISTS trg_agent_dataset_roles_immutable ON agent_dataset_roles")
    op.execute("DROP FUNCTION IF EXISTS agent_dataset_roles_immutable()")
    op.drop_index('ix_agent_diagnoses_evaluation', table_name='agent_diagnoses')
    op.drop_table('agent_diagnoses')
    op.drop_table('agent_dataset_roles')
