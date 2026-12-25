"""Add enterprise RBAC/ABAC, immutable schema snapshots, table builds, leases, employee instances, and org knowledge.

Revision ID: 0003_enterprise_schema_and_rbac
Revises: 0002_drop_analytical_metadata
Create Date: 2026-12-25
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

from db.models import (
    approved_databases,
    database_access_grants,
    employee_schema_instances,
    org_departments,
    org_shared_knowledge,
    org_tiers,
    organizations,
    schema_build_leases,
    schema_snapshots,
    schema_table_builds,
)

revision = "0003_enterprise_schema_and_rbac"
down_revision = "0002_drop_analytical_metadata"
branch_labels = None
depends_on = None

_NEW_TABLES = [
    organizations,
    org_departments,
    org_tiers,
    approved_databases,
    database_access_grants,
    schema_snapshots,
    schema_table_builds,
    schema_build_leases,
    employee_schema_instances,
    org_shared_knowledge,
]

_COLUMN_ADDITIONS: dict[str, list[tuple[str, sa.Column]]] = {
    "users": [
        ("org_id", sa.Column("org_id", sa.Text, nullable=True)),
        ("department_id", sa.Column("department_id", sa.Text, nullable=True)),
        ("tier_id", sa.Column("tier_id", sa.Text, nullable=True)),
        ("is_platform_admin", sa.Column("is_platform_admin", sa.Integer, nullable=False, server_default="0")),
        ("is_org_admin", sa.Column("is_org_admin", sa.Integer, nullable=False, server_default="0")),
        ("access_revoked_at", sa.Column("access_revoked_at", sa.Text, nullable=True)),
    ],
    "database_connections": [
        ("org_id", sa.Column("org_id", sa.Text, nullable=True)),
        ("registry_id", sa.Column("registry_id", sa.Text, nullable=True)),
        ("canonical_db_id", sa.Column("canonical_db_id", sa.Text, nullable=True)),
    ],
    "datasource_documents": [
        ("org_id", sa.Column("org_id", sa.Text, nullable=True)),
        ("canonical_db_id", sa.Column("canonical_db_id", sa.Text, nullable=True)),
        ("knowledge_scope", sa.Column("knowledge_scope", sa.Text, nullable=False, server_default="private")),
        ("approved_by_user_id", sa.Column("approved_by_user_id", sa.Integer, nullable=True)),
        ("approved_at", sa.Column("approved_at", sa.Text, nullable=True)),
    ],
    "query_history": [
        ("user_id", sa.Column("user_id", sa.Integer, nullable=True)),
        ("org_id", sa.Column("org_id", sa.Text, nullable=True)),
    ],
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    for tbl in _NEW_TABLES:
        if tbl.name not in existing_tables:
            tbl.create(bind=bind, checkfirst=True)

    for table_name, cols in _COLUMN_ADDITIONS.items():
        if table_name not in existing_tables:
            continue
        present = {c["name"] for c in inspector.get_columns(table_name)}
        for col_name, col_obj in cols:
            if col_name not in present:
                op.add_column(table_name, col_obj)

    # Idempotently create org-aware indexes on pre-existing tables
    _index_specs: list[tuple[str, str, list[str]]] = [
        ("users", "idx_users_org", ["org_id"]),
        ("database_connections", "idx_db_connections_org_canonical", ["org_id", "canonical_db_id"]),
        ("datasource_documents", "idx_ds_docs_org_scope", ["org_id", "canonical_db_id", "knowledge_scope"]),
        ("query_history", "idx_query_history_user_time", ["user_id", "timestamp"]),
    ]
    for table_name, idx_name, idx_cols in _index_specs:
        if table_name not in existing_tables:
            continue
        existing_idxs = {i["name"] for i in inspector.get_indexes(table_name)}
        if idx_name not in existing_idxs:
            op.create_index(idx_name, table_name, idx_cols)


_NEW_INDEXES: list[tuple[str, str]] = [
    ("users", "idx_users_org"),
    ("database_connections", "idx_db_connections_org_canonical"),
    ("datasource_documents", "idx_ds_docs_org_scope"),
    ("query_history", "idx_query_history_user_time"),
]


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    for tbl in reversed(_NEW_TABLES):
        if tbl.name in existing_tables:
            tbl.drop(bind=bind, checkfirst=True)

    for table_name, idx_name in _NEW_INDEXES:
        if table_name not in existing_tables:
            continue
        existing_idxs = {i["name"] for i in inspector.get_indexes(table_name)}
        if idx_name in existing_idxs:
            op.drop_index(idx_name, table_name=table_name)

    # SQLite batch mode safely drops added columns; PostgreSQL drops directly.
    for table_name, cols in _COLUMN_ADDITIONS.items():
        if table_name not in existing_tables:
            continue
        present = {c["name"] for c in inspector.get_columns(table_name)}
        with op.batch_alter_table(table_name) as batch_op:
            for col_name, _ in reversed(cols):
                if col_name in present:
                    batch_op.drop_column(col_name)
