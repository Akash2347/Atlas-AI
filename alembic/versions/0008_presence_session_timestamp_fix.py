"""Use authoritative timestamptz comparison for active session presence in list_org_active_session_users.

Revision ID: 0008_presence_session_ts_fix
Revises: 0007_admin_panel_access_usage
Create Date: 2026-12-25
"""
from __future__ import annotations

from alembic import op

revision = "0008_presence_session_ts_fix"
down_revision = "0007_admin_panel_access_usage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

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
        BEGIN
            IF NOT (v_is_sys OR (v_is_adm AND v_org_id <> '')) THEN
                RAISE EXCEPTION 'Administrative permission required' USING ERRCODE = '42501';
            END IF;
            RETURN QUERY
            SELECT DISTINCT s.user_id
            FROM public.user_sessions s
            JOIN public.users u ON u.id = s.user_id
            WHERE (s.revoked_at IS NULL OR trim(s.revoked_at) = '')
              AND (
                  s.expires_at IS NULL
                  OR trim(s.expires_at) = ''
                  OR (
                      s.expires_at ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}'
                      AND s.expires_at::timestamptz > pg_catalog.now()
                  )
              )
              AND (u.access_revoked_at IS NULL OR trim(u.access_revoked_at) = '')
              AND (v_is_sys OR u.org_id = v_org_id);
        END;
        $$;
    """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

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
