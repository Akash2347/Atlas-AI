"""Admin Panel organizational file registry, file access grants, usage events, and RLS policies.

Revision ID: 0007_admin_panel_access_usage
Revises: 0006_worker_job_and_auth_rls
Create Date: 2026-12-25
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0007_admin_panel_access_usage"
down_revision = "0006_worker_job_and_auth_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "org_file_resources" not in existing:
        op.create_table(
            "org_file_resources",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("org_id", sa.Text(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), nullable=False),
            sa.Column("filename", sa.Text(), nullable=False),
            sa.Column("original_filename", sa.Text(), nullable=False),
            sa.Column("file_ext", sa.Text(), nullable=False),
            sa.Column("resource_type", sa.Text(), nullable=False),
            sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("file_hash", sa.Text(), nullable=False, server_default=""),
            sa.Column("canonical_file_id", sa.Text(), nullable=False, server_default=""),
            sa.Column("storage_relpath", sa.Text(), nullable=False, server_default=""),
            sa.Column("sheets_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("columns_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("is_active", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("idx_org_files_org_canonical", "org_file_resources", ["org_id", "canonical_file_id"])
        op.create_index("idx_org_files_org_owner_name", "org_file_resources", ["org_id", "owner_user_id", "filename"])

    if "file_access_grants" not in existing:
        op.create_table(
            "file_access_grants",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("org_id", sa.Text(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
            sa.Column("file_resource_id", sa.Text(), sa.ForeignKey("org_file_resources.id", ondelete="CASCADE"), nullable=False),
            sa.Column("subject_type", sa.Text(), nullable=False),
            sa.Column("subject_id", sa.Text(), nullable=False),
            sa.Column("actions_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("effect", sa.Text(), nullable=False, server_default="allow"),
            sa.Column("restrictions_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("granted_by_user_id", sa.Integer(), nullable=True),
            sa.Column("revoked_at", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index(
            "idx_file_grants_lookup",
            "file_access_grants",
            ["org_id", "file_resource_id", "subject_type", "subject_id"],
        )

    if "resource_usage_events" not in existing:
        op.create_table(
            "resource_usage_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("org_id", sa.Text(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("resource_id", sa.Text(), nullable=False),
            sa.Column("resource_kind", sa.Text(), nullable=False),
            sa.Column("resource_name", sa.Text(), nullable=False),
            sa.Column("resource_type", sa.Text(), nullable=False),
            sa.Column("activity_type", sa.Text(), nullable=False),
            sa.Column("detail", sa.Text(), nullable=False, server_default=""),
            sa.Column("table_or_sheet", sa.Text(), nullable=False, server_default=""),
            sa.Column("execution_status", sa.Text(), nullable=False, server_default="success"),
            sa.Column("created_at", sa.Text(), nullable=False),
        )
        op.create_index("idx_resource_usage_org_user_time", "resource_usage_events", ["org_id", "user_id", "created_at"])
        op.create_index("idx_resource_usage_org_user_res", "resource_usage_events", ["org_id", "user_id", "resource_id"])

    if bind.dialect.name != "postgresql":
        return

    # Enable & FORCE RLS on the new tables
    new_rls = {
        "org_file_resources": [
            ("rls_org_files_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
            (
                "rls_org_files_write",
                "ALL",
                "atlas_rls_is_system() OR (org_id = atlas_rls_org_id() AND (owner_user_id = atlas_rls_user_id() OR atlas_rls_is_admin()))",
                "atlas_rls_is_system() OR (org_id = atlas_rls_org_id() AND (owner_user_id = atlas_rls_user_id() OR atlas_rls_is_admin()))",
            ),
        ],
        "file_access_grants": [
            ("rls_file_grants_select", "SELECT", "atlas_rls_is_system() OR org_id = atlas_rls_org_id()", None),
            (
                "rls_file_grants_write",
                "ALL",
                "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
                "atlas_rls_is_system() OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
            ),
        ],
        "resource_usage_events": [
            (
                "rls_resource_usage_select",
                "SELECT",
                "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND org_id = atlas_rls_org_id()) OR (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())",
                None,
            ),
            (
                "rls_resource_usage_insert",
                "INSERT",
                None,
                "atlas_rls_is_system() OR (user_id = atlas_rls_user_id() AND org_id = atlas_rls_org_id())",
            ),
        ],
    }
    for tbl, policies in new_rls.items():
        op.execute(f'ALTER TABLE "{tbl}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{tbl}" FORCE ROW LEVEL SECURITY')
        for pol_name, cmd, using_expr, check_expr in policies:
            op.execute(f'DROP POLICY IF EXISTS "{pol_name}" ON "{tbl}"')
            parts = [f'CREATE POLICY "{pol_name}" ON "{tbl}" FOR {cmd}']
            if using_expr is not None:
                parts.append(f"USING ({using_expr})")
            if check_expr is not None:
                parts.append(f"WITH CHECK ({check_expr})")
            op.execute(" ".join(parts))

    # Allow org admins to SELECT query_history and database_connections within their own org (writes remain owner/system only)
    op.execute('DROP POLICY IF EXISTS "rls_query_history_admin_select" ON "query_history"')
    op.execute(
        'CREATE POLICY "rls_query_history_admin_select" ON "query_history" FOR SELECT '
        'USING (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())'
    )
    op.execute('DROP POLICY IF EXISTS "rls_db_connections_admin_select" ON "database_connections"')
    op.execute(
        'CREATE POLICY "rls_db_connections_admin_select" ON "database_connections" FOR SELECT '
        'USING (atlas_rls_is_admin() AND org_id = atlas_rls_org_id())'
    )

    # Narrow SECURITY DEFINER helper for org admins to check active-session boolean status (never exposes tokens or timestamps)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.list_org_active_session_users()
        RETURNS TABLE(user_id INTEGER)
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_is_sys BOOLEAN := public.atlas_rls_is_system();
            v_is_adm BOOLEAN := public.atlas_rls_is_admin();
            v_org_id TEXT    := public.atlas_rls_org_id();
            v_now    TEXT;
        BEGIN
            IF NOT (v_is_sys OR (v_is_adm AND v_org_id <> '')) THEN
                RAISE EXCEPTION 'Administrative permission required' USING ERRCODE = '42501';
            END IF;
            v_now := pg_catalog.to_char(
                pg_catalog.now() AT TIME ZONE 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'
            );
            RETURN QUERY
            SELECT DISTINCT s.user_id
            FROM public.user_sessions s
            JOIN public.users u ON u.id = s.user_id
            WHERE s.revoked_at IS NULL
              AND (s.expires_at IS NULL OR s.expires_at = '' OR s.expires_at > v_now)
              AND u.access_revoked_at IS NULL
              AND (v_is_sys OR u.org_id = v_org_id);
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.list_org_active_session_users() FROM PUBLIC")
    op.execute("""
        DO $$
        DECLARE r TEXT;
        BEGIN
            FOREACH r IN ARRAY ARRAY['atlas_runtime', 'atlas_admin', 'atlas_migrator'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('GRANT EXECUTE ON FUNCTION atlas_security.list_org_active_session_users() TO %I', r);
                END IF;
            END LOOP;
            FOREACH r IN ARRAY ARRAY['atlas_runtime', 'atlas_worker', 'atlas_admin'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.org_file_resources TO %I', r);
                    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.file_access_grants TO %I', r);
                    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.resource_usage_events TO %I', r);
                    EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.resource_usage_events_id_seq TO %I', r);
                END IF;
            END LOOP;
        END $$;
    """)

    # Private server-controlled table for ATLAS_ADMIN_EMAILS bootstrap (inaccessible to runtime/worker)
    op.execute("""
        CREATE TABLE IF NOT EXISTS atlas_security.bootstrap_admin_emails (
            email     TEXT PRIMARY KEY,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("REVOKE ALL ON TABLE atlas_security.bootstrap_admin_emails FROM PUBLIC")

    # Admin/migrator-only sync function (explicitly rejects atlas_runtime and atlas_worker with 42501)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.sync_bootstrap_admin_emails(p_emails TEXT[])
        RETURNS INTEGER
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_role  TEXT := current_user;
            v_count INTEGER := 0;
            v_item  TEXT;
        BEGIN
            IF v_role IN ('atlas_runtime', 'atlas_worker')
               OR (pg_has_role(v_role, 'atlas_runtime', 'MEMBER')
                   AND NOT pg_has_role(v_role, 'atlas_admin', 'MEMBER')
                   AND NOT pg_has_role(v_role, 'atlas_migrator', 'MEMBER')) THEN
                RAISE EXCEPTION 'permission denied for function sync_bootstrap_admin_emails'
                    USING ERRCODE = '42501';
            END IF;

            DELETE FROM atlas_security.bootstrap_admin_emails;
            IF p_emails IS NOT NULL THEN
                FOREACH v_item IN ARRAY p_emails LOOP
                    v_item := lower(trim(COALESCE(v_item, '')));
                    IF v_item <> '' THEN
                        INSERT INTO atlas_security.bootstrap_admin_emails (email, synced_at)
                        VALUES (v_item, pg_catalog.now())
                        ON CONFLICT (email) DO NOTHING;
                    END IF;
                END LOOP;
            END IF;
            SELECT COUNT(*) INTO v_count FROM atlas_security.bootstrap_admin_emails;
            RETURN v_count;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.sync_bootstrap_admin_emails(TEXT[]) FROM PUBLIC")
    op.execute("""
        DO $$
        DECLARE r TEXT;
        BEGIN
            FOREACH r IN ARRAY ARRAY['atlas_admin', 'atlas_migrator'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('GRANT EXECUTE ON FUNCTION atlas_security.sync_bootstrap_admin_emails(TEXT[]) TO %I', r);
                END IF;
            END LOOP;
        END $$;
    """)

    # Update establish_user_context, validate_session, and authenticate_lookup to honor
    # atlas_security.bootstrap_admin_emails for Organization Admin (NEVER platform admin / system).
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.establish_user_context(p_token_hash TEXT)
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_user_id  INTEGER;
            v_org_id   TEXT;
            v_is_admin BOOLEAN;
            v_now_iso  TEXT;
        BEGIN
            PERFORM atlas_security.clear_context();
            IF p_token_hash IS NULL OR length(trim(p_token_hash)) < 16 THEN
                RETURN false;
            END IF;

            v_now_iso := pg_catalog.to_char(
                pg_catalog.now() AT TIME ZONE 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'
            );

            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT
                    u.id,
                    COALESCE(u.org_id, ''),
                    (
                        COALESCE(u.is_platform_admin, 0) = 1
                        OR COALESCE(u.is_org_admin, 0) = 1
                        OR EXISTS (
                            SELECT 1 FROM atlas_security.bootstrap_admin_emails b
                            WHERE b.email = lower(trim(u.email))
                        )
                    )
                INTO v_user_id, v_org_id, v_is_admin
                FROM public.user_sessions s
                JOIN public.users u ON u.id = s.user_id
                WHERE s.token_hash = p_token_hash
                  AND s.revoked_at IS NULL
                  AND (s.expires_at IS NULL OR s.expires_at = '' OR s.expires_at > v_now_iso)
                  AND u.access_revoked_at IS NULL
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;

            IF v_user_id IS NULL THEN
                PERFORM atlas_security.clear_context();
                RETURN false;
            END IF;

            RETURN atlas_security._seal_context(v_org_id, v_user_id, v_is_admin, false);
        END;
        $$;
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.validate_session(p_token_hash TEXT)
        RETURNS TABLE (
            id INTEGER,
            name TEXT,
            email TEXT,
            role TEXT,
            org_id TEXT,
            is_platform_admin INTEGER,
            is_org_admin INTEGER
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_now_iso TEXT;
        BEGIN
            IF p_token_hash IS NULL OR length(trim(p_token_hash)) < 16 THEN
                RETURN;
            END IF;
            v_now_iso := pg_catalog.to_char(
                pg_catalog.now() AT TIME ZONE 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'
            );
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                RETURN QUERY
                SELECT u.id, u.name, u.email, u.role, u.org_id,
                       COALESCE(u.is_platform_admin, 0),
                       CASE
                           WHEN COALESCE(u.is_org_admin, 0) = 1
                             OR EXISTS (
                                 SELECT 1 FROM atlas_security.bootstrap_admin_emails b
                                 WHERE b.email = lower(trim(u.email))
                             )
                           THEN 1
                           ELSE 0
                       END
                FROM public.user_sessions s
                JOIN public.users u ON u.id = s.user_id
                WHERE s.token_hash = p_token_hash
                  AND s.revoked_at IS NULL
                  AND (s.expires_at IS NULL OR s.expires_at = '' OR s.expires_at > v_now_iso)
                  AND u.access_revoked_at IS NULL
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
        END;
        $$;
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.authenticate_lookup(p_email TEXT)
        RETURNS TABLE (
            id INTEGER,
            name TEXT,
            email TEXT,
            password_hash TEXT,
            role TEXT,
            org_id TEXT,
            is_platform_admin INTEGER,
            is_org_admin INTEGER,
            access_revoked_at TEXT
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        BEGIN
            IF p_email IS NULL OR trim(p_email) = '' THEN
                RETURN;
            END IF;
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                RETURN QUERY
                SELECT u.id, u.name, u.email, u.password_hash, u.role, u.org_id,
                       COALESCE(u.is_platform_admin, 0),
                       CASE
                           WHEN COALESCE(u.is_org_admin, 0) = 1
                             OR EXISTS (
                                 SELECT 1 FROM atlas_security.bootstrap_admin_emails b
                                 WHERE b.email = lower(trim(u.email))
                             )
                           THEN 1
                           ELSE 0
                       END,
                       u.access_revoked_at
                FROM public.users u
                WHERE lower(u.email) = lower(trim(p_email))
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
        END;
        $$;
    """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS atlas_security.sync_bootstrap_admin_emails(TEXT[])")
        op.execute("DROP TABLE IF EXISTS atlas_security.bootstrap_admin_emails")
        op.execute("DROP FUNCTION IF EXISTS atlas_security.list_org_active_session_users()")
        op.execute('DROP POLICY IF EXISTS "rls_query_history_admin_select" ON "query_history"')
        op.execute('DROP POLICY IF EXISTS "rls_db_connections_admin_select" ON "database_connections"')
    op.drop_table("resource_usage_events")
    op.drop_table("file_access_grants")
    op.drop_table("org_file_resources")
