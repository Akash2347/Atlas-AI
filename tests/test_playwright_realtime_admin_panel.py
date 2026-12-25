"""Two-browser Playwright E2E test for real-time Admin Panel presence and instant revocation."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestPlaywrightRealtimeAdminPanel(unittest.TestCase):
    def setUp(self) -> None:
        self.pg_url = os.getenv("DATABASE_URL", "").strip()
        if not self.pg_url.startswith("postgresql"):
            self.skipTest("Live PostgreSQL DATABASE_URL required for two-browser live test.")
        dist_index = Path(__file__).resolve().parents[1] / "frontend" / "dist" / "index.html"
        if not dist_index.is_file():
            self.skipTest("Built frontend/dist/index.html is required.")

    def test_two_simultaneous_browsers_live_presence_and_instant_revocation(self) -> None:
        from playwright.sync_api import sync_playwright
        from sqlalchemy import create_engine, text as sa_text

        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"
        suffix = uuid4().hex[:8]
        admin_email = f"pw_admin_{suffix}@example.test"
        emp_email = f"pw_emp_{suffix}@example.test"
        password = "StrongPassword123!"
        csv_name = f"live_rev_{suffix}.csv"

        env = os.environ.copy()
        env["ATLAS_ADMIN_EMAILS"] = admin_email
        env["WEB_SECURE_COOKIES"] = "false"

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "web_api.server:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Wait for server /api/health
        import urllib.request
        ready = False
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"{base_url}/api/health", timeout=1) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.25)
        self.assertTrue(ready, "Uvicorn server failed to start in time")

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                admin_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
                emp_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
                admin_page = admin_ctx.new_page()
                emp_page = emp_ctx.new_page()

                # 1. Sign up Admin & Employee via API inside their respective browser contexts (sets cookies)
                r_adm = admin_ctx.request.post(
                    f"{base_url}/api/auth/signup",
                    data={"name": "Playwright Admin", "email": admin_email, "password": password},
                )
                self.assertEqual(r_adm.status, 200, r_adm.text())

                r_emp = emp_ctx.request.post(
                    f"{base_url}/api/auth/signup",
                    data={"name": "Playwright Employee", "email": emp_email, "password": password},
                )
                self.assertEqual(r_emp.status, 200, r_emp.text())
                emp_user_id = r_emp.json()["user"]["id"]

                # 2. Admin opens /admin and filters to the test employee
                admin_page.goto(f"{base_url}/admin?q={emp_email}", wait_until="networkidle")
                emp_row = admin_page.locator("tbody tr", has_text=emp_email)
                emp_row.wait_for(timeout=10000)
                self.assertIn("Online", emp_row.inner_text())

                # 3. LIVE PRESENCE: Employee logs out -> Admin's page updates to Offline WITHOUT refresh!
                r_logout = emp_ctx.request.post(f"{base_url}/api/auth/logout")
                self.assertEqual(r_logout.status, 200)
                admin_page.locator("tbody tr", has_text=emp_email).get_by_text("Offline").wait_for(timeout=8000)

                # 4. LIVE PRESENCE: Employee logs back in -> Admin's page updates to Online WITHOUT refresh!
                r_login = emp_ctx.request.post(
                    f"{base_url}/api/auth/login",
                    data={"email": emp_email, "password": password},
                )
                self.assertEqual(r_login.status, 200)
                admin_page.locator("tbody tr", has_text=emp_email).get_by_text("Online").wait_for(timeout=8000)

                # 5. Employee uploads a CSV file and opens Schema Explorer so schema/columns are actively loaded
                csv_content = b"account_name,monthly_revenue,secret_margin\nAcme,12000,42\nBeta,8500,31\n"
                r_up = emp_ctx.request.post(
                    f"{base_url}/api/files",
                    multipart={"file": {"name": csv_name, "mimeType": "text/csv", "buffer": csv_content}},
                )
                self.assertEqual(r_up.status, 200, r_up.text())

                emp_page.goto(f"{base_url}/schema", wait_until="networkidle")
                # Wait until the uploaded CSV's sheet/table is visible in Schema Explorer
                csv_stem = csv_name.replace(".csv", "")
                emp_page.locator(f"text={csv_stem} >> visible=true").first.wait_for(timeout=15000)

                # 6. Admin opens Employee Details -> revokes CSV with EMPTY optional reason
                emp_row.click()
                admin_page.get_by_test_id("panel-databases").wait_for(timeout=10000)
                res_row = admin_page.locator("tbody tr", has_text=csv_name)
                res_row.wait_for(timeout=10000)
                res_row.get_by_role("button", name="Revoke").click()
                admin_page.get_by_test_id("revoke-modal").wait_for(timeout=5000)
                # Confirm with empty reason (optional!)
                admin_page.get_by_role("button", name="Confirm Revocation").click()
                admin_page.get_by_test_id("revoke-modal").wait_for(state="hidden", timeout=10000)
                res_row.get_by_text("Revoked").wait_for(timeout=10000)

                # 7. INSTANT REVOCATION IN EMPLOYEE BROWSER (NO page refresh!)
                # Toast notification appears AND Schema Explorer unloads the revoked CSV immediately!
                emp_page.get_by_text(f"Access to {csv_name} was revoked", exact=False).wait_for(timeout=8000)
                # Verify Schema Explorer immediately unloaded the revoked CSV (zero visible CSV elements left)
                emp_page.wait_for_function(
                    "(stem) => !Array.from(document.querySelectorAll('main *')).some(el => el.offsetParent !== null && (el.textContent || '').includes(stem))",
                    arg=csv_stem,
                    timeout=8000,
                )
                # Verify backend /api/schema for the revoked file now rejects with 403
                uploaded_fname = r_up.json()["filename"]
                r_schema = emp_ctx.request.get(f"{base_url}/api/schema?source_id=file:{uploaded_fname}")
                self.assertEqual(r_schema.status, 403)

                # Verify Data Sources UI shows 'Access revoked' for that file
                emp_page.goto(f"{base_url}/sources", wait_until="networkidle")
                emp_page.get_by_text("Access revoked").wait_for(timeout=8000)

                # 8. Browser refresh persistence on Admin Panel employee details tab
                admin_page.get_by_test_id("admin-tab-audit").click()
                admin_page.get_by_test_id("panel-audit").wait_for(timeout=5000)
                admin_page.reload(wait_until="networkidle")
                admin_page.get_by_test_id("panel-audit").wait_for(timeout=10000)
                self.assertIn(f"/admin/employees/{emp_user_id}", admin_page.url)
                self.assertIn("tab=audit", admin_page.url)

                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            # Clean up temporary test users, sessions, file resources, and bootstrap table
            admin_url = os.getenv("ADMIN_DATABASE_URL", "").strip()
            migrator_url = os.getenv("ALEMBIC_DATABASE_URL", "").strip()
            clean_url = migrator_url or admin_url
            if clean_url.startswith("postgresql"):
                eng = create_engine(clean_url)
                try:
                    with eng.begin() as conn:
                        conn.execute(sa_text("SELECT atlas_security.establish_system_context()"))
                        uids = [
                            int(r[0])
                            for r in conn.execute(
                                sa_text("SELECT id FROM public.users WHERE email IN (:e1, :e2)"),
                                {"e1": admin_email, "e2": emp_email},
                            ).fetchall()
                        ]
                        for uid in uids:
                            conn.execute(sa_text("DELETE FROM public.file_access_grants WHERE subject_id = :u"), {"u": str(uid)})
                            conn.execute(sa_text("DELETE FROM public.org_file_resources WHERE owner_user_id = :u"), {"u": uid})
                            conn.execute(sa_text("DELETE FROM public.employee_schema_instances WHERE user_id = :u"), {"u": uid})
                            conn.execute(sa_text("DELETE FROM public.user_sessions WHERE user_id = :u"), {"u": uid})
                            conn.execute(sa_text("DELETE FROM public.users WHERE id = :u"), {"u": uid})
                        # Restore bootstrap_admin_emails to current .env
                        orig_list = [e.strip().lower() for e in os.getenv("ATLAS_ADMIN_EMAILS", "").split(",") if e.strip()]
                        conn.execute(sa_text("SELECT atlas_security.sync_bootstrap_admin_emails(:emails)"), {"emails": orig_list})
                finally:
                    eng.dispose()


if __name__ == "__main__":
    unittest.main()
