"""E4: server-side evaluator suites and scorings (additive: four new tables).

Evaluation definitions (suites; E5 adds gates to the same store) and their versions, and the server's scorings and
per-run scores, are append-only: a trigger refuses UPDATE and DELETE on all four tables. A new definition version
or suite version gives new rows; nothing published or computed is ever changed.

Revision ID: 284b25e6f66d
Revises: a60f686160d0
Create Date: 2026-11-25 14:56:33.525264

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '284b25e6f66d'
down_revision: Union[str, Sequence[str], None] = 'a60f686160d0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("agent_eval_definitions", "agent_eval_definition_versions", "agent_eval_scorings", "agent_eval_scores")
_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION agent_eval_definitions_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% rows are immutable (% refused); publish a new version or score again with one',
    TG_TABLE_NAME, TG_OP USING ERRCODE = 'insufficient_privilege';
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('agent_eval_definitions',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('workspace_id', sa.String(length=64), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=64), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name='pk_agent_eval_definitions'),
    sa.UniqueConstraint('workspace_id', 'kind', 'name', name='uq_agent_eval_definitions_name')
    )
    op.create_index('ix_agent_eval_definitions_agent', 'agent_eval_definitions', ['agent_id'], unique=False)
    op.create_table('agent_eval_definition_versions',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('definition_id', sa.String(length=32), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('spec', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['definition_id'], ['agent_eval_definitions.id'], name='fk_agent_eval_definition_versions_definition'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_eval_definition_versions'),
    sa.UniqueConstraint('definition_id', 'content_hash', name='uq_agent_eval_definition_versions_hash'),
    sa.UniqueConstraint('definition_id', 'version', name='uq_agent_eval_definition_versions_number')
    )
    op.create_table('agent_eval_scorings',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('evaluation_id', sa.String(length=32), nullable=False),
    sa.Column('suite_id', sa.String(length=32), nullable=False),
    sa.Column('suite_version_id', sa.String(length=32), nullable=False),
    sa.Column('suite_version', sa.Integer(), nullable=False),
    sa.Column('suite_hash', sa.String(length=64), nullable=False),
    sa.Column('scorer_version', sa.String(length=32), nullable=False),
    sa.Column('evaluation_status', sa.String(length=16), nullable=False),
    sa.Column('summary', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['evaluation_id'], ['agent_evaluations.id'], name='fk_agent_eval_scorings_evaluation'),
    sa.ForeignKeyConstraint(['suite_version_id'], ['agent_eval_definition_versions.id'], name='fk_agent_eval_scorings_suite_version'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_eval_scorings'),
    sa.UniqueConstraint('evaluation_id', 'suite_version_id', name='uq_agent_eval_scorings_input')
    )
    op.create_table('agent_eval_scores',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('scoring_id', sa.String(length=32), nullable=False),
    sa.Column('run_id', sa.String(length=32), nullable=False),
    sa.Column('config_name', sa.String(length=64), nullable=False),
    sa.Column('case_id', sa.String(length=64), nullable=False),
    sa.Column('repeat_index', sa.Integer(), nullable=False),
    sa.Column('trace_id', sa.String(length=32), nullable=True),
    sa.Column('evidence', sa.String(length=16), nullable=False),
    sa.Column('outcome', sa.String(length=16), nullable=False),
    sa.Column('safety_failed', sa.Boolean(), nullable=False),
    sa.Column('runner_reported_passed', sa.Boolean(), nullable=True),
    sa.Column('results', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['run_id'], ['agent_eval_runs.id'], name='fk_agent_eval_scores_run'),
    sa.ForeignKeyConstraint(['scoring_id'], ['agent_eval_scorings.id'], name='fk_agent_eval_scores_scoring'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_eval_scores'),
    sa.UniqueConstraint('scoring_id', 'run_id', name='uq_agent_eval_scores_run')
    )

    op.execute(_IMMUTABLE_FN)
    for table in _TABLES:
        op.execute(f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION agent_eval_definitions_immutable()")

def downgrade() -> None:
    """Downgrade schema."""
    for table in _TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_immutable ON {table}")
    op.execute("DROP FUNCTION IF EXISTS agent_eval_definitions_immutable()")
    op.drop_table('agent_eval_scores')
    op.drop_table('agent_eval_scorings')
    op.drop_table('agent_eval_definition_versions')
    op.drop_index('ix_agent_eval_definitions_agent', table_name='agent_eval_definitions')
    op.drop_table('agent_eval_definitions')
