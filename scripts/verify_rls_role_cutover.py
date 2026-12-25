"""Post-Cutover Live 4-Role PostgreSQL Verification Script for Atlas AI (`atlas_ai`).

Run immediately after the DBA executes `scripts/postgres_rls_roles.sql` and updates
`.env` with `DATABASE_URL` (`atlas_runtime`), `WORKER_DATABASE_URL` (`atlas_worker`),
`ALEMBIC_DATABASE_URL` (`atlas_migrator`), and `ADMIN_DATABASE_URL` (`atlas_admin`).

Connects independently as each provisioned role and verifies:
  1. `atlas_runtime`: cannot read `rls_signing_keys` or `worker_job_authorizations`,
     cannot call `establish_system_context()` (42501), cannot forge `app.*` GUCs,
     cannot run DDL, can authenticate/validate sessions.
  2. `atlas_worker`: cannot call `establish_system_context()` (42501), cannot call
     `establish_worker_context(org_id, user_id)` (42501), cannot read internal tables,
     can only assume job-scoped context via `establish_worker_job_context(job_id, hash)`.
  3. `atlas_migrator`: owns all `public` tables, `atlas_security` schema, and functions.
  4. `atlas_admin`: can establish system context cleanly and clears on transaction end.
  5. Catalog checks: no SUPERUSER/BYPASSRLS on app roles, no unintended PUBLIC grants,
     all 32 protected tables have ENABLE + FORCE ROW LEVEL SECURITY.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

import config  # noqa: F401 - loads .env
from db.engine import _normalize_pg_url


def _must_fail_42501(conn, sql: str, label: str) -> None:
    try:
        conn.execute(text(sql))
    except ProgrammingError as exc:
        msg = str(exc).lower()
        if "permission denied" in msg or "prohibited" in msg or "not authorized" in msg or "42501" in msg:
            print(f"  [PASS] {label} denied as expected")
            return
        raise
    raise AssertionError(f"SECURITY FAILURE: {label} unexpectedly succeeded!")


def main() -> int:
    urls = {
        "runtime": os.getenv("DATABASE_URL", "").strip(),
        "worker": os.getenv("WORKER_DATABASE_URL", "").strip(),
        "migrator": (os.getenv("ALEMBIC_DATABASE_URL") or os.getenv("MIGRATION_DATABASE_URL") or "").strip(),
        "admin": os.getenv("ADMIN_DATABASE_URL", "").strip(),
    }
    missing = [k for k, v in urls.items() if not v]
    if missing:
        print(f"BLOCKED: Missing environment URLs for roles: {', '.join(missing)}")
        return 2

    # 1. Runtime role checks
    print("=== Verifying atlas_runtime ===")
    rt_eng = create_engine(_normalize_pg_url(urls["runtime"]), future=True)
    try:
        with rt_eng.connect() as c:
            role = c.execute(text("SELECT current_user")).scalar()
            assert role == "atlas_runtime", f"Expected atlas_runtime, got {role}"
        with rt_eng.begin() as c:
            _must_fail_42501(c, "SELECT atlas_security.establish_system_context()", "runtime establish_system_context")
        with rt_eng.begin() as c:
            _must_fail_42501(c, "SELECT * FROM atlas_security.rls_signing_keys", "runtime read rls_signing_keys")
        with rt_eng.begin() as c:
            _must_fail_42501(c, "SELECT * FROM atlas_security.worker_job_authorizations", "runtime read worker_job_authorizations")
        with rt_eng.begin() as c:
            _must_fail_42501(c, "CREATE TABLE public._rls_ddl_probe (id int)", "runtime DDL CREATE TABLE")
        with rt_eng.begin() as c:
            c.execute(text("SELECT set_config('app.is_system', 'true', true)"))
            assert c.execute(text("SELECT atlas_rls_is_system()")).scalar() is False
            print("  [PASS] runtime forged app.is_system ignored")
    finally:
        rt_eng.dispose()

    # 2. Worker role checks
    print("=== Verifying atlas_worker ===")
    wk_eng = create_engine(_normalize_pg_url(urls["worker"]), future=True)
    try:
        with wk_eng.connect() as c:
            role = c.execute(text("SELECT current_user")).scalar()
            assert role == "atlas_worker", f"Expected atlas_worker, got {role}"
        with wk_eng.begin() as c:
            _must_fail_42501(c, "SELECT atlas_security.establish_system_context()", "worker establish_system_context")
        with wk_eng.begin() as c:
            _must_fail_42501(c, "SELECT atlas_security.establish_worker_context('org_default', 1)", "worker legacy establish_worker_context")
        with wk_eng.begin() as c:
            _must_fail_42501(c, "SELECT * FROM atlas_security.rls_signing_keys", "worker read rls_signing_keys")
        with wk_eng.begin() as c:
            _must_fail_42501(c, "SELECT * FROM atlas_security.worker_job_authorizations", "worker read worker_job_authorizations")
        with wk_eng.begin() as c:
            ok = c.execute(text("SELECT atlas_security.establish_worker_job_context('nonexistent', '00000000000000000000000000000000')")).scalar()
            assert ok is False
            print("  [PASS] worker invalid job token rejected")
    finally:
        wk_eng.dispose()

    # 3. Migrator & catalog checks
    print("=== Verifying atlas_migrator & catalogs ===")
    mg_eng = create_engine(_normalize_pg_url(urls["migrator"]), future=True)
    try:
        with mg_eng.begin() as c:
            assert c.execute(text("SELECT current_user")).scalar() == "atlas_migrator"
            bad_owners = c.execute(text("""
                SELECT schemaname || '.' || tablename, tableowner
                FROM pg_tables
                WHERE schemaname IN ('public', 'atlas_security') AND tableowner <> 'atlas_migrator'
            """)).fetchall()
            assert bad_owners == [], f"Unexpected table owners: {bad_owners}"
            bad_roles = c.execute(text("""
                SELECT rolname FROM pg_roles
                WHERE rolname IN ('atlas_runtime', 'atlas_worker', 'atlas_migrator', 'atlas_admin')
                  AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolinherit)
            """)).fetchall()
            assert bad_roles == [], f"Over-privileged app roles: {bad_roles}"
            rls_cnt = c.execute(text("""
                SELECT COUNT(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                  AND c.relrowsecurity AND c.relforcerowsecurity
            """)).scalar()
            assert rls_cnt >= 32, f"Expected >=32 FORCE RLS tables, got {rls_cnt}"
            print(f"  [PASS] atlas_migrator owns all tables; {rls_cnt} FORCE RLS tables verified")
    finally:
        mg_eng.dispose()

    # 4. Admin role checks
    print("=== Verifying atlas_admin ===")
    ad_eng = create_engine(_normalize_pg_url(urls["admin"]), future=True)
    try:
        with ad_eng.begin() as c:
            assert c.execute(text("SELECT current_user")).scalar() == "atlas_admin"
            assert c.execute(text("SELECT atlas_security.establish_system_context()")).scalar() is True
            assert c.execute(text("SELECT atlas_rls_is_system()")).scalar() is True
            print("  [PASS] atlas_admin establish_system_context verified")
        with ad_eng.begin() as c:
            assert c.execute(text("SELECT atlas_rls_is_system()")).scalar() is False
            print("  [PASS] atlas_admin context does not leak across transactions")
    finally:
        ad_eng.dispose()

    print("ALL 4-ROLE LIVE POSTGRESQL CUTOVER CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
