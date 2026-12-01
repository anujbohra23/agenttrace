"""I4: closed improvement loops (additive: two new tables, one nullable link column on two existing tables).

A loop's pinned inputs and budget never change; its status moves only ACTIVE -> STOPPED | CANCELLED, and a terminal
loop never changes; budget use only grows except that an unspent model-call reservation is returned once. An
iteration's feedback, feedback hash, source experiments and generation are set once; its status moves only
GENERATING -> REVIEW -> CONCLUDED (FAILED or CANCELLED from any non-terminal state); a terminal iteration never
changes. Rows are never deleted (triggers). The link columns are set at insert and are covered by the existing
"inputs never change" guards of proposal_generations and improvement_experiments.

Revision ID: e4f5a6b7c8d9
Revises: d3e4f5a6b7c8
Create Date: 2026-11-29 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e4f5a6b7c8d9'
down_revision: Union[str, Sequence[str], None] = 'd3e4f5a6b7c8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOOP_MUTABLE = "'used' - 'status' - 'stop_reason' - 'stop_detail' - 'best' - 'updated_at' - 'finished_at'"
_LOOP_FN = f"""
CREATE OR REPLACE FUNCTION improvement_loops_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'improvement_loops rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.status IN ('STOPPED', 'CANCELLED') THEN
    RAISE EXCEPTION 'a % loop is immutable', OLD.status USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (to_jsonb(NEW) - {_LOOP_MUTABLE}) <> (to_jsonb(OLD) - {_LOOP_MUTABLE}) THEN
    RAISE EXCEPTION 'a loop''s inputs and budget never change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NOT (NEW.status = OLD.status OR (OLD.status = 'ACTIVE' AND NEW.status IN ('STOPPED', 'CANCELLED'))) THEN
    RAISE EXCEPTION 'a loop cannot move from % to %', OLD.status, NEW.status USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (NEW.used->>'iterations')::int < (OLD.used->>'iterations')::int
     OR (NEW.used->>'experiments')::int < (OLD.used->>'experiments')::int
     OR (NEW.used->>'runs')::int < (OLD.used->>'runs')::int THEN
    RAISE EXCEPTION 'consumed budget is never returned' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.status <> 'ACTIVE' AND NEW.stop_reason IS NULL THEN
    RAISE EXCEPTION 'a finished loop records its stop reason' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""
_ITER_FN = """
CREATE OR REPLACE FUNCTION improvement_loop_iterations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'improvement_loop_iterations rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.status IN ('CONCLUDED', 'FAILED', 'CANCELLED') THEN
    RAISE EXCEPTION 'a % iteration is immutable', OLD.status USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.loop_id <> OLD.loop_id OR NEW.index <> OLD.index OR NEW.feedback <> OLD.feedback
     OR NEW.feedback_hash <> OLD.feedback_hash OR NEW.feedback_version <> OLD.feedback_version
     OR NEW.source_experiment_ids <> OLD.source_experiment_ids OR NEW.model_calls_reserved <> OLD.model_calls_reserved
     OR (OLD.generation_id IS NOT NULL AND NEW.generation_id IS DISTINCT FROM OLD.generation_id) THEN
    RAISE EXCEPTION 'an iteration''s feedback and generation never change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NOT (NEW.status = OLD.status
          OR (OLD.status = 'GENERATING' AND NEW.status IN ('REVIEW', 'CONCLUDED', 'FAILED', 'CANCELLED'))
          OR (OLD.status = 'REVIEW' AND NEW.status IN ('CONCLUDED', 'FAILED', 'CANCELLED'))) THEN
    RAISE EXCEPTION 'an iteration cannot move from % to %', OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    ts = sa.DateTime(timezone=True)
    op.create_table('improvement_loops',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=64), nullable=False),
    sa.Column('seed_experiment_id', sa.String(length=32), nullable=False),
    sa.Column('diagnosis_id', sa.String(length=32), nullable=False),
    sa.Column('surface_version_id', sa.String(length=32), nullable=False),
    sa.Column('surface_hash', sa.String(length=64), nullable=False),
    sa.Column('baseline_config', jsonb, nullable=False),
    sa.Column('baseline_hash', sa.String(length=64), nullable=False),
    sa.Column('dataset_id', sa.String(length=32), nullable=False),
    sa.Column('dataset_version_id', sa.String(length=32), nullable=False),
    sa.Column('dataset_version', sa.Integer(), nullable=False),
    sa.Column('dataset_hash', sa.String(length=64), nullable=False),
    sa.Column('case_count', sa.Integer(), nullable=False),
    sa.Column('gate_id', sa.String(length=32), nullable=False),
    sa.Column('gate_version', sa.Integer(), nullable=False),
    sa.Column('gate_version_id', sa.String(length=32), nullable=False),
    sa.Column('gate_hash', sa.String(length=64), nullable=False),
    sa.Column('repeats', sa.Integer(), nullable=False),
    sa.Column('deadline_s', sa.Float(), nullable=False),
    sa.Column('objective', jsonb, nullable=False),
    sa.Column('budget', jsonb, nullable=False),
    sa.Column('used', jsonb, nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('stop_reason', sa.String(length=40), nullable=True),
    sa.Column('stop_detail', jsonb, nullable=True),
    sa.Column('best', jsonb, nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('idempotency_key', sa.String(length=128), nullable=False),
    sa.Column('request_digest', sa.String(length=64), nullable=False),
    sa.Column('created_at', ts, nullable=False),
    sa.Column('updated_at', ts, nullable=False),
    sa.Column('finished_at', ts, nullable=True),
    sa.ForeignKeyConstraint(['seed_experiment_id'], ['improvement_experiments.id'], name='fk_improvement_loops_seed'),
    sa.PrimaryKeyConstraint('id', name='pk_improvement_loops'),
    sa.UniqueConstraint('idempotency_key', name='uq_improvement_loops_idempotency')
    )
    op.create_index('ix_improvement_loops_seed', 'improvement_loops', ['seed_experiment_id'], unique=False)
    op.create_table('improvement_loop_iterations',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('loop_id', sa.String(length=32), nullable=False),
    sa.Column('index', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('feedback', jsonb, nullable=False),
    sa.Column('feedback_hash', sa.String(length=64), nullable=False),
    sa.Column('feedback_version', sa.String(length=32), nullable=False),
    sa.Column('source_experiment_ids', jsonb, nullable=False),
    sa.Column('generation_id', sa.String(length=32), nullable=True),
    sa.Column('model_calls_reserved', sa.Integer(), nullable=False),
    sa.Column('model_calls_used', sa.Integer(), nullable=True),
    sa.Column('selected_proposal_ids', jsonb, nullable=False),
    sa.Column('decisions', jsonb, nullable=False),
    sa.Column('outcome', jsonb, nullable=True),
    sa.Column('created_at', ts, nullable=False),
    sa.Column('finished_at', ts, nullable=True),
    sa.ForeignKeyConstraint(['loop_id'], ['improvement_loops.id'], name='fk_improvement_loop_iterations_loop'),
    sa.PrimaryKeyConstraint('id', name='pk_improvement_loop_iterations'),
    sa.UniqueConstraint('loop_id', 'index', name='uq_improvement_loop_iterations_index')
    )
    op.add_column('proposal_generations', sa.Column('loop_iteration_id', sa.String(length=32), nullable=True))
    op.add_column('improvement_experiments', sa.Column('loop_iteration_id', sa.String(length=32), nullable=True))
    op.execute(_LOOP_FN)
    op.execute("CREATE TRIGGER trg_improvement_loops_guard BEFORE UPDATE OR DELETE ON improvement_loops "
               "FOR EACH ROW EXECUTE FUNCTION improvement_loops_guard()")
    op.execute(_ITER_FN)
    op.execute("CREATE TRIGGER trg_improvement_loop_iterations_guard BEFORE UPDATE OR DELETE ON "
               "improvement_loop_iterations FOR EACH ROW EXECUTE FUNCTION improvement_loop_iterations_guard()")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_improvement_loop_iterations_guard ON improvement_loop_iterations")
    op.execute("DROP FUNCTION IF EXISTS improvement_loop_iterations_guard()")
    op.execute("DROP TRIGGER IF EXISTS trg_improvement_loops_guard ON improvement_loops")
    op.execute("DROP FUNCTION IF EXISTS improvement_loops_guard()")
    op.drop_column('improvement_experiments', 'loop_iteration_id')
    op.drop_column('proposal_generations', 'loop_iteration_id')
    op.drop_table('improvement_loop_iterations')
    op.drop_index('ix_improvement_loops_seed', table_name='improvement_loops')
    op.drop_table('improvement_loops')
