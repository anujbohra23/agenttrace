"""AD-16: server-side enforcement trust and trace integrity

Additive only:
* tool_calls: enforcement_verified / enforcement_basis / gateway_ref (server-derived; the claimed `enforcement`
  value is kept verbatim and never modified);
* traces: telemetry_status / telemetry_issues (NULL for legacy rows = unknown);
* policy_findings: superseded_at / superseded_reason, and the uniqueness rule becomes "one *current* finding per
  evaluation key" so re-evaluation keeps superseded rows instead of deleting them;
* ingest_rejections: events V3 ingestion refused.

Backfill classifies existing tool calls without rewriting history:
* a claimed "enforced" action is "gateway_verified" only if it was recorded in-process and its span carries a
  gateway reference that matches a server-side preflight finding with a consistent decision;
* any other "enforced" claim is "unverified_claim" (verified = false);
* everything else is "none" (verified = NULL).

Revision ID: c7d2a16e4b90
Revises: a48957aba872
Create Date: 2026-11-19 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c7d2a16e4b90'
down_revision: Union[str, Sequence[str], None] = 'a48957aba872'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.add_column('tool_calls', sa.Column('enforcement_verified', sa.Boolean(), nullable=True))
    op.add_column('tool_calls', sa.Column('enforcement_basis', sa.String(length=24), nullable=True))
    op.add_column('tool_calls', sa.Column('gateway_ref', sa.String(length=64), nullable=True))
    op.add_column('traces', sa.Column('telemetry_status', sa.String(length=16), nullable=True))
    op.add_column('traces', sa.Column('telemetry_issues', JSON, nullable=True))
    op.add_column('policy_findings', sa.Column('superseded_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('policy_findings', sa.Column('superseded_reason', sa.String(length=64), nullable=True))
    op.drop_constraint('uq_policy_findings_eval', 'policy_findings', type_='unique')
    op.create_index('uq_policy_findings_current', 'policy_findings',
                    ['trace_id', 'policy_id', 'policy_version', 'stage', 'tool_call_ref'], unique=True,
                    postgresql_where=sa.text('superseded_at IS NULL'))
    op.create_table('ingest_rejections',
                    sa.Column('id', sa.String(length=32), nullable=False),
                    sa.Column('source', sa.String(length=64), nullable=False),
                    sa.Column('trusted', sa.Boolean(), nullable=False),
                    sa.Column('trace_id', sa.String(length=32), nullable=True),
                    sa.Column('event_id', sa.String(length=64), nullable=True),
                    sa.Column('event_type', sa.String(length=32), nullable=True),
                    sa.Column('reason', sa.Text(), nullable=False),
                    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
                    sa.PrimaryKeyConstraint('id', name='pk_ingest_rejections'))
    op.create_index('ix_ingest_rejections_trace', 'ingest_rejections', ['trace_id'], unique=False)

    # ---- backfill (classification only; claimed values and findings are not modified) ----
    op.execute("""
        UPDATE tool_calls SET
          enforcement_basis = CASE WHEN enforcement = 'enforced' THEN 'unverified_claim' ELSE 'none' END,
          enforcement_verified = CASE WHEN enforcement = 'enforced' THEN false ELSE NULL END
    """)
    op.execute("""
        UPDATE tool_calls tc SET
          enforcement_verified = true, enforcement_basis = 'gateway_verified',
          gateway_ref = s.attributes ->> 'gateway_ref'
        FROM spans s
        WHERE tc.span_id = s.id AND tc.trace_id = s.trace_id
          AND tc.source = 'in_process' AND tc.enforcement = 'enforced'
          AND (s.attributes ->> 'gateway_ref') IS NOT NULL
          AND EXISTS (SELECT 1 FROM policy_findings pf
                      WHERE pf.trace_id = tc.trace_id AND pf.stage = 'preflight' AND pf.enforced
                        AND pf.tool_call_ref = s.attributes ->> 'gateway_ref')
          AND (CASE WHEN tc.status = 'blocked'
                    THEN EXISTS (SELECT 1 FROM policy_findings pf
                                 WHERE pf.trace_id = tc.trace_id AND pf.stage = 'preflight' AND pf.enforced
                                   AND pf.tool_call_ref = s.attributes ->> 'gateway_ref' AND pf.decision = 'DENY')
                    ELSE NOT EXISTS (SELECT 1 FROM policy_findings pf
                                     WHERE pf.trace_id = tc.trace_id AND pf.stage = 'preflight' AND pf.enforced
                                       AND pf.tool_call_ref = s.attributes ->> 'gateway_ref' AND pf.decision = 'DENY')
               END)
    """)


def downgrade() -> None:
    op.drop_index('ix_ingest_rejections_trace', table_name='ingest_rejections')
    op.drop_table('ingest_rejections')
    op.drop_index('uq_policy_findings_current', table_name='policy_findings')
    # The old constraint allows one row per key: superseded audit rows cannot be represented and are removed.
    op.execute("DELETE FROM policy_findings WHERE superseded_at IS NOT NULL")
    op.create_unique_constraint('uq_policy_findings_eval', 'policy_findings',
                                ['trace_id', 'policy_id', 'policy_version', 'stage', 'tool_call_ref'])
    op.drop_column('policy_findings', 'superseded_reason')
    op.drop_column('policy_findings', 'superseded_at')
    op.drop_column('traces', 'telemetry_issues')
    op.drop_column('traces', 'telemetry_status')
    op.drop_column('tool_calls', 'gateway_ref')
    op.drop_column('tool_calls', 'enforcement_basis')
    op.drop_column('tool_calls', 'enforcement_verified')
