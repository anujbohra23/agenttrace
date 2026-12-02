"""P4-C: source-scoped members (memberships.allowed_sources, invitations.allowed_sources). Additive.

Revision ID: a7b8c9d0e1f2
Revises: f5a6b7c8d9e0
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = 'a7b8c9d0e1f2'
down_revision: Union[str, Sequence[str], None] = 'f5a6b7c8d9e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column("memberships", sa.Column("allowed_sources", _JSON, nullable=True))
    op.add_column("invitations", sa.Column("allowed_sources", _JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("invitations", "allowed_sources")
    op.drop_column("memberships", "allowed_sources")
