"""Drop legacy analytical_metadata table (reversible).

Revision ID: 0002_drop_analytical_metadata
Revises: 0001_initial_atlas_schema
Create Date: 2026-12-25
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_drop_analytical_metadata"
down_revision = "0001_initial_atlas_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    import os
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "analytical_metadata" in inspector.get_table_names():
        row_count = bind.execute(sa.text("SELECT COUNT(*) FROM analytical_metadata")).scalar() or 0
        if row_count > 0 and os.getenv("ATLAS_ALLOW_DESTRUCTIVE_MIGRATION", "").strip().lower() not in {"1", "true", "yes"}:
            raise RuntimeError(
                f"Refusing to drop non-empty analytical_metadata table ({row_count} rows). "
                "Back up rows first and set ATLAS_ALLOW_DESTRUCTIVE_MIGRATION=1 to confirm."
            )
        op.drop_table("analytical_metadata")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "analytical_metadata" not in inspector.get_table_names():
        op.create_table(
            "analytical_metadata",
            sa.Column("user_id", sa.Integer, primary_key=True),
            sa.Column("version", sa.Integer, nullable=False),
            sa.Column("payload", sa.Text, nullable=False),
        )
