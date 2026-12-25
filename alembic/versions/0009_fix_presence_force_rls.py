"""Seal internal lookup inside SECURITY DEFINER list_org_active_session_users for FORCE RLS on user_sessions.

Revision ID: 0009_fix_presence_force_rls
Revises: 0008_presence_session_ts_fix
Create Date: 2026-12-25
"""
from __future__ import annotations

from alembic import op

revision = "0009_fix_presence_force_rls"
down_revision = "0008_presence_session_ts_fix"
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
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_is_sys BOOLEAN := public.atlas_rls_is_system();
            v_is_adm BOOLEAN := public.atlas_rls_is_admin();
            v_org_id TEXT    := public.atlas_rls_org_id();
            v_uid    INTEGER := public.atlas_rls_user_id();
            v_ids    INTEGER[];
        BEGIN
            IF NOT (v_is_sys OR (v_is_adm AND v_org_id <> '')) THEN
                RAISE EXCEPTION 'Administrative permission required' USING ERRCODE = '42501';
            END IF;

            -- user_sessions has FORCE ROW LEVEL SECURITY; temporarily seal internal read
            -- strictly scoped to the verified caller's org, then restore exact caller context.
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT COALESCE(array_agg(DISTINCT s.user_id), ARRAY[]::INTEGER[])
                INTO v_ids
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
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security._seal_context(v_org_id, v_uid, v_is_adm, v_is_sys);
                RAISE;
            END;
            PERFORM atlas_security._seal_context(v_org_id, v_uid, v_is_adm, v_is_sys);

            RETURN QUERY SELECT unnest(v_ids);
        END;
        $$;
    """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # Revert to 0008 definition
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
