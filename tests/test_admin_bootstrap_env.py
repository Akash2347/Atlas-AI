"""Tests for secure environment-based admin bootstrap via ATLAS_ADMIN_EMAILS."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from dotenv import load_dotenv
from fastapi.testclient import TestClient

import config
import web_api.server as server
from auth.user_store import UserStore
from db.engine import dispose_all_engines, ensure_schema
from security.enterprise_auth import EnterpriseAuthService


class TestAdminBootstrapEnv(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "atlas_bootstrap_test.db"

        self._orig_env = os.environ.get("ATLAS_ADMIN_EMAILS")
        os.environ["ATLAS_ADMIN_EMAILS"] = ""

        self._orig_db_path = server.DB_PATH
        self._orig_users = server.USERS
        self._orig_auth = server.ENTERPRISE_AUTH

        ensure_schema(self.db_path)
        server.DB_PATH = self.db_path
        server.USERS = UserStore(self.db_path)
        server.ENTERPRISE_AUTH = EnterpriseAuthService(self.db_path)
        server._invalidate_session_cache()
        server._workspaces.clear()
        if hasattr(server, "_rate_buckets"):
            server._rate_buckets.clear()
        if hasattr(server, "_RATE_BUCKETS"):
            server._RATE_BUCKETS.clear()

        self.client = TestClient(server.app)

    def tearDown(self) -> None:
        if self._orig_env is None:
            os.environ.pop("ATLAS_ADMIN_EMAILS", None)
        else:
            os.environ["ATLAS_ADMIN_EMAILS"] = self._orig_env

        server.DB_PATH = self._orig_db_path
        server.USERS = self._orig_users
        server.ENTERPRISE_AUTH = self._orig_auth
        server._invalidate_session_cache()
        server._workspaces.clear()
        dispose_all_engines()
        self._tmp.cleanup()

    def _signup(self, name: str, email: str, password: str = "StrongPass123!"):
        self.client.cookies.clear()
        resp = self.client.post("/api/auth/signup", json={"name": name, "email": email, "password": password})
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()["user"], dict(resp.cookies)

    def _login(self, email: str, password: str = "StrongPass123!"):
        self.client.cookies.clear()
        resp = self.client.post("/api/auth/login", json={"email": email, "password": password})
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()["user"], dict(resp.cookies)

    def test_parse_admin_emails_multiple_trimmed_case_insensitive(self) -> None:
        parsed = config.parse_admin_emails("  Alice@Org.Test , , BOB@ORG.TEST , charlie@org.test  ")
        self.assertEqual(parsed, frozenset({"alice@org.test", "bob@org.test", "charlie@org.test"}))
        self.assertEqual(config.parse_admin_emails(""), frozenset())

    def test_multiple_emails_case_insensitive_and_unlisted_users(self) -> None:
        # First user is DB-level platform+org admin even when not in ATLAS_ADMIN_EMAILS
        first_user, first_cookies = self._signup("First Owner", "owner@company.test")
        self.assertTrue(first_user["is_platform_admin"])
        self.assertTrue(first_user["is_org_admin"])
        self.assertTrue(first_user["is_admin"])

        # Configure multiple bootstrap emails with mixed casing and whitespace
        os.environ["ATLAS_ADMIN_EMAILS"] = "  Admin.One@Company.Test ,  ADMIN.TWO@company.test  "

        # Register two bootstrap admins and one unlisted analyst
        u1, c1 = self._signup("Admin One", "admin.one@company.test")
        u2, c2 = self._signup("Admin Two", "admin.two@company.test")
        u3, c3 = self._signup("Regular Analyst", "analyst@company.test")

        # Signup responses reflect bootstrap org admin privileges
        self.assertTrue(u1["is_org_admin"])
        self.assertTrue(u1["is_admin"])
        self.assertFalse(u1["is_platform_admin"])
        self.assertTrue(u2["is_org_admin"])
        self.assertTrue(u2["is_admin"])

        # Unlisted analyst retains non-admin role
        self.assertFalse(u3["is_org_admin"])
        self.assertFalse(u3["is_admin"])

        # /api/auth/me and /api/admin/employees enforce privileges consistently
        for cookies in (first_cookies, c1, c2):
            self.client.cookies.clear()
            self.client.cookies.update(cookies)
            me = self.client.get("/api/auth/me")
            self.assertEqual(me.status_code, 200)
            self.assertTrue(me.json()["user"]["is_org_admin"])
            self.assertTrue(me.json()["user"]["is_admin"])

            adm = self.client.get("/api/admin/employees")
            self.assertEqual(adm.status_code, 200)

        # Unlisted analyst cannot access Admin Panel APIs
        self.client.cookies.clear()
        self.client.cookies.update(c3)
        me_u3 = self.client.get("/api/auth/me")
        self.assertEqual(me_u3.status_code, 200)
        self.assertFalse(me_u3.json()["user"]["is_org_admin"])
        self.assertFalse(me_u3.json()["user"]["is_admin"])
        self.assertEqual(self.client.get("/api/admin/employees").status_code, 403)

    def test_role_changes_after_dotenv_updates(self) -> None:
        env_file = self.tmp_dir / ".env"

        # 1. Start with empty ATLAS_ADMIN_EMAILS
        env_file.write_text("ATLAS_ADMIN_EMAILS=\n", encoding="utf-8")
        load_dotenv(env_file, override=True)

        first_user, first_cookies = self._signup("Primary Admin", "primary@company.test")
        analyst, analyst_cookies = self._signup("Dynamic User", "dynamic.user@company.test")
        self.assertTrue(first_user["is_admin"])
        self.assertFalse(analyst["is_org_admin"])
        self.assertFalse(analyst["is_admin"])

        self.client.cookies.clear()
        self.client.cookies.update(analyst_cookies)
        self.assertEqual(self.client.get("/api/admin/employees").status_code, 403)

        # 2. Add analyst's email (uppercase + spaces) to .env and reload (simulating restart)
        env_file.write_text("ATLAS_ADMIN_EMAILS=  DYNAMIC.USER@COMPANY.TEST \n", encoding="utf-8")
        load_dotenv(env_file, override=True)
        server._invalidate_session_cache()

        logged_in, new_cookies = self._login("dynamic.user@company.test")
        self.assertTrue(logged_in["is_org_admin"])
        self.assertTrue(logged_in["is_admin"])
        self.client.cookies.clear()
        self.client.cookies.update(new_cookies)
        self.assertTrue(self.client.get("/api/auth/me").json()["user"]["is_org_admin"])
        self.assertEqual(self.client.get("/api/admin/employees").status_code, 200)

        # 3. Remove analyst's email from .env and reload -> analyst reverts to non-admin,
        #    while DB-assigned first admin retains existing role.
        env_file.write_text("ATLAS_ADMIN_EMAILS=\n", encoding="utf-8")
        load_dotenv(env_file, override=True)
        server._invalidate_session_cache()

        relogged, relog_cookies = self._login("dynamic.user@company.test")
        self.assertFalse(relogged["is_org_admin"])
        self.assertFalse(relogged["is_admin"])
        self.client.cookies.clear()
        self.client.cookies.update(relog_cookies)
        self.assertEqual(self.client.get("/api/admin/employees").status_code, 403)

        # DB-assigned first admin still retains privileges
        self.client.cookies.clear()
        self.client.cookies.update(first_cookies)
        self.assertTrue(self.client.get("/api/auth/me").json()["user"]["is_admin"])
        self.assertEqual(self.client.get("/api/admin/employees").status_code, 200)


class TestLivePostgresRolesAndAdminBootstrap(unittest.TestCase):
    """Live PostgreSQL role verification across atlas_runtime, atlas_worker, atlas_migrator, atlas_admin."""

    def setUp(self) -> None:
        self.pg_runtime_url = os.getenv("DATABASE_URL", "").strip()
        self.pg_worker_url = os.getenv("WORKER_DATABASE_URL", "").strip()
        self.pg_admin_url = os.getenv("ADMIN_DATABASE_URL", "").strip()
        if not self.pg_runtime_url.startswith("postgresql"):
            self.skipTest("Live PostgreSQL DATABASE_URL not configured.")

    def test_live_postgres_roles_rls_overview_and_bootstrap_admin(self) -> None:
        from uuid import uuid4
        from sqlalchemy import create_engine, text as sa_text
        from sqlalchemy.exc import ProgrammingError
        from db.engine import connect_admin, db_system_context

        # 1. Verify atlas_runtime CANNOT execute establish_system_context or sync_bootstrap_admin_emails
        rt_engine = create_engine(self.pg_runtime_url)
        try:
            with rt_engine.begin() as conn:
                with self.assertRaises(ProgrammingError):
                    conn.execute(sa_text("SELECT atlas_security.establish_system_context()"))
            with rt_engine.begin() as conn:
                with self.assertRaises(ProgrammingError):
                    conn.execute(sa_text("SELECT atlas_security.sync_bootstrap_admin_emails(ARRAY['x@y.z'])"))
        finally:
            rt_engine.dispose()

        # 2. Verify atlas_worker CANNOT execute establish_system_context or sync_bootstrap_admin_emails
        if self.pg_worker_url.startswith("postgresql"):
            wk_engine = create_engine(self.pg_worker_url)
            try:
                with wk_engine.begin() as conn:
                    with self.assertRaises(ProgrammingError):
                        conn.execute(sa_text("SELECT atlas_security.establish_system_context()"))
                with wk_engine.begin() as conn:
                    with self.assertRaises(ProgrammingError):
                        conn.execute(sa_text("SELECT atlas_security.sync_bootstrap_admin_emails(ARRAY['x@y.z'])"))
            finally:
                wk_engine.dispose()

        # 3. Live FastAPI TestClient over atlas_runtime verifying /api/overview & ATLAS_ADMIN_EMAILS
        orig_env = os.environ.get("ATLAS_ADMIN_EMAILS")
        suffix = uuid4().hex[:10]
        email_a = f"pg_boot_a_{suffix}@example.test"
        email_b = f"pg_boot_b_{suffix}@example.test"
        created_ids: list[int] = []
        client = TestClient(server.app)

        try:
            os.environ["ATLAS_ADMIN_EMAILS"] = ""
            server.ENTERPRISE_AUTH.sync_bootstrap_admin_emails([])
            server._invalidate_session_cache()
            if hasattr(server, "_rate_buckets"):
                server._rate_buckets.clear()

            # Sign up two ordinary users via live atlas_runtime
            r_a = client.post("/api/auth/signup", json={"name": "PG Boot A", "email": email_a, "password": "StrongPassword123!"})
            self.assertEqual(r_a.status_code, 200, r_a.text)
            user_a = r_a.json()["user"]
            created_ids.append(int(user_a["id"]))
            cookies_a = dict(r_a.cookies)

            client.cookies.clear()
            r_b = client.post("/api/auth/signup", json={"name": "PG Boot B", "email": email_b, "password": "StrongPassword123!"})
            self.assertEqual(r_b.status_code, 200, r_b.text)
            user_b = r_b.json()["user"]
            created_ids.append(int(user_b["id"]))
            cookies_b = dict(r_b.cookies)

            # Both users: /api/overview MUST succeed under atlas_runtime (no establish_system_context error!)
            for ck in (cookies_a, cookies_b):
                client.cookies.clear()
                client.cookies.update(ck)
                ov = client.get("/api/overview")
                self.assertEqual(ov.status_code, 200, ov.text)
                me = client.get("/api/auth/me")
                self.assertEqual(me.status_code, 200, me.text)
                self.assertFalse(me.json()["user"]["is_org_admin"])
                self.assertFalse(me.json()["user"]["is_admin"])
                self.assertFalse(me.json()["user"]["is_platform_admin"])
                self.assertEqual(client.get("/api/admin/employees").status_code, 403)

            # Configure ATLAS_ADMIN_EMAILS with multiple emails, mixed case, whitespace & sync via atlas_admin
            os.environ["ATLAS_ADMIN_EMAILS"] = f"  {email_a.upper()} , second.unused@example.test  "
            synced = server.ENTERPRISE_AUTH.sync_bootstrap_admin_emails()
            self.assertEqual(synced, 2)
            server._invalidate_session_cache()

            # Existing session of User A immediately receives org admin (NOT platform admin) in RLS + API
            client.cookies.clear()
            client.cookies.update(cookies_a)
            me_a = client.get("/api/auth/me")
            self.assertEqual(me_a.status_code, 200, me_a.text)
            self.assertTrue(me_a.json()["user"]["is_org_admin"])
            self.assertTrue(me_a.json()["user"]["is_admin"])
            self.assertFalse(me_a.json()["user"]["is_platform_admin"])

            self.assertEqual(client.get("/api/overview").status_code, 200)
            emp_search = client.get(f"/api/admin/employees?q={email_b}")
            self.assertEqual(emp_search.status_code, 200, emp_search.text)
            self.assertEqual(len(emp_search.json()["items"]), 1)
            self.assertEqual(emp_search.json()["items"][0]["email"], email_b)

            # All Admin Panel detail endpoints succeed under atlas_runtime with verified RLS context
            self.assertEqual(client.get(f"/api/admin/employees/{user_b['id']}").status_code, 200)
            self.assertEqual(client.get(f"/api/admin/employees/{user_b['id']}/resources").status_code, 200)
            self.assertEqual(client.get(f"/api/admin/employees/{user_b['id']}/usage").status_code, 200)
            self.assertEqual(client.get(f"/api/admin/employees/{user_b['id']}/audit").status_code, 200)

            # Newly authenticated session of User A also works
            client.cookies.clear()
            r_login_a = client.post("/api/auth/login", json={"email": email_a, "password": "StrongPassword123!"})
            self.assertEqual(r_login_a.status_code, 200, r_login_a.text)
            self.assertTrue(r_login_a.json()["user"]["is_org_admin"])
            self.assertTrue(r_login_a.json()["user"]["is_admin"])
            self.assertFalse(r_login_a.json()["user"]["is_platform_admin"])

            # Non-matching User B stays non-admin and gets 403 on Admin Panel
            client.cookies.clear()
            client.cookies.update(cookies_b)
            self.assertEqual(client.get("/api/overview").status_code, 200)
            self.assertFalse(client.get("/api/auth/me").json()["user"]["is_admin"])
            self.assertEqual(client.get("/api/admin/employees").status_code, 403)

            # Remove User A from ATLAS_ADMIN_EMAILS and re-sync -> reverts to non-admin immediately
            os.environ["ATLAS_ADMIN_EMAILS"] = ""
            server.ENTERPRISE_AUTH.sync_bootstrap_admin_emails([])
            server._invalidate_session_cache()
            client.cookies.clear()
            client.cookies.update(cookies_a)
            self.assertFalse(client.get("/api/auth/me").json()["user"]["is_org_admin"])
            self.assertFalse(client.get("/api/auth/me").json()["user"]["is_admin"])
            self.assertEqual(client.get("/api/admin/employees").status_code, 403)
        finally:
            # Restore original env + PostgreSQL bootstrap table and delete temporary test users
            if orig_env is None:
                os.environ.pop("ATLAS_ADMIN_EMAILS", None)
            else:
                os.environ["ATLAS_ADMIN_EMAILS"] = orig_env
            try:
                server.ENTERPRISE_AUTH.sync_bootstrap_admin_emails()
            except Exception:
                pass
            if created_ids:
                with db_system_context(), connect_admin(server.DB_PATH) as conn:
                    for uid in created_ids:
                        conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (uid,))
                        conn.execute("DELETE FROM users WHERE id = ?", (uid,))
            server._invalidate_session_cache()


if __name__ == "__main__":
    unittest.main()
