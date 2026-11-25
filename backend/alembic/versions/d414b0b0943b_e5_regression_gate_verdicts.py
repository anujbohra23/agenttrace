"""E5: regression gate verdicts (additive: one new table).

Gates are stored with suites (agent_eval_definitions, kind "gate"; E4). A verdict is decided once and never changed
or deleted (trigger): a new gate version or new evaluations give a new verdict.

Revision ID: d414b0b0943b
Revises: 284b25e6f66d
Create Date: 2026-11-25 15:15:10.074154

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'd414b0b0943b'
down_revision: Union[str, Sequence[str], None] = '284b25e6f66d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION agent_gate_verdicts_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'agent_gate_verdicts rows are immutable (% refused); a verdict is decided once', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('agent_gate_verdicts',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('gate_id', sa.String(length=32), nullable=False),
    sa.Column('gate_version_id', sa.String(length=32), nullable=False),
    sa.Column('gate_version', sa.Integer(), nullable=False),
    sa.Column('gate_hash', sa.String(length=64), nullable=False),
    sa.Column('suite_version_id', sa.String(length=32), nullable=False),
    sa.Column('suite_hash', sa.String(length=64), nullable=False),
    sa.Column('baseline_evaluation_id', sa.String(length=32), nullable=False),
    sa.Column('baseline_config', sa.String(length=64), nullable=False),
    sa.Column('baseline_config_hash', sa.String(length=64), nullable=False),
    sa.Column('baseline_scoring_id', sa.String(length=32), nullable=False),
    sa.Column('candidate_evaluation_id', sa.String(length=32), nullable=False),
    sa.Column('candidate_config', sa.String(length=64), nullable=False),
    sa.Column('candidate_config_hash', sa.String(length=64), nullable=False),
    sa.Column('candidate_scoring_id', sa.String(length=32), nullable=False),
    sa.Column('dataset_version_id', sa.String(length=32), nullable=False),
    sa.Column('dataset_hash', sa.String(length=64), nullable=False),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=64), nullable=False),
    sa.Column('verdict', sa.String(length=16), nullable=False),
    sa.Column('reasons', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('metrics', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('verdict_version', sa.String(length=32), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['baseline_evaluation_id'], ['agent_evaluations.id'], name='fk_agent_gate_verdicts_baseline'),
    sa.ForeignKeyConstraint(['baseline_scoring_id'], ['agent_eval_scorings.id'], name='fk_agent_gate_verdicts_baseline_scoring'),
    sa.ForeignKeyConstraint(['candidate_evaluation_id'], ['agent_evaluations.id'], name='fk_agent_gate_verdicts_candidate'),
    sa.ForeignKeyConstraint(['candidate_scoring_id'], ['agent_eval_scorings.id'], name='fk_agent_gate_verdicts_candidate_scoring'),
    sa.ForeignKeyConstraint(['gate_version_id'], ['agent_eval_definition_versions.id'], name='fk_agent_gate_verdicts_gate_version'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_gate_verdicts'),
    sa.UniqueConstraint('gate_version_id', 'baseline_evaluation_id', 'baseline_config', 'candidate_evaluation_id', 'candidate_config', name='uq_agent_gate_verdicts_input')
    )
    op.create_index('ix_agent_gate_verdicts_baseline', 'agent_gate_verdicts', ['baseline_evaluation_id'], unique=False)
    op.create_index('ix_agent_gate_verdicts_candidate', 'agent_gate_verdicts', ['candidate_evaluation_id'], unique=False)

    op.execute(_IMMUTABLE_FN)
    op.execute("CREATE TRIGGER trg_agent_gate_verdicts_immutable BEFORE UPDATE OR DELETE ON agent_gate_verdicts "
               "FOR EACH ROW EXECUTE FUNCTION agent_gate_verdicts_immutable()")

def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_agent_gate_verdicts_immutable ON agent_gate_verdicts")
    op.execute("DROP FUNCTION IF EXISTS agent_gate_verdicts_immutable()")
    op.drop_index('ix_agent_gate_verdicts_candidate', table_name='agent_gate_verdicts')
    op.drop_index('ix_agent_gate_verdicts_baseline', table_name='agent_gate_verdicts')
    op.drop_table('agent_gate_verdicts')
