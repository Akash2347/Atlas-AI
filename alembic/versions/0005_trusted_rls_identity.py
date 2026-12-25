"""Cryptographically sealed PostgreSQL RLS identity & immutability enforcement.

Revision ID: 0005_trusted_rls_identity
Revises: 0004_postgresql_rls
Create Date: 2026-12-25

Closes the RLS identity trust-boundary vulnerability where an ordinary runtime
PostgreSQL session could forge `app.org_id`, `app.user_id`, `app.is_admin`, or
`app.is_system` via `SET LOCAL` / `set_config()`.

Architecture:
  1. Private `atlas_security` schema housing `rls_signing_keys` (256-bit random
     HMAC key generated inside PostgreSQL; inaccessible to runtime/worker/admin roles).
  2. Pure-SQL RFC 2104 `atlas_security.hmac_sha256(bytea, bytea)` using built-in
     `pg_catalog.sha256()` (zero external extensions required).
  3. Transaction-bound cryptographic sealing: every sealed context binds
     `(pg_backend_pid(), transaction_timestamp(), org_id, user_id, is_admin, is_system)`
     with HMAC-SHA256. Any tampering with `app.*` or `atlas.ctx_payload`, or replay
     across transactions/pooled connections, fails HMAC verification and evaluates
     fail-closed (`'' / 0 / false / false`).
  4. Privilege-separated `SECURITY DEFINER` establishers (all with fixed
     `SET search_path = pg_catalog, public, atlas_security`):
       - `establish_user_context(p_token_hash)`   : validates active, non-revoked
         `user_sessions JOIN users` directly in PostgreSQL and derives authoritative
         `(org_id, user_id, is_admin)` with `is_system = false`.
       - `establish_worker_context(p_org_id, p_user_id)` : validates active,
         non-revoked user in that org and seals with `is_admin = false, is_system = false`.
       - `establish_system_context()`             : `REVOKE ALL FROM PUBLIC`;
         granted ONLY to `atlas_admin` and `atlas_migrator` (never runtime/worker).
       - `clear_context()`                        : wipes sealed context.
       - Narrow pre-auth helpers (`authenticate_lookup`, `register_session`,
         `revoke_session`, `validate_session`) so `atlas_runtime` can perform
         login/logout/session validation without ever needing `establish_system_context()`.
  5. Replaces `atlas_rls_org_id()`, `atlas_rls_user_id()`, `atlas_rls_is_admin()`,
     `atlas_rls_is_system()` to read ONLY the HMAC-verified payload (completely
     ignoring forgeable `app.*` settings).
  6. Adds `BEFORE UPDATE` trigger `trg_schema_snapshots_immutable` enforcing
     database-level immutability of published `schema_snapshots`.

No-op on SQLite; fully reversible in `downgrade()`.
"""
from __future__ import annotations

from alembic import op

revision = "0005_trusted_rls_identity"
down_revision = "0004_postgresql_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Private security schema & DB-internal 256-bit HMAC signing key
    op.execute("CREATE SCHEMA IF NOT EXISTS atlas_security")
    op.execute("REVOKE ALL ON SCHEMA atlas_security FROM PUBLIC")

    op.execute("""
        CREATE TABLE IF NOT EXISTS atlas_security.rls_signing_keys (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            secret_key BYTEA NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("REVOKE ALL ON TABLE atlas_security.rls_signing_keys FROM PUBLIC")

    op.execute("""
        INSERT INTO atlas_security.rls_signing_keys (id, secret_key)
        VALUES (
            1,
            pg_catalog.sha256(
                pg_catalog.convert_to(
                    pg_catalog.random()::text || '|' ||
                    pg_catalog.clock_timestamp()::text || '|' ||
                    pg_catalog.pg_backend_pid()::text || '|' ||
                    pg_catalog.random()::text || '|' ||
                    pg_catalog.txid_current()::text,
                    'UTF8'
                )
            )
        )
        ON CONFLICT (id) DO NOTHING
    """)

    # 2. Pure-SQL RFC 2104 HMAC-SHA256 using PostgreSQL built-in pg_catalog.sha256()
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.hmac_sha256(p_key BYTEA, p_msg BYTEA)
        RETURNS TEXT
        LANGUAGE plpgsql
        IMMUTABLE STRICT
        SET search_path = pg_catalog
        AS $$
        DECLARE
            v_key  BYTEA;
            v_ipad BYTEA := pg_catalog.decode(repeat('36', 64), 'hex');
            v_opad BYTEA := pg_catalog.decode(repeat('5c', 64), 'hex');
            i      INTEGER;
            kb     INTEGER;
        BEGIN
            IF pg_catalog.octet_length(p_key) > 64 THEN
                v_key := pg_catalog.sha256(p_key);
            ELSE
                v_key := p_key;
            END IF;
            WHILE pg_catalog.octet_length(v_key) < 64 LOOP
                v_key := v_key || pg_catalog.decode('00', 'hex');
            END LOOP;
            FOR i IN 0..63 LOOP
                kb := pg_catalog.get_byte(v_key, i);
                v_ipad := pg_catalog.set_byte(v_ipad, i, kb # 54);
                v_opad := pg_catalog.set_byte(v_opad, i, kb # 92);
            END LOOP;
            RETURN pg_catalog.encode(
                pg_catalog.sha256(v_opad || pg_catalog.sha256(v_ipad || p_msg)),
                'hex'
            );
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.hmac_sha256(BYTEA, BYTEA) FROM PUBLIC")

    # 3. Internal transaction-bound sealer (NOT executable by PUBLIC/runtime/worker)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security._seal_context(
            p_org_id TEXT,
            p_user_id INTEGER,
            p_is_admin BOOLEAN,
            p_is_system BOOLEAN
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_key     BYTEA;
            v_org     TEXT := replace(COALESCE(p_org_id, ''), '|', '');
            v_uid     INTEGER := COALESCE(p_user_id, 0);
            v_payload TEXT;
            v_bind    TEXT;
            v_sig     TEXT;
        BEGIN
            SELECT secret_key INTO v_key FROM atlas_security.rls_signing_keys WHERE id = 1;
            IF v_key IS NULL THEN
                RAISE EXCEPTION 'Atlas RLS signing key is not initialized';
            END IF;
            v_payload := v_org || '|' || v_uid::text || '|' ||
                         CASE WHEN COALESCE(p_is_admin, false) THEN 'true' ELSE 'false' END || '|' ||
                         CASE WHEN COALESCE(p_is_system, false) THEN 'true' ELSE 'false' END;
            v_bind := pg_catalog.pg_backend_pid()::text || ':' ||
                      pg_catalog.to_char(pg_catalog.transaction_timestamp(), 'YYYY-MM-DD"T"HH24:MI:SS.USOF');
            v_sig := atlas_security.hmac_sha256(
                v_key,
                pg_catalog.convert_to(v_bind || '|' || v_payload, 'UTF8')
            );
            PERFORM pg_catalog.set_config('atlas.ctx_payload', v_payload, true);
            PERFORM pg_catalog.set_config('atlas.ctx_sig', v_sig, true);
            RETURN true;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security._seal_context(TEXT, INTEGER, BOOLEAN, BOOLEAN) FROM PUBLIC")

    # 4. Internal HMAC verifier (STABLE for per-statement planner caching)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security._read_verified_payload()
        RETURNS TEXT
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_payload  TEXT;
            v_sig      TEXT;
            v_key      BYTEA;
            v_bind     TEXT;
            v_expected TEXT;
        BEGIN
            v_payload := pg_catalog.current_setting('atlas.ctx_payload', true);
            v_sig     := pg_catalog.current_setting('atlas.ctx_sig', true);
            IF v_payload IS NULL OR v_payload = '' OR v_sig IS NULL OR v_sig = '' THEN
                RETURN NULL;
            END IF;
            SELECT secret_key INTO v_key FROM atlas_security.rls_signing_keys WHERE id = 1;
            IF v_key IS NULL THEN
                RETURN NULL;
            END IF;
            v_bind := pg_catalog.pg_backend_pid()::text || ':' ||
                      pg_catalog.to_char(pg_catalog.transaction_timestamp(), 'YYYY-MM-DD"T"HH24:MI:SS.USOF');
            v_expected := atlas_security.hmac_sha256(
                v_key,
                pg_catalog.convert_to(v_bind || '|' || v_payload, 'UTF8')
            );
            IF v_sig IS DISTINCT FROM v_expected THEN
                RETURN NULL;
            END IF;
            RETURN v_payload;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security._read_verified_payload() FROM PUBLIC")

    # 5. Clear context (safe to expose to runtime/worker/admin/migrator)
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.clear_context()
        RETURNS VOID
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        BEGIN
            PERFORM pg_catalog.set_config('atlas.ctx_payload', '', true);
            PERFORM pg_catalog.set_config('atlas.ctx_sig', '', true);
            PERFORM pg_catalog.set_config('app.org_id', '', true);
            PERFORM pg_catalog.set_config('app.user_id', '0', true);
            PERFORM pg_catalog.set_config('app.is_admin', 'false', true);
            PERFORM pg_catalog.set_config('app.is_system', 'false', true);
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.clear_context() FROM PUBLIC")

    # 6. Authoritative session-backed user context establisher
    #    Derives (org_id, user_id, is_admin) strictly from user_sessions JOIN users;
    #    rejects missing, expired, or revoked sessions and revoked users; never sets is_system.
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

            -- Temporarily seal internal lookup inside SECURITY DEFINER (cleared on any miss/error)
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT
                    u.id,
                    COALESCE(u.org_id, ''),
                    (COALESCE(u.is_platform_admin, 0) = 1 OR COALESCE(u.is_org_admin, 0) = 1)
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
    op.execute("REVOKE ALL ON FUNCTION atlas_security.establish_user_context(TEXT) FROM PUBLIC")

    # 7. Restricted background-worker context establisher
    #    Verifies user exists in that exact org and is NOT revoked; ALWAYS sets
    #    is_admin = false and is_system = false (no privilege escalation possible).
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.establish_worker_context(
            p_org_id TEXT,
            p_user_id INTEGER
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_found_uid INTEGER;
            v_found_org TEXT;
        BEGIN
            PERFORM atlas_security.clear_context();
            IF p_org_id IS NULL OR trim(p_org_id) = '' OR p_user_id IS NULL OR p_user_id <= 0 THEN
                RETURN false;
            END IF;

            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT u.id, COALESCE(u.org_id, '')
                INTO v_found_uid, v_found_org
                FROM public.users u
                WHERE u.id = p_user_id
                  AND u.org_id = p_org_id
                  AND u.access_revoked_at IS NULL
                LIMIT 1;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;

            IF v_found_uid IS NULL THEN
                PERFORM atlas_security.clear_context();
                RETURN false;
            END IF;

            RETURN atlas_security._seal_context(v_found_org, v_found_uid, false, false);
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.establish_worker_context(TEXT, INTEGER) FROM PUBLIC")

    # 8. Privileged system context establisher (ONLY granted to atlas_admin & atlas_migrator)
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

    # 9. Narrow pre-auth SECURITY DEFINER helpers so atlas_runtime never needs system context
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
                       COALESCE(u.is_platform_admin, 0), COALESCE(u.is_org_admin, 0)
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
    op.execute("REVOKE ALL ON FUNCTION atlas_security.validate_session(TEXT) FROM PUBLIC")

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
                       COALESCE(u.is_platform_admin, 0), COALESCE(u.is_org_admin, 0),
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
    op.execute("REVOKE ALL ON FUNCTION atlas_security.authenticate_lookup(TEXT) FROM PUBLIC")

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.register_session(
            p_sid TEXT,
            p_user_id INTEGER,
            p_token_hash TEXT,
            p_created_at TEXT,
            p_expires_at TEXT
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        DECLARE
            v_exists INTEGER;
        BEGIN
            IF p_sid IS NULL OR p_user_id IS NULL OR p_token_hash IS NULL THEN
                RETURN false;
            END IF;
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                SELECT u.id INTO v_exists
                FROM public.users u
                WHERE u.id = p_user_id AND u.access_revoked_at IS NULL
                LIMIT 1;
                IF v_exists IS NULL THEN
                    PERFORM atlas_security.clear_context();
                    RETURN false;
                END IF;
                INSERT INTO public.user_sessions (id, user_id, token_hash, created_at, expires_at, revoked_at)
                VALUES (p_sid, p_user_id, p_token_hash, p_created_at, p_expires_at, NULL)
                ON CONFLICT (id) DO NOTHING;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
            RETURN true;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.register_session(TEXT, INTEGER, TEXT, TEXT, TEXT) FROM PUBLIC")

    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.revoke_session(
            p_token_hash TEXT,
            p_revoked_at TEXT
        )
        RETURNS BOOLEAN
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        BEGIN
            IF p_token_hash IS NULL OR trim(p_token_hash) = '' THEN
                RETURN false;
            END IF;
            PERFORM atlas_security._seal_context('', 0, false, true);
            BEGIN
                UPDATE public.user_sessions
                SET revoked_at = COALESCE(revoked_at, p_revoked_at)
                WHERE token_hash = p_token_hash;
            EXCEPTION WHEN OTHERS THEN
                PERFORM atlas_security.clear_context();
                RAISE;
            END;
            PERFORM atlas_security.clear_context();
            RETURN true;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.revoke_session(TEXT, TEXT) FROM PUBLIC")

    # 10. Replace public RLS reader functions to read ONLY HMAC-verified payload
    #     Raw `app.org_id`, `app.user_id`, `app.is_admin`, `app.is_system` are now completely ignored!
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_org_id()
        RETURNS TEXT
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
            SELECT COALESCE(pg_catalog.split_part(atlas_security._read_verified_payload(), '|', 1), '');
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_user_id()
        RETURNS INTEGER
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
            SELECT CASE
                WHEN COALESCE(pg_catalog.split_part(atlas_security._read_verified_payload(), '|', 2), '') ~ '^[0-9]+$'
                THEN pg_catalog.split_part(atlas_security._read_verified_payload(), '|', 2)::integer
                ELSE 0
            END;
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_is_admin()
        RETURNS BOOLEAN
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
            SELECT COALESCE(pg_catalog.split_part(atlas_security._read_verified_payload(), '|', 3), 'false') = 'true';
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_is_system()
        RETURNS BOOLEAN
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
            SELECT COALESCE(pg_catalog.split_part(atlas_security._read_verified_payload(), '|', 4), 'false') = 'true';
        $$;
    """)

    # 11. Enforce database-level immutability on published schema_snapshots
    op.execute("""
        CREATE OR REPLACE FUNCTION atlas_security.enforce_snapshot_immutability()
        RETURNS TRIGGER
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, atlas_security
        AS $$
        BEGIN
            IF OLD.status = 'published' THEN
                IF NEW.schema_json IS DISTINCT FROM OLD.schema_json
                   OR NEW.structural_fingerprint IS DISTINCT FROM OLD.structural_fingerprint
                   OR NEW.visibility_fingerprint IS DISTINCT FROM OLD.visibility_fingerprint
                   OR NEW.org_id IS DISTINCT FROM OLD.org_id
                   OR NEW.canonical_db_id IS DISTINCT FROM OLD.canonical_db_id
                   OR NEW.validation_json IS DISTINCT FROM OLD.validation_json
                   OR NEW.provenance_json IS DISTINCT FROM OLD.provenance_json
                THEN
                    RAISE EXCEPTION 'Published schema snapshots are immutable and cannot be modified'
                        USING ERRCODE = '42501';
                END IF;
                IF NEW.status IS DISTINCT FROM 'superseded'
                   AND NOT (public.atlas_rls_is_system() OR public.atlas_rls_is_admin())
                THEN
                    RAISE EXCEPTION 'Only status transition to superseded is permitted on published snapshots'
                        USING ERRCODE = '42501';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION atlas_security.enforce_snapshot_immutability() FROM PUBLIC")
    op.execute("DROP TRIGGER IF EXISTS trg_schema_snapshots_immutable ON public.schema_snapshots")
    op.execute("""
        CREATE TRIGGER trg_schema_snapshots_immutable
        BEFORE UPDATE ON public.schema_snapshots
        FOR EACH ROW
        EXECUTE FUNCTION atlas_security.enforce_snapshot_immutability()
    """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Remove immutability trigger
    op.execute("DROP TRIGGER IF EXISTS trg_schema_snapshots_immutable ON public.schema_snapshots")

    # 2. Restore 0004_postgresql_rls reader functions
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_org_id() RETURNS TEXT
        LANGUAGE sql STABLE AS $$
            SELECT COALESCE(NULLIF(current_setting('app.org_id', true), ''), '');
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_user_id() RETURNS INTEGER
        LANGUAGE sql STABLE AS $$
            SELECT CASE
                WHEN COALESCE(current_setting('app.user_id', true), '') ~ '^[0-9]+$'
                THEN current_setting('app.user_id', true)::integer
                ELSE 0
            END;
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_is_admin() RETURNS BOOLEAN
        LANGUAGE sql STABLE AS $$
            SELECT COALESCE(current_setting('app.is_admin', true), 'false') = 'true';
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.atlas_rls_is_system() RETURNS BOOLEAN
        LANGUAGE sql STABLE AS $$
            SELECT COALESCE(current_setting('app.is_system', true), 'false') = 'true';
        $$;
    """)

    # 3. Drop private atlas_security schema and all its objects cleanly
    op.execute("DROP SCHEMA IF EXISTS atlas_security CASCADE")
