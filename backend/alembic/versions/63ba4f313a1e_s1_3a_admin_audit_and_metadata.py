"""S1.3a: administrative audit log and administration metadata (additive).

* ``admin_audit_events``: append-only (a trigger refuses UPDATE and DELETE; TRUNCATE by an operator is still possible).
* ``admin_denial_counts``: exact per-(actor, code, window) counts of refused admin access, bounding audit flooding;
  counts only grow (a trigger refuses DELETE and decreases).
* ``auth_sessions.auth_time`` (the provider's authentication time, for fresh-authentication checks) and
  ``login_attempts.max_age`` (set when a sign-in is a re-authentication).
* ``users.disabled_by``, ``memberships.updated_at`` / ``updated_by``, ``invitations.revoked_by``.

Existing rows keep NULL in every new column: no history is invented.

Revision ID: 63ba4f313a1e
Revises: e90b93c3638f
Create Date: 2026-11-20 08:37:58.004245

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '63ba4f313a1e'
down_revision: Union[str, Sequence[str], None] = 'e90b93c3638f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION admin_audit_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'admin_audit_events is append-only (% refused)', TG_OP USING ERRCODE = 'insufficient_privilege';
END $$
"""
_COUNTS_GROW_FN = """
CREATE OR REPLACE FUNCTION admin_denial_counts_grow() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'admin_denial_counts rows cannot be deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.count < OLD.count OR NEW.actor <> OLD.actor OR NEW.code <> OLD.code OR NEW.window_start <> OLD.window_start
     OR NEW.first_at <> OLD.first_at THEN
    RAISE EXCEPTION 'admin_denial_counts only grow' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('admin_audit_events',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('workspace_id', sa.String(length=64), nullable=True),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('actor', sa.String(length=64), nullable=False),
    sa.Column('action', sa.String(length=48), nullable=False),
    sa.Column('outcome', sa.String(length=16), nullable=False),
    sa.Column('target_type', sa.String(length=24), nullable=True),
    sa.Column('target_id', sa.String(length=64), nullable=True),
    sa.Column('details', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.PrimaryKeyConstraint('id', name='pk_admin_audit_events')
    )
    op.create_index('ix_admin_audit_events_action_at', 'admin_audit_events', ['action', 'at'], unique=False)
    op.create_index('ix_admin_audit_events_at', 'admin_audit_events', ['at'], unique=False)
    op.create_index('ix_admin_audit_events_target', 'admin_audit_events', ['target_type', 'target_id'], unique=False)
    op.add_column('auth_sessions', sa.Column('auth_time', sa.DateTime(timezone=True), nullable=True))
    op.add_column('invitations', sa.Column('revoked_by', sa.String(length=64), nullable=True))
    op.add_column('login_attempts', sa.Column('max_age', sa.Integer(), nullable=True))
    op.add_column('memberships', sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('memberships', sa.Column('updated_by', sa.String(length=64), nullable=True))
    op.add_column('users', sa.Column('disabled_by', sa.String(length=64), nullable=True))
    op.create_table('admin_denial_counts',
    sa.Column('actor', sa.String(length=64), nullable=False),
    sa.Column('code', sa.String(length=48), nullable=False),
    sa.Column('window_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('count', sa.Integer(), nullable=False),
    sa.Column('first_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_path', sa.String(length=200), nullable=True),
    sa.PrimaryKeyConstraint('actor', 'code', 'window_start', name='pk_admin_denial_counts')
    )
    op.create_index('ix_admin_denial_counts_window', 'admin_denial_counts', ['window_start'], unique=False)
    op.execute(_APPEND_ONLY_FN)
    op.execute(_COUNTS_GROW_FN)
    op.execute("CREATE TRIGGER trg_admin_denial_counts_grow BEFORE UPDATE OR DELETE ON admin_denial_counts "
               "FOR EACH ROW EXECUTE FUNCTION admin_denial_counts_grow()")
    op.execute("CREATE TRIGGER trg_admin_audit_events_append_only BEFORE UPDATE OR DELETE ON admin_audit_events "
               "FOR EACH ROW EXECUTE FUNCTION admin_audit_events_append_only()")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_admin_denial_counts_grow ON admin_denial_counts")
    op.execute("DROP FUNCTION IF EXISTS admin_denial_counts_grow()")
    op.drop_index('ix_admin_denial_counts_window', table_name='admin_denial_counts')
    op.drop_table('admin_denial_counts')
    op.execute("DROP TRIGGER IF EXISTS trg_admin_audit_events_append_only ON admin_audit_events")
    op.execute("DROP FUNCTION IF EXISTS admin_audit_events_append_only()")
    op.drop_column('users', 'disabled_by')
    op.drop_column('memberships', 'updated_by')
    op.drop_column('memberships', 'updated_at')
    op.drop_column('login_attempts', 'max_age')
    op.drop_column('invitations', 'revoked_by')
    op.drop_column('auth_sessions', 'auth_time')
    op.drop_index('ix_admin_audit_events_target', table_name='admin_audit_events')
    op.drop_index('ix_admin_audit_events_at', table_name='admin_audit_events')
    op.drop_index('ix_admin_audit_events_action_at', table_name='admin_audit_events')
    op.drop_table('admin_audit_events')
