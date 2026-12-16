"""Initial Atlas AI application schema for PostgreSQL and SQLite.

Revision ID: 0001_initial_atlas_schema
Revises:
Create Date: 2026-12-16
"""
from __future__ import annotations

from alembic import op

from db.models import METADATA

revision = "0001_initial_atlas_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    METADATA.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    METADATA.drop_all(bind=bind, checkfirst=True)
