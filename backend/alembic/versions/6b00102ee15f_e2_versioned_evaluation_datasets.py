"""E2: versioned evaluation datasets (additive: two new tables).

Accepted datasets and versions are immutable: a trigger refuses UPDATE and DELETE on both tables (TRUNCATE by an
operator is still possible). New content always becomes a new version.

Revision ID: 6b00102ee15f
Revises: 7f8ec58f8e5e
Create Date: 2026-11-25 10:23:39.450551

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '6b00102ee15f'
down_revision: Union[str, Sequence[str], None] = '7f8ec58f8e5e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION agent_datasets_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% rows are immutable (% refused); add a new version instead', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('agent_datasets',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('workspace_id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=64), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name='pk_agent_datasets'),
    sa.UniqueConstraint('workspace_id', 'name', name='uq_agent_datasets_name')
    )
    op.create_index('ix_agent_datasets_agent', 'agent_datasets', ['agent_id'], unique=False)
    op.create_table('agent_dataset_versions',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('dataset_id', sa.String(length=32), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('schema_version', sa.String(length=32), nullable=False),
    sa.Column('case_count', sa.Integer(), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('case_ids', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('cases', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['dataset_id'], ['agent_datasets.id'], name='fk_agent_dataset_versions_dataset'),
    sa.PrimaryKeyConstraint('id', name='pk_agent_dataset_versions'),
    sa.UniqueConstraint('dataset_id', 'content_hash', name='uq_agent_dataset_versions_hash'),
    sa.UniqueConstraint('dataset_id', 'version', name='uq_agent_dataset_versions_number')
    )
    op.execute(_IMMUTABLE_FN)
    for table in ("agent_datasets", "agent_dataset_versions"):
        op.execute(f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION agent_datasets_immutable()")


def downgrade() -> None:
    """Downgrade schema."""
    for table in ("agent_datasets", "agent_dataset_versions"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_immutable ON {table}")
    op.execute("DROP FUNCTION IF EXISTS agent_datasets_immutable()")
    op.drop_table('agent_dataset_versions')
    op.drop_index('ix_agent_datasets_agent', table_name='agent_datasets')
    op.drop_table('agent_datasets')
