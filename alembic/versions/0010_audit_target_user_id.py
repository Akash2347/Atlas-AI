"""Add indexed target_user_id column to security_audit_log for scalable employee audit history.

Revision ID: 0010_audit_target_user_id
Revises: 0009_fix_presence_force_rls
Create Date: 2026-12-25
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0010_audit_target_user_id"
down_revision = "0009_fix_presence_force_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("security_audit_log")}
    if "target_user_id" not in cols:
        op.add_column("security_audit_log", sa.Column("target_user_id", sa.Integer(), nullable=True))
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_target_user_time ON security_audit_log (target_user_id, created_at DESC)"
    )
    if bind.dialect.name == "postgresql":
        # Backfill target_user_id from details_json for existing audit rows
        op.execute("""
            UPDATE security_audit_log
            SET target_user_id = (details_json::jsonb ->> 'target_user_id')::integer
            WHERE target_user_id IS NULL
              AND details_json IS NOT NULL
              AND details_json <> ''
              AND details_json LIKE '{%'
              AND (details_json::jsonb ->> 'target_user_id') ~ '^[0-9]+$'
        """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_audit_target_user_time")
    op.drop_column("security_audit_log", "target_user_id")
