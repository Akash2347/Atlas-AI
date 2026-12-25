"""Enable PostgreSQL native Row-Level Security (RLS) with FORCE ROW LEVEL SECURITY.

Revision ID: 0004_postgresql_rls
Revises: 0003_enterprise_schema_and_rbac
Create Date: 2026-12-25

Defense-in-depth database isolation alongside application-layer RBAC/ABAC:
  - Helper functions read transaction-local `app.org_id`, `app.user_id`, `app.is_admin`, `app.is_system`.
  - Missing transaction context evaluates to empty/0/false (strict fail-closed).
  - Applies BOTH `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` so even
    table owners cannot bypass policies without superuser/BYPASSRLS.
  - No-op on SQLite; fully reversible in `downgrade()`.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_postgresql_rls"
down_revision = "0003_enterprise_schema_and_rbac"
branch_labels = None
depends_on = None

# Tailored per-table RLS policy definitions (table_name -> list of (policy_name, command, using_expr, with_check_expr))
_RLS_POLICIES: dict[str, list[tuple[str, str, str | None, str | None]]] = {
    # 1. Organization-scoped metadata (org read, org-admin/system write)
    "organizations": [
        ("rls_organizations_select", "SELECT", "atlas_rls_is_system() OR id = atlas_rls_org_id()", None),
        ("rls_organizations_write", "ALL", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (atlas_rls_is_admin() AND id = atlas_rls_org_id())"),
    ],
    "org_departments": [
        ("rls_org_departments_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_org_departments_write", "ALL", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],
    "org_tiers": [
        ("rls_org_tiers_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_org_tiers_write", "ALL", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],
    "approved_databases": [
        ("rls_approved_databases_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_approved_databases_write", "ALL", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],
    "database_access_grants": [
        ("rls_db_grants_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_db_grants_write", "ALL", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],

    # 2. Organization-shared immutable schema snapshots & approved knowledge
    "schema_snapshots": [
        ("rls_snapshots_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_snapshots_insert", "INSERT", None, "atlas_rls_is_system() OR (org_id = atlas_rls_org_id() AND atlas_rls_org_id() <> '')"),
        ("rls_snapshots_update", "UPDATE", "atlas_rls_is_system() OR (org_id = atlas_rls_org_id() AND (atlas_rls_is_admin() OR status IN ('building', 'published')))",
         "atlas_rls_is_system() OR org_id = atlas_rls_org_id()"),
        ("rls_snapshots_delete", "DELETE", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())", None),
    ],
    "schema_table_builds": [
        ("rls_table_builds_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_table_builds_insert", "INSERT", None, "atlas_rls_is_system() OR (org_id = atlas_rls_org_id() AND atlas_rls_org_id() <> '')"),
        ("rls_table_builds_delete", "DELETE", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())", None),
    ],
    "org_shared_knowledge": [
        ("rls_org_knowledge_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
        ("rls_org_knowledge_write", "ALL", "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],

    # 3. Employee-private + org-scoped tables
    "database_connections": [
        ("rls_db_connections_owner", "ALL",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id()))",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id()))"),
    ],
    "employee_schema_instances": [
        ("rls_emp_instances_owner", "ALL",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND org_id = atlas_rls_org_id())"),
    ],
    "datasource_documents": [
        ("rls_ds_docs_access", "SELECT",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id())) "
         "OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id()) "
         "OR (knowledge_scope = 'organization' AND org_id = atlas_rls_org_id())",
         None),
        ("rls_ds_docs_write", "ALL",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id())) "
         "OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id())) "
         "OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],
    "datasource_knowledge_versions": [
        ("rls_ds_kv_owner", "ALL",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id() "
         "OR EXISTS (SELECT 1 FROM datasource_documents d WHERE d.id = datasource_knowledge_versions.document_id)",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "datasource_active_knowledge": [
        ("rls_ds_ak_owner", "ALL",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "query_history": [
        ("rls_query_history_owner", "ALL",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id()))",
         "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND (org_id IS NULL OR org_id = atlas_rls_org_id()))"),
    ],

    # 4. Employee-private user-owned tables
    "users": [
        ("rls_users_select", "SELECT",
         "atlas_rls_is_system() OR id = atlas_rls_user_id() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         None),
        ("rls_users_write", "ALL",
         "atlas_rls_is_system() OR id = atlas_rls_user_id() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
         "atlas_rls_is_system() OR id = atlas_rls_user_id() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())"),
    ],
    "user_sessions": [
        ("rls_sessions_owner", "ALL", "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "chats": [
        ("rls_chats_owner", "ALL", "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "messages": [
        ("rls_messages_owner", "ALL",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM chats c WHERE c.id = messages.chat_id)",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM chats c WHERE c.id = messages.chat_id)"),
    ],
    "email_accounts": [
        ("rls_email_owner", "ALL", "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "dashboard_user_preferences": [
        ("rls_dash_prefs_owner", "ALL", "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "schema_workspace_layouts": [
        ("rls_layouts_owner", "ALL", "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],

    # 5. Dashboard collaboration (non-recursive policy chain: dashboard_permissions -> dashboards -> children)
    "dashboard_permissions": [
        ("rls_dash_perms_access", "ALL",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id() OR granted_by = atlas_rls_user_id()",
         "atlas_rls_is_system() OR granted_by = atlas_rls_user_id()"),
    ],
    "dashboards": [
        ("rls_dashboards_select", "SELECT",
         "atlas_rls_is_system() OR owner_user_id = atlas_rls_user_id() "
         "OR EXISTS (SELECT 1 FROM dashboard_permissions p WHERE p.dashboard_id = dashboards.id AND p.user_id = atlas_rls_user_id())",
         None),
        ("rls_dashboards_write", "ALL",
         "atlas_rls_is_system() OR owner_user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR owner_user_id = atlas_rls_user_id()"),
    ],
    "dashboard_widgets": [
        ("rls_dash_widgets_access", "ALL",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_widgets.dashboard_id)",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_widgets.dashboard_id)"),
    ],
    "dashboard_versions": [
        ("rls_dash_versions_access", "ALL",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_versions.dashboard_id)",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_versions.dashboard_id)"),
    ],
    "dashboard_refresh_history": [
        ("rls_dash_refresh_access", "ALL",
         "atlas_rls_is_system() OR triggered_by_user_id = atlas_rls_user_id() "
         "OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_refresh_history.dashboard_id)",
         "atlas_rls_is_system() OR triggered_by_user_id = atlas_rls_user_id()"),
    ],
    "dashboard_intelligence_cache": [
        ("rls_dash_intel_cache", "ALL",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_intelligence_cache.dashboard_id)",
         "atlas_rls_is_system() OR EXISTS (SELECT 1 FROM dashboards d WHERE d.id = dashboard_intelligence_cache.dashboard_id)"),
    ],
    "dashboard_intelligence_dismissals": [
        ("rls_dash_intel_dismissals", "ALL",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "dashboard_filter_cache": [
        ("rls_dash_filter_cache", "ALL",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()",
         "atlas_rls_is_system() OR user_id = atlas_rls_user_id()"),
    ],
    "dashboard_profile_cache": [
        ("rls_dash_profile_cache", "ALL",
         "atlas_rls_is_system() OR atlas_rls_user_id() > 0",
         "atlas_rls_is_system() OR atlas_rls_user_id() > 0"),
    ],

    # 6. Append-only security audit log & distributed build lease coordination
    "security_audit_log": [
        ("rls_audit_select", "SELECT",
         "atlas_rls_is_system() OR atlas_rls_is_admin() OR user_id = atlas_rls_user_id()",
         None),
        ("rls_audit_insert", "INSERT", None, "atlas_rls_is_system() OR atlas_rls_user_id() > 0"),
        ("rls_audit_mutate", "UPDATE", "atlas_rls_is_system()", "atlas_rls_is_system()"),
        ("rls_audit_delete", "DELETE", "atlas_rls_is_system()", None),
    ],
    "schema_build_leases": [
        ("rls_build_leases_access", "ALL",
         "atlas_rls_is_system() OR atlas_rls_org_id() <> ''",
         "atlas_rls_is_system() OR atlas_rls_org_id() <> ''"),
    ],
}


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Create stable transaction-local RLS helper functions
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_rls_org_id() RETURNS TEXT
        LANGUAGE sql STABLE AS $$
            SELECT COALESCE(NULLIF(current_setting('app.org_id', true), ''), '');
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_rls_user_id() RETURNS INTEGER
        LANGUAGE sql STABLE AS $$
            SELECT CASE
                WHEN COALESCE(current_setting('app.user_id', true), '') ~ '^[0-9]+$'
                THEN current_setting('app.user_id', true)::integer
                ELSE 0
            END;
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_rls_is_admin() RETURNS BOOLEAN
        LANGUAGE sql STABLE AS $$
            SELECT COALESCE(current_setting('app.is_admin', true), 'false') = 'true';
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_rls_is_system() RETURNS BOOLEAN
        LANGUAGE sql STABLE AS $$
            SELECT COALESCE(current_setting('app.is_system', true), 'false') = 'true';
        $$;
    """)

    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    # 2. Enable + FORCE RLS and create tailored policies idempotently
    for table_name, policies in _RLS_POLICIES.items():
        if table_name not in existing_tables:
            continue
        op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
        for pol_name, cmd, using_expr, check_expr in policies:
            op.execute(f'DROP POLICY IF EXISTS "{pol_name}" ON "{table_name}"')
            clause_parts = [f'CREATE POLICY "{pol_name}" ON "{table_name}" FOR {cmd}']
            if using_expr is not None:
                clause_parts.append(f"USING ({using_expr})")
            if check_expr is not None:
                clause_parts.append(f"WITH CHECK ({check_expr})")
            op.execute(" ".join(clause_parts))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    for table_name, policies in _RLS_POLICIES.items():
        if table_name not in existing_tables:
            continue
        for pol_name, _, _, _ in policies:
            op.execute(f'DROP POLICY IF EXISTS "{pol_name}" ON "{table_name}"')
        op.execute(f'ALTER TABLE "{table_name}" NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" DISABLE ROW LEVEL SECURITY')

    op.execute("DROP FUNCTION IF EXISTS atlas_rls_is_system()")
    op.execute("DROP FUNCTION IF EXISTS atlas_rls_is_admin()")
    op.execute("DROP FUNCTION IF EXISTS atlas_rls_user_id()")
    op.execute("DROP FUNCTION IF EXISTS atlas_rls_org_id()")
