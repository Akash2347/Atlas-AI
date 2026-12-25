"""Job-scoped worker authorization, hardened system-context guard, and pre-auth helpers.

Revision ID: 0006_worker_job_auth_and_auth_helpers
Revises: 0005_trusted_rls_identity
Create Date: 2026-12-25

Closes the two remaining RLS trust-boundary gaps from 0005:
  1. Worker Identity Impersonation:
     - Introduces `atlas_security.worker_job_authorizations` (private, non-readable by runtime/worker).
     - Authenticated users (`atlas_runtime`) can issue single-job tokens ONLY for their own
       verified `(org_id, user_id)` via `atlas_security.issue_worker_job_token(...)`.
     - Background workers (`atlas_worker`) MUST authenticate via
       `atlas_security.establish_worker_job_context(p_job_id, p_job_token_hash)` which verifies
       active, unexpired, unrevoked, uncompleted job authorization + non-revoked user, and seals
       strictly `(j.org_id, j.user_id, is_admin=false, is_system=false)`.
     - Workers can NO LONGER pick arbitrary `(org_id, user_id)` pairs.
  2. Complete Pre-Auth Helper Coverage (zero `db_system_context()` needed in `atlas_runtime`):
     - `atlas_security.register_user(...)`: atomic signup (first-user detection + org_default + insert).
     - `atlas_security.upgrade_password_hash(uid, old_hash, new_hash)`: CAS password-hash rehash.
     - `atlas_security.revoke_session_with_tombstone(token_hash, revoked_at, user_id)`: logout + tombstone.
     - `atlas_security.is_session_revoked(token_hash)`: narrow boolean revocation check.
  3. Dual Enforcement on `atlas_security.establish_system_context()`:
     - Adds an internal role-membership guard rejecting `atlas_runtime` / `atlas_worker` with
       SQLSTATE `42501` in addition to PostgreSQL `REVOKE EXECUTE` ACLs.

No-op on SQLite; fully reversible in `downgrade()`.
"""
from __future__ import annotations

from alembic import op

revision = "0006_worker_job_and_auth_rls"
down_revision = "0005_trusted_rls_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Private table for cryptographically authorized background worker jobs
    op.execute("""
        CREATE TABLE IF NOT EXISTS atlas_security.worker_job_authorizations (
            job_id            TEXT PRIMARY KEY,
            org_id            TEXT NOT NULL,
            user_id           INTEGER NOT NULL,
            job_scope         TEXT NOT NULL,
            job_token_hash    TEXT NOT NULL UNIQUE,
            issued_by_user_id INTEGER NOT NULL,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at        TIMESTAMPTZ NOT NULL,
            revoked_at        TIMESTAMPTZ,
            completed_at      TIMESTAMPTZ
        )
    """)
    op.execute("REVOKE ALL ON TABLE atlas_security.worker_job_authorizations FROM PUBLIC")
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_worker_job_auth_org_user
        ON atlas_security.worker_job_authorizations (org_id, user_id)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_worker_job_auth_expires
        ON atlas_security.worker_job_authorizations (expires_at)
    """)

    # 2. Issue a single-job authorization token strictly scoped to the caller's OWN verified identity
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.issue_worker_job_token(
            p_job_id TEXT,
            p_job_scope TEXT,
            p_job_token_hash TEXT,
            p_ttl_seconds INTEGER DEFAULT 3600
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_org_id TEXT;
            v_uid    INTEGER;
            v_ttl    INTEGER;
        BEGIN
            IF p_job_id IS NULL OR trim(p_job_id) = ''
               OR p_job_scope IS NULL OR trim(p_job_scope) = ''
               OR p_job_token_hash IS NULL OR length(trim(p_job_token_hash)) < 32 THEN
                RETURN false;
            END IF;

            -- Caller MUST have an active, HMAC-verified identity; cannot issue for anyone else!
            v_org_id := public.atlas_rls_org_id();
            v_uid    := public.atlas_rls_user_id();
            IF v_org_id = '' OR v_uid <= 0 THEN
                RETURN false;
            END IF;

            v_ttl := GREATEST(30, LEAST(COALESCE(p_ttl_seconds, 3600), 86400));

            INSERT INTO atlas_security.worker_job_authorizations (
                job_id, org_id, user_id, job_scope, job_token_hash,
                issued_by_user_id, expires_at
            )
            VALUES (
                trim(p_job_id), v_org_id, v_uid, trim(p_job_scope), trim(p_job_token_hash),
                v_uid, pg_catalog.now() + pg_catalog.make_interval(secs => v_ttl)
            );
            RETURN true;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.issue_worker_job_token(TEXT, TEXT, TEXT, INTEGER) FROM PUBLIC")

    # 3. Admin-only job issuance for explicitly scheduled background jobs
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.issue_admin_worker_job_token(
            p_job_id TEXT,
            p_org_id TEXT,
            p_user_id INTEGER,
            p_job_scope TEXT,
            p_job_token_hash TEXT,
            p_ttl_seconds INTEGER DEFAULT 3600
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_caller_uid INTEGER;
            v_is_sys     BOOLEAN;
            v_is_adm     BOOLEAN;
            v_caller_org TEXT;
            v_exists     INTEGER;
            v_ttl        INTEGER;
        BEGIN
            IF p_job_id IS NULL OR trim(p_job_id) = ''
               OR p_org_id IS NULL OR trim(p_org_id) = ''
               OR p_user_id IS NULL OR p_user_id <= 0
               OR p_job_scope IS NULL OR trim(p_job_scope) = ''
               OR p_job_token_hash IS NULL OR length(trim(p_job_token_hash)) < 32 THEN
                RETURN false;
            END IF;

            v_is_sys     := public.atlas_rls_is_system();
            v_is_adm     := public.atlas_rls_is_admin();
            v_caller_org := public.atlas_rls_org_id();
            v_caller_uid := public.atlas_rls_user_id();

            IF NOT (v_is_sys OR (v_is_adm AND v_caller_org = trim(p_org_id))) THEN
                RAISE EXCEPTION 'Unauthorized worker job issuance' USING ERRCODE = '42501';
            END IF;

            -- Verify target employee belongs to target org and is not revoked
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT u.id INTO v_exists
                FROM public.users u
                WHERE u.id = p_user_id
                  AND u.org_id = trim(p_org_id)
                  AND u.access_revoked_at IS NULL
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            -- Restore caller context
            PERFORM atlas_security._seal_context(v_caller_org, v_caller_uid, v_is_adm, v_is_sys);

            IF v_exists IS NULL THEN
                RETURN false;
            END IF;

            v_ttl := GREATEST(30, LEAST(COALESCE(p_ttl_seconds, 3600), 86400));
            INSERT INTO atlas_security.worker_job_authorizations (
                job_id, org_id, user_id, job_scope, job_token_hash,
                issued_by_user_id, expires_at
            )
            VALUES (
                trim(p_job_id), trim(p_org_id), p_user_id, trim(p_job_scope), trim(p_job_token_hash),
                v_caller_uid, pg_catalog.now() + pg_catalog.make_interval(secs => v_ttl)
            );
            RETURN true;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.issue_admin_worker_job_token(TEXT, TEXT, INTEGER, TEXT, TEXT, INTEGER) FROM PUBLIC")

    # 4. Job-authorized worker context establisher (replaces arbitrary org_id/user_id selection!)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.establish_worker_job_context(
            p_job_id TEXT,
            p_job_token_hash TEXT
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_org_id TEXT;
            v_uid    INTEGER;
            v_scope  TEXT;
        BEGIN
            PERFORM atlas_security.clear_context();
            PERFORM pg_catalog.set_config('atlas.ctx_job_id', '', true);
            PERFORM pg_catalog.set_config('atlas.ctx_job_scope', '', true);

            IF p_job_id IS NULL OR trim(p_job_id) = ''
               OR p_job_token_hash IS NULL OR length(trim(p_job_token_hash)) < 32 THEN
                RETURN false;
            END IF;

            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT j.org_id, j.user_id, j.job_scope
                INTO v_org_id, v_uid, v_scope
                FROM atlas_security.worker_job_authorizations j
                JOIN public.users u ON u.id = j.user_id AND u.org_id = j.org_id
                WHERE j.job_id = trim(p_job_id)
                  AND j.job_token_hash = trim(p_job_token_hash)
                  AND j.revoked_at IS NULL
                  AND j.completed_at IS NULL
                  AND j.expires_at > pg_catalog.now()
                  AND u.access_revoked_at IS NULL
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;

            IF v_uid IS NULL OR v_org_id IS NULL OR v_org_id = '' THEN
                PERFORM atlas_security.clear_context();
                RETURN false;
            END IF;

            PERFORM pg_catalog.set_config('atlas.ctx_job_id', trim(p_job_id), true);
            PERFORM pg_catalog.set_config('atlas.ctx_job_scope', v_scope, true);
            -- Workers ALWAYS receive is_admin=false, is_system=false
            RETURN atlas_security._seal_context(v_org_id, v_uid, false, false);
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.establish_worker_job_context(TEXT, TEXT) FROM PUBLIC")

    # 5. Complete / revoke worker job authorization
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.complete_worker_job(
            p_job_id TEXT,
            p_job_token_hash TEXT
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_rc INTEGER;
        BEGIN
            IF p_job_id IS NULL OR p_job_token_hash IS NULL THEN
                RETURN false;
            END IF;
            UPDATE atlas_security.worker_job_authorizations
            SET completed_at = COALESCE(completed_at, pg_catalog.now())
            WHERE job_id = trim(p_job_id)
              AND job_token_hash = trim(p_job_token_hash)
              AND completed_at IS NULL;
            GET DIAGNOSTICS v_rc = ROW_COUNT;
            RETURN v_rc > 0;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.complete_worker_job(TEXT, TEXT) FROM PUBLIC")

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.revoke_worker_job(p_job_id TEXT)
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_rc         INTEGER;
            v_is_sys     BOOLEAN := public.atlas_rls_is_system();
            v_is_adm     BOOLEAN := public.atlas_rls_is_admin();
            v_caller_org TEXT    := public.atlas_rls_org_id();
            v_caller_uid INTEGER := public.atlas_rls_user_id();
        BEGIN
            IF p_job_id IS NULL OR trim(p_job_id) = '' THEN
                RETURN false;
            END IF;
            UPDATE atlas_security.worker_job_authorizations
            SET revoked_at = COALESCE(revoked_at, pg_catalog.now())
            WHERE job_id = trim(p_job_id)
              AND (
                  v_is_sys
                  OR (v_is_adm AND org_id = v_caller_org)
                  OR (user_id = v_caller_uid AND org_id = v_caller_org)
              );
            GET DIAGNOSTICS v_rc = ROW_COUNT;
            RETURN v_rc > 0;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.revoke_worker_job(TEXT) FROM PUBLIC")

    # 6. Dual enforcement on establish_system_context():
    #    Even if a DBA misconfigures EXECUTE grants, runtime/worker roles are rejected inside the function!
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.establish_system_context()
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_caller    NAME := session_user;
            v_is_super  BOOLEAN;
            v_has_roles BOOLEAN;
        BEGIN
            SELECT rolsuper INTO v_is_super FROM pg_catalog.pg_roles WHERE rolname = v_caller;
            SELECT EXISTS(
                SELECT 1 FROM pg_catalog.pg_roles WHERE rolname IN ('atlas_admin', 'atlas_migrator')
            ) INTO v_has_roles;

            IF v_has_roles AND NOT COALESCE(v_is_super, false) THEN
                IF NOT (
                    pg_catalog.pg_has_role(v_caller, 'atlas_admin', 'MEMBER')
                    OR pg_catalog.pg_has_role(v_caller, 'atlas_migrator', 'MEMBER')
                ) THEN
                    RAISE EXCEPTION 'Role % is not authorized to establish system RLS context', v_caller
                        USING ERRCODE = '42501';
                END IF;
            END IF;

            -- Also explicitly block atlas_runtime and atlas_worker regardless of deployment state
            IF v_caller IN ('atlas_runtime', 'atlas_worker') THEN
                RAISE EXCEPTION 'Role % is prohibited from establishing system RLS context', v_caller
                    USING ERRCODE = '42501';
            END IF;

            RETURN atlas_security._seal_context('', 0, true, true);
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.establish_system_context() FROM PUBLIC")

    # 7. Complete narrow pre-auth SECURITY DEFINER helpers for atlas_runtime (zero db_system_context needed!)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.register_user(
            p_name TEXT,
            p_email TEXT,
            p_password_hash TEXT,
            p_sql_provider TEXT,
            p_sql_model TEXT,
            p_now_iso TEXT
        )
        RETURNS TABLE (
            user_id INTEGER,
            role TEXT,
            org_id TEXT,
            is_first BOOLEAN
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_count      BIGINT;
            v_is_first   BOOLEAN;
            v_role       TEXT;
            v_org_id     TEXT := 'org_default';
            v_new_uid    INTEGER;
        BEGIN
            IF p_name IS NULL OR trim(p_name) = ''
               OR p_email IS NULL OR trim(p_email) = ''
               OR p_password_hash IS NULL OR trim(p_password_hash) = '' THEN
                RAISE EXCEPTION 'Invalid user registration parameters';
            END IF;

            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT COUNT(*) INTO v_count FROM public.users;
                v_is_first := (v_count = 0);
                v_role := CASE WHEN v_is_first THEN 'admin' ELSE 'analyst' END;

                INSERT INTO public.organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at)
                VALUES (v_org_id, 'Default Workspace', 'default-workspace', 0, '{}', p_now_iso, p_now_iso)
                ON CONFLICT (id) DO NOTHING;

                INSERT INTO public.users (
                    name, email, password_hash, role, created_at,
                    sql_provider, sql_model, org_id, is_platform_admin, is_org_admin
                )
                VALUES (
                    trim(p_name), lower(trim(p_email)), p_password_hash, v_role, p_now_iso,
                    p_sql_provider, p_sql_model, v_org_id,
                    CASE WHEN v_is_first THEN 1 ELSE 0 END,
                    CASE WHEN v_is_first THEN 1 ELSE 0 END
                )
                RETURNING id INTO v_new_uid;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();

            RETURN QUERY SELECT v_new_uid, v_role, v_org_id, v_is_first;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.register_user(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC")

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.upgrade_password_hash(
            p_user_id INTEGER,
            p_old_hash TEXT,
            p_new_hash TEXT
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_rc INTEGER;
        BEGIN
            IF p_user_id IS NULL OR p_user_id <= 0
               OR p_old_hash IS NULL OR p_new_hash IS NULL THEN
                RETURN false;
            END IF;
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                UPDATE public.users
                SET password_hash = p_new_hash
                WHERE id = p_user_id AND password_hash = p_old_hash;
                GET DIAGNOSTICS v_rc = ROW_COUNT;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
            RETURN v_rc > 0;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.upgrade_password_hash(INTEGER, TEXT, TEXT) FROM PUBLIC")

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.revoke_session_with_tombstone(
            p_token_hash TEXT,
            p_revoked_at TEXT,
            p_user_id INTEGER DEFAULT NULL
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_rc     INTEGER;
            v_exists INTEGER;
        BEGIN
            IF p_token_hash IS NULL OR trim(p_token_hash) = '' THEN
                RETURN false;
            END IF;
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                UPDATE public.user_sessions
                SET revoked_at = COALESCE(revoked_at, p_revoked_at)
                WHERE token_hash = p_token_hash AND revoked_at IS NULL;
                GET DIAGNOSTICS v_rc = ROW_COUNT;

                IF v_rc = 0 AND p_user_id IS NOT NULL THEN
                    SELECT 1 INTO v_exists FROM public.user_sessions WHERE token_hash = p_token_hash LIMIT 1;
                    IF v_exists IS NULL THEN
                        INSERT INTO public.user_sessions (id, user_id, token_hash, created_at, expires_at, revoked_at)
                        VALUES ('revoked-' || left(p_token_hash, 24), p_user_id, p_token_hash, p_revoked_at, p_revoked_at, p_revoked_at)
                        ON CONFLICT (id) DO NOTHING;
                    END IF;
                END IF;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
            RETURN true;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.revoke_session_with_tombstone(TEXT, TEXT, INTEGER) FROM PUBLIC")

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.is_session_revoked(p_token_hash TEXT)
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_revoked TEXT;
        BEGIN
            IF p_token_hash IS NULL OR trim(p_token_hash) = '' THEN
                RETURN true;
            END IF;
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT s.revoked_at INTO v_revoked
                FROM public.user_sessions s
                WHERE s.token_hash = p_token_hash
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
            RETURN (v_revoked IS NOT NULL AND v_revoked <> '');
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.is_session_revoked(TEXT) FROM PUBLIC")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP FUNCTION IF EXISTS atlas_security.is_session_revoked(TEXT)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.revoke_session_with_tombstone(TEXT, TEXT, INTEGER)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.upgrade_password_hash(INTEGER, TEXT, TEXT)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.register_user(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.revoke_worker_job(TEXT)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.complete_worker_job(TEXT, TEXT)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.establish_worker_job_context(TEXT, TEXT)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.issue_admin_worker_job_token(TEXT, TEXT, INTEGER, TEXT, TEXT, INTEGER)")
    op.execute("DROP FUNCTION IF EXISTS atlas_security.issue_worker_job_token(TEXT, TEXT, TEXT, INTEGER)")
    op.execute("DROP TABLE IF EXISTS atlas_security.worker_job_authorizations")

    # Restore 0005 establish_system_context
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.establish_system_context()
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        BEGIN
            RETURN atlas_security._seal_context('', 0, true, true);
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.establish_system_context() FROM PUBLIC")
