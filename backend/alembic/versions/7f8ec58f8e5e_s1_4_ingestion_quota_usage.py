"""S1.4: per-API-key ingestion quota usage (additive; one new table).

Revision ID: 7f8ec58f8e5e
Revises: 63ba4f313a1e
Create Date: 2026-11-20 13:27:04.971600

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7f8ec58f8e5e'
down_revision: Union[str, Sequence[str], None] = '63ba4f313a1e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('ingest_quota_usage',
    sa.Column('key_id', sa.String(length=32), nullable=False),
    sa.Column('period', sa.String(length=8), nullable=False),
    sa.Column('window_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('events', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('key_id', 'period', 'window_start', name='pk_ingest_quota_usage')
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('ingest_quota_usage')
