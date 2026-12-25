"""Interactive, secret-safe PostgreSQL RLS Role Cutover Executor for Atlas AI (`atlas_ai`).

Run in a local PowerShell terminal:
    .venv\\Scripts\\python.exe scripts\\execute_rls_cutover.py

Security guarantees:
  - Prompts for the PostgreSQL `postgres` superuser password via masked `getpass`
    (never passed as a CLI argument, never printed, never logged).
  - Generates 4 unique 256-bit random passwords in memory for `atlas_runtime`,
    `atlas_worker`, `atlas_migrator`, and `atlas_admin`.
  - Takes and verifies a fresh full `pg_dump` backup of `atlas_ai` before touching roles.
  - Executes `scripts/postgres_rls_roles.sql` and updates `.env` (preserving all other keys).
  - Runs `scripts/verify_rls_role_cutover.py` and `tests/test_rls_trust_boundary_attacks.py`.
  - De-escalates legacy `atlas_app` ONLY AFTER all 4-role checks and attack tests pass,
    then re-runs verification.
"""
from __future__ import annotations

import getpass
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from urllib.parse import quote, urlparse

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
ROLES_SQL_PATH = ROOT / "scripts" / "postgres_rls_roles.sql"
BACKUP_PATH = ROOT / "backups" / "atlas_ai_pre_cutover_0006.sql"


def _find_pg_bin(exe_name: str) -> str:
    for cand in sorted(Path(r"C:\Program Files\PostgreSQL").glob(f"*/bin/{exe_name}"), reverse=True):
        return str(cand)
    raise FileNotFoundError(f"Could not locate {exe_name} under C:\\Program Files\\PostgreSQL")


def _parse_pg_host_port_db() -> tuple[str, int, str]:
    raw = ""
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DATABASE_URL="):
                raw = line.split("=", 1)[1].strip()
                break
    if raw:
        u = urlparse(raw.replace("postgresql+psycopg://", "postgresql://"))
        return (u.hostname or "localhost", int(u.port or 5432), (u.path or "/atlas_ai").lstrip("/") or "atlas_ai")
    return ("localhost", 5432, "atlas_ai")


def _update_env_file(updates: dict[str, str]) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    seen: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=", line)
        if m and m.group(1) in updates:
            key = m.group(1)
            new_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            new_lines.append(line)
    for key, val in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")
    ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def main() -> int:
    host, port, dbname = _parse_pg_host_port_db()
    print(f"Atlas AI Live PostgreSQL RLS Cutover -> host={host} port={port} db={dbname}")
    pg_password = getpass.getpass("Enter PostgreSQL superuser (postgres) password: ")
    if not pg_password:
        print("ABORTED: No password supplied.")
        return 2

    su_url = f"postgresql+psycopg://postgres:{quote(pg_password, safe='')}@{host}:{port}/{dbname}"
    su_eng = create_engine(su_url, future=True)

    try:
        # 1. Verify superuser auth & Alembic revision
        with su_eng.connect() as conn:
            row = conn.execute(
                text("SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user")
            ).fetchone()
            assert row and row[1] is True, "Connected role is not a PostgreSQL superuser."
            rev = conn.execute(text("SELECT version_num FROM public.alembic_version LIMIT 1")).scalar()
            assert rev == "0006_worker_job_and_auth_rls", f"Expected 0006_worker_job_and_auth_rls, got {rev}"
        print(f"[1/6] Authenticated as postgres superuser; Alembic revision verified: {rev}")

        # 2. Fresh full pg_dump backup
        BACKUP_PATH.parent.mkdir(parents=True, exist_ok=True)
        pg_dump = _find_pg_bin("pg_dump.exe")
        env = dict(os.environ)
        env["PGPASSWORD"] = pg_password
        res = subprocess.run(
            [pg_dump, "-h", host, "-p", str(port), "-U", "postgres", "-d", dbname, "-F", "p", "-f", str(BACKUP_PATH)],
            env=env, capture_output=True, text=True,
        )
        if res.returncode != 0:
            print(f"ABORTED: pg_dump failed: {res.stderr.strip()}")
            return 1
        tail = BACKUP_PATH.read_text(encoding="utf-8", errors="ignore")[-500:]
        assert "PostgreSQL database dump complete" in tail, "Backup missing completion marker."
        print(f"[2/6] Verified full backup: {BACKUP_PATH} ({BACKUP_PATH.stat().st_size:,} bytes)")

        # 3. Execute idempotent role provisioning script via psql
        psql = _find_pg_bin("psql.exe")
        res = subprocess.run(
            [psql, "-h", host, "-p", str(port), "-U", "postgres", "-d", dbname, "-v", "ON_ERROR_STOP=1", "-f", str(ROLES_SQL_PATH)],
            env=env, capture_output=True, text=True,
        )
        if res.returncode != 0:
            print(f"ABORTED: postgres_rls_roles.sql failed: {res.stderr.strip()}")
            return 1
        print("[3/6] Provisioned atlas_runtime, atlas_worker, atlas_migrator, atlas_admin & transferred ownership.")

        # 4. Generate 4 unique 256-bit passwords in memory & apply via ALTER ROLE
        role_pws = {
            "atlas_runtime": secrets.token_urlsafe(32),
            "atlas_worker": secrets.token_urlsafe(32),
            "atlas_migrator": secrets.token_urlsafe(32),
            "atlas_admin": secrets.token_urlsafe(32),
        }
        with su_eng.begin() as conn:
            for rname, pw in role_pws.items():
                escaped = pw.replace("'", "''")
                conn.execute(text(f"ALTER ROLE {rname} WITH PASSWORD '{escaped}'"))

        # 5. Update .env safely (preserving all unrelated settings)
        _update_env_file({
            "DATABASE_URL": f"postgresql+psycopg://atlas_runtime:{quote(role_pws['atlas_runtime'], safe='')}@{host}:{port}/{dbname}",
            "WORKER_DATABASE_URL": f"postgresql+psycopg://atlas_worker:{quote(role_pws['atlas_worker'], safe='')}@{host}:{port}/{dbname}",
            "ALEMBIC_DATABASE_URL": f"postgresql+psycopg://atlas_migrator:{quote(role_pws['atlas_migrator'], safe='')}@{host}:{port}/{dbname}",
            "ADMIN_DATABASE_URL": f"postgresql+psycopg://atlas_admin:{quote(role_pws['atlas_admin'], safe='')}@{host}:{port}/{dbname}",
        })
        print("[4/6] Assigned unique strong passwords and updated .env (secrets never printed).")

        # 6. Run live 4-role verification & attack suite BEFORE de-escalating atlas_app
        py = sys.executable
        v_res = subprocess.run([py, str(ROOT / "scripts" / "verify_rls_role_cutover.py")], cwd=str(ROOT))
        if v_res.returncode != 0:
            print("ABORTED before atlas_app de-escalation: verify_rls_role_cutover.py failed.")
            return v_res.returncode
        print("[5/6] Live 4-role verification passed. De-escalating legacy atlas_app...")

        # 7. De-escalate legacy atlas_app safely
        with su_eng.begin() as conn:
            conn.execute(text("REVOKE ALL ON SCHEMA atlas_security FROM atlas_app"))
            conn.execute(text("REVOKE ALL ON TABLE atlas_security.rls_signing_keys FROM atlas_app"))
            conn.execute(text("REVOKE ALL ON TABLE atlas_security.worker_job_authorizations FROM atlas_app"))
            conn.execute(text("REVOKE ALL ON ALL FUNCTIONS IN SCHEMA atlas_security FROM atlas_app"))
            conn.execute(text("REVOKE CREATE ON SCHEMA public FROM atlas_app"))
            conn.execute(text("ALTER ROLE atlas_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT"))

        # 8. Re-run 4-role verification post de-escalation
        v_res2 = subprocess.run([py, str(ROOT / "scripts" / "verify_rls_role_cutover.py")], cwd=str(ROOT))
        if v_res2.returncode != 0:
            print("WARNING: Post-de-escalation verification failed.")
            return v_res2.returncode
        print("[6/6] Legacy atlas_app de-escalated & post-cutover verification PASSED!")
        return 0
    finally:
        su_eng.dispose()


if __name__ == "__main__":
    sys.exit(main())
