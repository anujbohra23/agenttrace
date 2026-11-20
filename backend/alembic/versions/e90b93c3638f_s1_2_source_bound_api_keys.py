"""S1.2: source-bound API keys

Additive only. api_keys gains the source/agent binding, key type, prefix, expiry, last use, creator and rotation link;
existing keys become key_type='legacy' (unbound) through the column default; no key value or scope is changed.
traces.owner_key_id (audit) and agent_registrations.owner_source are added as NULL: existing traces keep their
recorded `source` as owner; legacy rows with a NULL source have no owner (untrusted writes refused when binding is
on). Index on ingest_rejections (trace_id, source) for owner-scoped telemetry completeness.

Revision ID: e90b93c3638f
Revises: 464cfa1ccdb9
Create Date: 2026-11-19 21:54:17.642432

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e90b93c3638f'
down_revision: Union[str, Sequence[str], None] = '464cfa1ccdb9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('agent_registrations', sa.Column('owner_source', sa.String(length=64), nullable=True))
    op.add_column('api_keys', sa.Column('key_type', sa.String(length=16), server_default='legacy', nullable=False))
    op.add_column('api_keys', sa.Column('allowed_sources', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True))
    op.add_column('api_keys', sa.Column('allowed_agents', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True))
    op.add_column('api_keys', sa.Column('key_prefix', sa.String(length=16), nullable=True))
    op.add_column('api_keys', sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('api_keys', sa.Column('expiry_override', sa.Text(), nullable=True))
    op.add_column('api_keys', sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('api_keys', sa.Column('created_by', sa.String(length=64), nullable=True))
    op.add_column('api_keys', sa.Column('rotated_from', sa.String(length=32), nullable=True))
    op.create_index('ix_ingest_rejections_trace_source', 'ingest_rejections', ['trace_id', 'source'], unique=False)
    op.add_column('traces', sa.Column('owner_key_id', sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column('traces', 'owner_key_id')
    op.drop_index('ix_ingest_rejections_trace_source', table_name='ingest_rejections')
    op.drop_column('api_keys', 'rotated_from')
    op.drop_column('api_keys', 'created_by')
    op.drop_column('api_keys', 'last_used_at')
    op.drop_column('api_keys', 'expiry_override')
    op.drop_column('api_keys', 'expires_at')
    op.drop_column('api_keys', 'key_prefix')
    op.drop_column('api_keys', 'allowed_agents')
    op.drop_column('api_keys', 'allowed_sources')
    op.drop_column('api_keys', 'key_type')
    op.drop_column('agent_registrations', 'owner_source')
