-- =============================================================================
-- Atlas AI — PostgreSQL Role Separation & Least-Privilege Provisioning Script
-- Run as a PostgreSQL superuser / CREATEROLE DBA against the `atlas_ai` database
-- AFTER applying Alembic migration `0006_worker_job_and_auth_rls`.
--
-- Roles provisioned (all NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT):
--   1. atlas_migrator : Table & function owner, Alembic DDL role (migrations ONLY).
--   2. atlas_runtime  : FastAPI application role (non-owner, DML + session auth ONLY).
--   3. atlas_worker   : Restricted background-worker role (non-owner, DML + job-token context ONLY).
--   4. atlas_admin    : Explicit administrative role (non-owner, system context allowed).
--
-- Security guarantees enforced by this script:
--   - `atlas_runtime` NEVER owns tables, NEVER reads `rls_signing_keys` or
--     `worker_job_authorizations`, and NEVER executes `establish_system_context()`
--     or `establish_worker_context()`.
--   - `atlas_worker` NEVER owns tables, NEVER executes `establish_system_context()`
--     or `establish_worker_context(org_id, user_id)` — it can ONLY establish context
--     via `establish_worker_job_context(job_id, job_token_hash)` for an explicitly
--     authorized, active, unexpired job!
--   - `atlas_admin` is isolated from `atlas_runtime` and `atlas_worker` (`NOINHERIT`,
--     zero role membership grants).
-- =============================================================================

-- 1. Create dedicated roles idempotently
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_migrator') THEN
        CREATE ROLE atlas_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_runtime') THEN
        CREATE ROLE atlas_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_worker') THEN
        CREATE ROLE atlas_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_admin') THEN
        CREATE ROLE atlas_admin LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
    END IF;
END
$$;

ALTER ROLE atlas_migrator NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
ALTER ROLE atlas_runtime  NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
ALTER ROLE atlas_worker   NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
ALTER ROLE atlas_admin    NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;

-- Ensure zero cross-role inheritance
DO $$
BEGIN
    REVOKE atlas_migrator FROM atlas_runtime, atlas_worker, atlas_admin;
    REVOKE atlas_admin    FROM atlas_runtime, atlas_worker;
    REVOKE atlas_runtime  FROM atlas_worker;
    REVOKE atlas_worker   FROM atlas_runtime;
EXCEPTION WHEN OTHERS THEN
    NULL;
END
$$;

-- 2. Transfer ownership of all public tables, sequences, atlas_security schema,
--    internal security tables, and SECURITY DEFINER functions to `atlas_migrator`
ALTER SCHEMA atlas_security OWNER TO atlas_migrator;

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO atlas_migrator', r.tablename);
    END LOOP;
    FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER SEQUENCE public.%I OWNER TO atlas_migrator', r.sequencename);
    END LOOP;
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'atlas_security' LOOP
        EXECUTE format('ALTER TABLE atlas_security.%I OWNER TO atlas_migrator', r.tablename);
    END LOOP;
    FOR r IN
        SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid) AS args
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname IN ('public', 'atlas_security')
          AND (p.proname LIKE 'atlas_rls_%' OR n.nspname = 'atlas_security')
    LOOP
        EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO atlas_migrator', r.nspname, r.proname, r.args);
    END LOOP;
END
$$;

-- 3. Lock down schema & private security table privileges
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA atlas_security FROM PUBLIC, atlas_runtime, atlas_worker, atlas_admin;
REVOKE ALL ON TABLE atlas_security.rls_signing_keys FROM PUBLIC, atlas_runtime, atlas_worker, atlas_admin;
REVOKE ALL ON TABLE atlas_security.worker_job_authorizations FROM PUBLIC, atlas_runtime, atlas_worker, atlas_admin;

GRANT USAGE ON SCHEMA public TO atlas_runtime, atlas_worker, atlas_admin;
GRANT USAGE, CREATE ON SCHEMA public TO atlas_migrator;
GRANT USAGE ON SCHEMA atlas_security TO atlas_runtime, atlas_worker, atlas_admin, atlas_migrator;

-- 4. DML privileges on public tables & sequences (NO DDL for runtime/worker/admin)
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO atlas_runtime, atlas_worker, atlas_admin;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO atlas_runtime, atlas_worker, atlas_admin;
-- Restrict alembic_version: runtime & worker may NEVER mutate migration state
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE public.alembic_version FROM atlas_runtime, atlas_worker;
GRANT SELECT ON TABLE public.alembic_version TO atlas_runtime, atlas_worker, atlas_admin;
GRANT ALL ON TABLE public.alembic_version TO atlas_migrator;

-- 5. Least-privilege EXECUTE grants on RLS & auth functions
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA atlas_security FROM PUBLIC, atlas_runtime, atlas_worker, atlas_admin;

-- Public HMAC-verifying readers (safe, read-only, tamper-proof)
GRANT EXECUTE ON FUNCTION
    public.atlas_rls_org_id(),
    public.atlas_rls_user_id(),
    public.atlas_rls_is_admin(),
    public.atlas_rls_is_system()
TO atlas_runtime, atlas_worker, atlas_admin, atlas_migrator;

-- atlas_runtime: ONLY session-verified user context, narrow pre-auth helpers, and self-scoped job issuance
-- PROHIBITED: establish_system_context(), establish_worker_context(), issue_admin_worker_job_token()
GRANT EXECUTE ON FUNCTION
    atlas_security.establish_user_context(TEXT),
    atlas_security.clear_context(),
    atlas_security.register_user(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT),
    atlas_security.authenticate_lookup(TEXT),
    atlas_security.upgrade_password_hash(INTEGER, TEXT, TEXT),
    atlas_security.register_session(TEXT, INTEGER, TEXT, TEXT, TEXT),
    atlas_security.revoke_session(TEXT, TEXT),
    atlas_security.revoke_session_with_tombstone(TEXT, TEXT, INTEGER),
    atlas_security.is_session_revoked(TEXT),
    atlas_security.validate_session(TEXT),
    atlas_security.issue_worker_job_token(TEXT, TEXT, TEXT, INTEGER),
    atlas_security.revoke_worker_job(TEXT)
TO atlas_runtime;

-- atlas_worker: ONLY job-token-authorized context, job completion, and clear_context
-- PROHIBITED: establish_system_context(), establish_worker_context(org_id, user_id), auth helpers
GRANT EXECUTE ON FUNCTION
    atlas_security.establish_worker_job_context(TEXT, TEXT),
    atlas_security.complete_worker_job(TEXT, TEXT),
    atlas_security.clear_context()
TO atlas_worker;

-- atlas_admin: Explicit administrative operations (authorized system context + admin job issuance)
GRANT EXECUTE ON FUNCTION
    atlas_security.establish_system_context(),
    atlas_security.establish_user_context(TEXT),
    atlas_security.establish_worker_context(TEXT, INTEGER),
    atlas_security.establish_worker_job_context(TEXT, TEXT),
    atlas_security.issue_admin_worker_job_token(TEXT, TEXT, INTEGER, TEXT, TEXT, INTEGER),
    atlas_security.revoke_worker_job(TEXT),
    atlas_security.clear_context(),
    atlas_security.validate_session(TEXT),
    atlas_security.authenticate_lookup(TEXT),
    atlas_security.register_session(TEXT, INTEGER, TEXT, TEXT, TEXT),
    atlas_security.revoke_session(TEXT, TEXT),
    atlas_security.revoke_session_with_tombstone(TEXT, TEXT, INTEGER),
    atlas_security.is_session_revoked(TEXT)
TO atlas_admin;

-- 6. Default privileges for future migrations run by `atlas_migrator`
ALTER DEFAULT PRIVILEGES FOR ROLE atlas_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO atlas_runtime, atlas_worker, atlas_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE atlas_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO atlas_runtime, atlas_worker, atlas_admin;

-- 7. Safe de-escalation of legacy `atlas_app` role (run AFTER cutting over FastAPI -> atlas_runtime,
--    workers -> atlas_worker, Alembic -> atlas_migrator and verifying live traffic):
--
-- REVOKE ALL ON SCHEMA atlas_security FROM atlas_app;
-- REVOKE ALL ON TABLE atlas_security.rls_signing_keys FROM atlas_app;
-- REVOKE ALL ON TABLE atlas_security.worker_job_authorizations FROM atlas_app;
-- REVOKE ALL ON ALL FUNCTIONS IN SCHEMA atlas_security FROM atlas_app;
-- REVOKE CREATE ON SCHEMA public FROM atlas_app;
-- ALTER ROLE atlas_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
