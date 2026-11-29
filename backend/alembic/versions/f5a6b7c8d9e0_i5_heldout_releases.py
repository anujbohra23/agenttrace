"""I5: held-out validations, release proposals, released configurations (additive: three new tables, two columns).

``improvement_experiments.purpose`` (improvement | holdout_validation, default improvement) and ``validation_id`` are
set at insert and covered by the existing "inputs never change" guard. A validation's inputs never change; its
status moves PENDING -> RUNNING -> DECIDED (or PENDING -> CANCELLED: never claimed, so the held-out version was not
consumed); ``consumed_at`` and the decision are set once, and a decided or cancelled validation never changes. A
release proposal's inputs never change; PROPOSED -> APPROVED | REJECTED, APPROVED -> RELEASED | WITHDRAWN; the review
is set once. Released configurations are insert-only. Nothing is ever deleted (triggers).

Revision ID: f5a6b7c8d9e0
Revises: e4f5a6b7c8d9
Create Date: 2026-11-29 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'f5a6b7c8d9e0'
down_revision: Union[str, Sequence[str], None] = 'e4f5a6b7c8d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_VAL_MUTABLE = ("'status' - 'consumed_at' - 'decision' - 'decision_reasons' - 'decision_detail' - 'decided_at' - "
                "'updated_at'")
_VAL_FN = f"""
CREATE OR REPLACE FUNCTION heldout_validations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'heldout_validations rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.status IN ('DECIDED', 'CANCELLED') THEN
    RAISE EXCEPTION 'a % validation is immutable', OLD.status USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (to_jsonb(NEW) - {_VAL_MUTABLE}) <> (to_jsonb(OLD) - {_VAL_MUTABLE}) THEN
    RAISE EXCEPTION 'a validation''s inputs never change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NOT (NEW.status = OLD.status
          OR (OLD.status = 'PENDING' AND NEW.status IN ('RUNNING', 'CANCELLED', 'DECIDED'))
          OR (OLD.status = 'RUNNING' AND NEW.status = 'DECIDED')) THEN
    RAISE EXCEPTION 'a validation cannot move from % to %', OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.consumed_at IS NOT NULL AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at THEN
    RAISE EXCEPTION 'a held-out version is consumed once' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.status = 'CANCELLED' AND NEW.consumed_at IS NOT NULL THEN
    RAISE EXCEPTION 'a consumed validation is decided, not cancelled' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (NEW.status = 'DECIDED') <> (NEW.decision IS NOT NULL) THEN
    RAISE EXCEPTION 'a decision is recorded exactly when the validation is decided'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""
_REL_MUTABLE = ("'status' - 'reviewed_by' - 'review_note' - 'reviewed_at' - 'closed_by' - 'close_note' - "
                "'closed_at'")
_REL_FN = f"""
CREATE OR REPLACE FUNCTION release_proposals_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'release_proposals rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.status IN ('REJECTED', 'RELEASED', 'WITHDRAWN') THEN
    RAISE EXCEPTION 'a % release proposal is immutable', OLD.status USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (to_jsonb(NEW) - {_REL_MUTABLE}) <> (to_jsonb(OLD) - {_REL_MUTABLE}) THEN
    RAISE EXCEPTION 'a release proposal''s inputs never change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NOT (NEW.status = OLD.status
          OR (OLD.status = 'PROPOSED' AND NEW.status IN ('APPROVED', 'REJECTED'))
          OR (OLD.status = 'APPROVED' AND NEW.status IN ('RELEASED', 'WITHDRAWN'))) THEN
    RAISE EXCEPTION 'a release proposal cannot move from % to %', OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by THEN
    RAISE EXCEPTION 'a release proposal is reviewed once' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.status <> 'PROPOSED' AND NEW.reviewed_by IS NULL THEN
    RAISE EXCEPTION 'a reviewed release proposal records its reviewer' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""
_CFG_FN = """
CREATE OR REPLACE FUNCTION released_configurations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'released_configurations rows are insert-only' USING ERRCODE = 'insufficient_privilege';
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    J = postgresql.JSONB(astext_type=sa.Text())
    op.add_column('improvement_experiments', sa.Column('purpose', sa.String(length=24), nullable=False,
                                                       server_default='improvement'))
    op.add_column('improvement_experiments', sa.Column('validation_id', sa.String(length=32), nullable=True))
    op.create_table(
        'heldout_validations',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('agent_id', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=64), nullable=False),
        sa.Column('source_experiment_id', sa.String(length=32), nullable=False),
        sa.Column('source_verdict_id', sa.String(length=32), nullable=False),
        sa.Column('loop_id', sa.String(length=32), nullable=True),
        sa.Column('proposal_id', sa.String(length=32), nullable=False),
        sa.Column('baseline_config', J, nullable=False),
        sa.Column('baseline_hash', sa.String(length=64), nullable=False),
        sa.Column('candidate_config', J, nullable=False),
        sa.Column('candidate_hash', sa.String(length=64), nullable=False),
        sa.Column('improvement_dataset_version_id', sa.String(length=32), nullable=False),
        sa.Column('dataset_id', sa.String(length=32), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=32), nullable=False),
        sa.Column('dataset_version', sa.Integer(), nullable=False),
        sa.Column('dataset_hash', sa.String(length=64), nullable=False),
        sa.Column('case_count', sa.Integer(), nullable=False),
        sa.Column('gate_id', sa.String(length=32), nullable=False),
        sa.Column('gate_version_id', sa.String(length=32), nullable=False),
        sa.Column('gate_hash', sa.String(length=64), nullable=False),
        sa.Column('repeats', sa.Integer(), nullable=False),
        sa.Column('rule', sa.String(length=32), nullable=False),
        sa.Column('experiment_id', sa.String(length=32), nullable=True),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('decision', sa.String(length=16), nullable=True),
        sa.Column('decision_reasons', J, nullable=True),
        sa.Column('decision_detail', J, nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('request_digest', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['source_experiment_id'], ['improvement_experiments.id'],
                                name='fk_heldout_validations_source'),
        sa.PrimaryKeyConstraint('id', name='pk_heldout_validations'),
        sa.UniqueConstraint('idempotency_key', name='uq_heldout_validations_idempotency'),
    )
    op.create_index('ix_heldout_validations_source', 'heldout_validations', ['source_experiment_id'], unique=False)
    op.create_index('ix_heldout_validations_dataset_version', 'heldout_validations', ['dataset_version_id'],
                    unique=False)
    op.create_table(
        'release_proposals',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('validation_id', sa.String(length=32), nullable=False),
        sa.Column('agent_id', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=64), nullable=False),
        sa.Column('baseline_config', J, nullable=False),
        sa.Column('baseline_hash', sa.String(length=64), nullable=False),
        sa.Column('candidate_config', J, nullable=False),
        sa.Column('candidate_hash', sa.String(length=64), nullable=False),
        sa.Column('surface_version_id', sa.String(length=32), nullable=False),
        sa.Column('surface_hash', sa.String(length=64), nullable=False),
        sa.Column('ops', J, nullable=False),
        sa.Column('patch', J, nullable=False),
        sa.Column('provenance', J, nullable=False),
        sa.Column('bundle_hash', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('reviewed_by', sa.String(length=64), nullable=True),
        sa.Column('review_note', sa.Text(), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('closed_by', sa.String(length=64), nullable=True),
        sa.Column('close_note', sa.Text(), nullable=True),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('request_digest', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['validation_id'], ['heldout_validations.id'], name='fk_release_proposals_validation'),
        sa.PrimaryKeyConstraint('id', name='pk_release_proposals'),
        sa.UniqueConstraint('idempotency_key', name='uq_release_proposals_idempotency'),
        sa.UniqueConstraint('validation_id', name='uq_release_proposals_validation'),
    )
    op.create_table(
        'released_configurations',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('agent_id', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=64), nullable=False),
        sa.Column('release_proposal_id', sa.String(length=32), nullable=True),
        sa.Column('rolled_back_id', sa.String(length=32), nullable=True),
        sa.Column('config', J, nullable=False),
        sa.Column('config_hash', sa.String(length=64), nullable=False),
        sa.Column('previous_config_hash', sa.String(length=64), nullable=False),
        sa.Column('released_by', sa.String(length=64), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['release_proposal_id'], ['release_proposals.id'],
                                name='fk_released_configurations_proposal'),
        sa.PrimaryKeyConstraint('id', name='pk_released_configurations'),
        sa.UniqueConstraint('release_proposal_id', name='uq_released_configurations_proposal'),
    )
    op.create_index('ix_released_configurations_agent', 'released_configurations',
                    ['agent_id', 'source', 'released_at'], unique=False)
    op.execute(_VAL_FN)
    op.execute("CREATE TRIGGER trg_heldout_validations_guard BEFORE UPDATE OR DELETE ON heldout_validations "
               "FOR EACH ROW EXECUTE FUNCTION heldout_validations_guard()")
    op.execute(_REL_FN)
    op.execute("CREATE TRIGGER trg_release_proposals_guard BEFORE UPDATE OR DELETE ON release_proposals "
               "FOR EACH ROW EXECUTE FUNCTION release_proposals_guard()")
    op.execute(_CFG_FN)
    op.execute("CREATE TRIGGER trg_released_configurations_guard BEFORE UPDATE OR DELETE ON released_configurations "
               "FOR EACH ROW EXECUTE FUNCTION released_configurations_guard()")


def downgrade() -> None:
    """Downgrade schema."""
    for t in ("released_configurations", "release_proposals", "heldout_validations"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{t}_guard ON {t}")
        op.execute(f"DROP FUNCTION IF EXISTS {t}_guard()")
    op.drop_index('ix_released_configurations_agent', table_name='released_configurations')
    op.drop_table('released_configurations')
    op.drop_table('release_proposals')
    op.drop_index('ix_heldout_validations_dataset_version', table_name='heldout_validations')
    op.drop_index('ix_heldout_validations_source', table_name='heldout_validations')
    op.drop_table('heldout_validations')
    op.drop_column('improvement_experiments', 'validation_id')
    op.drop_column('improvement_experiments', 'purpose')
