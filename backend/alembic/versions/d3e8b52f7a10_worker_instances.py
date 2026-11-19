"""M1 PR 2: worker_instances (worker registry and heartbeats)

Additive only: one new table. No existing table, row or constraint is modified.

Revision ID: d3e8b52f7a10
Revises: c7d2a16e4b90
Create Date: 2026-11-19 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'd3e8b52f7a10'
down_revision: Union[str, Sequence[str], None] = 'c7d2a16e4b90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.create_table('worker_instances',
                    sa.Column('id', sa.String(length=64), nullable=False),
                    sa.Column('hostname', sa.String(length=255), nullable=False),
                    sa.Column('pid', sa.Integer(), nullable=False),
                    sa.Column('mode', sa.String(length=16), nullable=False),
                    sa.Column('lanes', JSON, nullable=False),
                    sa.Column('concurrency', sa.Integer(), nullable=False),
                    sa.Column('app_version', sa.String(length=32), nullable=False),
                    sa.Column('schema_revision', sa.String(length=64), nullable=True),
                    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('last_heartbeat_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('stopping_at', sa.DateTime(timezone=True), nullable=True),
                    sa.Column('stopped_at', sa.DateTime(timezone=True), nullable=True),
                    sa.Column('details', JSON, nullable=False),
                    sa.PrimaryKeyConstraint('id', name='pk_worker_instances'))
    op.create_index('ix_worker_instances_heartbeat', 'worker_instances', ['last_heartbeat_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_worker_instances_heartbeat', table_name='worker_instances')
    op.drop_table('worker_instances')
