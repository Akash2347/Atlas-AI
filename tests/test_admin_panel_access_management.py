"""Comprehensive end-to-end tests for Atlas AI Admin Panel & Employee Access Management."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient

import web_api.server as server
from auth.user_store import UserStore
from db.engine import dispose_all_engines, ensure_schema
from security.enterprise_auth import DEFAULT_ORG_ID, DatabaseAuthorizationError, EnterpriseAuthService


def _make_xlsx_bytes(sheets: dict[str, list[dict]]) -> bytes:
    import pandas as pd

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for sname, rows in sheets.items():
            pd.DataFrame(rows).to_excel(writer, sheet_name=sname, index=False)
    return buf.getvalue()


class TestAdminPanelEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "atlas_admin_test.db"
        self.upload_dir = self.tmp_dir / "uploads"
        self.upload_dir.mkdir(parents=True, exist_ok=True)

        # Save original server globals
        self._orig_db_path = server.DB_PATH
        self._orig_users = server.USERS
        self._orig_dbs = server.DBS
        self._orig_knowledge = server.KNOWLEDGE
        self._orig_auth = server.ENTERPRISE_AUTH
        self._orig_upload_root = server.UPLOAD_ROOT
        self._orig_catalog = server.SCHEMA_CATALOG

        ensure_schema(self.db_path)
        server.DB_PATH = self.db_path
        server.USERS = UserStore(self.db_path)
        server.DBS = type(self._orig_dbs)(self.db_path)
        server.KNOWLEDGE = type(self._orig_knowledge)(self.db_path)
        server.ENTERPRISE_AUTH = EnterpriseAuthService(self.db_path)
        server.UPLOAD_ROOT = self.upload_dir
        server.SCHEMA_CATALOG = type(self._orig_catalog)(db_path=self.db_path)
        server._invalidate_session_cache()
        server._workspaces.clear()
        if hasattr(server, "_RATE_BUCKETS"):
            server._RATE_BUCKETS.clear()
        if hasattr(server, "_rate_buckets"):
            server._rate_buckets.clear()
        if hasattr(server, "_rate_limits"):
            server._rate_limits.clear()

        self.client = TestClient(server.app)

        # 1. Create first user (auto Platform + Org Admin)
        r_admin = self.client.post(
            "/api/auth/signup",
            json={"name": "Asha Admin", "email": "asha.admin@company.io", "password": "AdminPassword123!"},
        )
        self.assertEqual(r_admin.status_code, 200, r_admin.text)
        self.admin_user = r_admin.json()["user"]
        self.assertTrue(self.admin_user["is_admin"])
        self.admin_cookies = dict(r_admin.cookies)

        # 2. Create Employee A (non-admin analyst, logged in)
        self.client.cookies.clear()
        r_emp_a = self.client.post(
            "/api/auth/signup",
            json={"name": "Rohan Analyst", "email": "rohan.analyst@company.io", "password": "AnalystPassword123!"},
        )
        self.assertEqual(r_emp_a.status_code, 200, r_emp_a.text)
        self.emp_a = r_emp_a.json()["user"]
        self.assertFalse(self.emp_a["is_admin"])
        self.emp_a_cookies = dict(r_emp_a.cookies)

        # 3. Create Employee B (non-admin analyst, then sign out so Offline)
        self.client.cookies.clear()
        r_emp_b = self.client.post(
            "/api/auth/signup",
            json={"name": "Meera Finance", "email": "meera.finance@company.io", "password": "FinancePassword123!"},
        )
        self.assertEqual(r_emp_b.status_code, 200, r_emp_b.text)
        self.emp_b = r_emp_b.json()["user"]
        self.emp_b_cookies = dict(r_emp_b.cookies)
        self.client.post("/api/auth/logout", cookies=self.emp_b_cookies)
        self.client.cookies.clear()

        # Assign departments
        dept_rev = server.ENTERPRISE_AUTH.create_department(DEFAULT_ORG_ID, "Revenue Analytics")
        dept_fin = server.ENTERPRISE_AUTH.create_department(DEFAULT_ORG_ID, "Finance Operations")
        server.ENTERPRISE_AUTH.assign_employee_profile(self.emp_a["id"], department_id=dept_rev["id"])
        server.ENTERPRISE_AUTH.assign_employee_profile(self.emp_b["id"], department_id=dept_fin["id"])

        # Register 3 databases: PostgreSQL, MSSQL, MySQL
        self.pg_db = server.ENTERPRISE_AUTH.register_database(
            org_id=DEFAULT_ORG_ID,
            name="prod_finance_pg",
            classification="internal",
            dialect="postgresql",
            host="10.0.0.10",
            port=5432,
            database_name="finance_dw",
            min_tier_rank=None,
            registered_by_user_id=self.admin_user["id"],
            allow_private_endpoints=True,
        )
        self.mssql_db = server.ENTERPRISE_AUTH.register_database(
            org_id=DEFAULT_ORG_ID,
            name="erp_orders_mssql",
            classification="confidential",
            dialect="mssql",
            host="10.0.0.11",
            port=1433,
            database_name="erp_orders",
            min_tier_rank=2,
            registered_by_user_id=self.admin_user["id"],
            allow_private_endpoints=True,
        )
        self.mysql_db = server.ENTERPRISE_AUTH.register_database(
            org_id=DEFAULT_ORG_ID,
            name="telemetry_mysql",
            classification="internal",
            dialect="mysql",
            host="10.0.0.12",
            port=3306,
            database_name="telemetry",
            min_tier_rank=None,
            registered_by_user_id=self.admin_user["id"],
            allow_private_endpoints=True,
        )

        # Publish a shared schema snapshot for prod_finance_pg so dynamic tables & columns are discovered
        with server.ENTERPRISE_AUTH._connect() as conn:
            conn.execute(
                """
                INSERT INTO schema_snapshots
                (id, org_id, canonical_db_id, dialect, structural_fingerprint, visibility_fingerprint,
                 builder_version, model_version, version_number, status, schema_json, validation_json,
                 provenance_json, created_at, published_at)
                VALUES (?, ?, ?, 'postgresql', 'fp1', 'vis1', 'v1', 'm1', 1, 'published', ?, '{}', '{}', ?, ?)
                """,
                (
                    "snap_pg_1",
                    DEFAULT_ORG_ID,
                    self.pg_db["canonical_db_id"],
                    json.dumps({
                        "tables": {
                            "gl_transactions": {"columns": {"id": {}, "amount": {}, "ssn": {}, "bank_routing": {}}},
                            "revenue_monthly": {"columns": {"month": {}, "arr": {}, "region": {}}},
                        }
                    }),
                    datetime.now(timezone.utc).isoformat(),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        # Upload an Excel file as Admin and a CSV file as Employee A
        xlsx_bytes = _make_xlsx_bytes({
            "Summary": [{"region": "EMEA", "revenue": 100, "rep_commission": 12}],
            "Pipeline": [{"deal": "D1", "value": 500, "discount_override": 5}],
        })
        r_up_xlsx = self.client.post(
            "/api/files",
            files={"file": ("Q4_Forecast.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_up_xlsx.status_code, 200, r_up_xlsx.text)
        self.xlsx_filename = r_up_xlsx.json()["filename"]

        csv_bytes = b"account,mrr,billing_contact\nAcme,1200,ceo@acme.io\nBeta,800,ops@beta.io\n"
        r_up_csv = self.client.post(
            "/api/files",
            files={"file": ("churn_cohort.csv", csv_bytes, "text/csv")},
            cookies=self.emp_a_cookies,
        )
        self.assertEqual(r_up_csv.status_code, 200, r_up_csv.text)
        self.csv_filename = r_up_csv.json()["filename"]

    def tearDown(self) -> None:
        server.DB_PATH = self._orig_db_path
        server.USERS = self._orig_users
        server.DBS = self._orig_dbs
        server.KNOWLEDGE = self._orig_knowledge
        server.ENTERPRISE_AUTH = self._orig_auth
        server.UPLOAD_ROOT = self._orig_upload_root
        server.SCHEMA_CATALOG = self._orig_catalog
        server._invalidate_session_cache()
        server._workspaces.clear()
        if hasattr(server, "_RATE_BUCKETS"):
            server._RATE_BUCKETS.clear()
        if hasattr(server, "_rate_buckets"):
            server._rate_buckets.clear()
        if hasattr(server, "_rate_limits"):
            server._rate_limits.clear()
        dispose_all_engines()
        self._tmp.cleanup()

    def test_non_admin_rejected_from_all_admin_endpoints(self) -> None:
        endpoints = [
            ("GET", "/api/admin/employees"),
            ("GET", f"/api/admin/employees/{self.emp_a['id']}"),
            ("GET", f"/api/admin/employees/{self.emp_a['id']}/resources"),
            ("PUT", f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/permissions"),
            ("POST", f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/revoke"),
            ("GET", f"/api/admin/employees/{self.emp_a['id']}/usage"),
            ("GET", f"/api/admin/employees/{self.emp_a['id']}/audit"),
        ]
        for method, path in endpoints:
            kwargs = {"cookies": self.emp_a_cookies}
            if method in ("PUT", "POST"):
                kwargs["json"] = {"operations": ["Read"], "reason": "Unauthorized attempt"}
            resp = self.client.request(method, path, **kwargs)
            self.assertEqual(resp.status_code, 403, f"Expected 403 on {method} {path}, got {resp.status_code}")

    def test_employee_search_five_fields_and_logged_in_status(self) -> None:
        # Search all
        r_all = self.client.get("/api/admin/employees", cookies=self.admin_cookies)
        self.assertEqual(r_all.status_code, 200)
        body = r_all.json()
        self.assertEqual(body["total"], 3)
        by_email = {item["email"]: item for item in body["items"]}
        self.assertEqual(by_email["rohan.analyst@company.io"]["logged_in_status"], "Online")
        self.assertEqual(by_email["meera.finance@company.io"]["logged_in_status"], "Offline")
        self.assertEqual(by_email["rohan.analyst@company.io"]["department"], "Revenue Analytics")
        # Strictly 5 display fields + user_id
        self.assertEqual(
            set(by_email["rohan.analyst@company.io"].keys()),
            {"user_id", "employee_id", "name", "email", "logged_in_status", "department"},
        )

        # Search by Employee ID
        emp_a_id = f"EMP-{self.emp_a['id']:04d}"
        r_id = self.client.get(f"/api/admin/employees?q={emp_a_id}", cookies=self.admin_cookies)
        self.assertEqual(r_id.status_code, 200)
        self.assertEqual(len(r_id.json()["items"]), 1)
        self.assertEqual(r_id.json()["items"][0]["email"], "rohan.analyst@company.io")

        # Search by email
        r_email = self.client.get("/api/admin/employees?q=meera.finance", cookies=self.admin_cookies)
        self.assertEqual(r_email.status_code, 200)
        self.assertEqual(len(r_email.json()["items"]), 1)
        self.assertEqual(r_email.json()["items"][0]["name"], "Meera Finance")

        # No results
        r_none = self.client.get("/api/admin/employees?q=nobody-exists@example.com", cookies=self.admin_cookies)
        self.assertEqual(r_none.status_code, 200)
        self.assertEqual(r_none.json()["items"], [])
        self.assertEqual(r_none.json()["total"], 0)

    def test_employee_profile_strictly_five_fields_no_session_or_login_info(self) -> None:
        r = self.client.get(f"/api/admin/employees/{self.emp_a['id']}", cookies=self.admin_cookies)
        self.assertEqual(r.status_code, 200)
        profile = r.json()
        self.assertEqual(
            set(profile.keys()),
            {"user_id", "employee_id", "full_name", "email", "department", "account_status"},
        )
        for forbidden in ("logged_in_status", "current_session", "last_login", "login_timestamp", "session_history"):
            self.assertNotIn(forbidden, profile)
        self.assertEqual(profile["full_name"], "Rohan Analyst")
        self.assertEqual(profile["department"], "Revenue Analytics")
        self.assertEqual(profile["account_status"], "Active")

    def test_org_inventory_includes_all_dbs_and_files_including_other_owners_and_revoked(self) -> None:
        r = self.client.get(f"/api/admin/employees/{self.emp_a['id']}/resources", cookies=self.admin_cookies)
        self.assertEqual(r.status_code, 200)
        items = r.json()["items"]
        names = {i["name"]: i for i in items}
        # All 3 DB dialects + Admin's Excel file + Employee A's CSV file must appear
        self.assertIn("prod_finance_pg", names)
        self.assertEqual(names["prod_finance_pg"]["resource_type"], "PostgreSQL")
        self.assertIn("erp_orders_mssql", names)
        self.assertEqual(names["erp_orders_mssql"]["resource_type"], "Microsoft SQL Server")
        self.assertEqual(names["erp_orders_mssql"]["access_status"], "Revoked")  # min_tier_rank=2, no grant
        self.assertIn("telemetry_mysql", names)
        self.assertEqual(names["telemetry_mysql"]["resource_type"], "MySQL")
        self.assertIn("Q4_Forecast.xlsx", names)
        self.assertEqual(names["Q4_Forecast.xlsx"]["resource_type"], "Excel Workbook")
        self.assertEqual(names["Q4_Forecast.xlsx"]["access_status"], "Revoked")  # owned by Admin, not granted yet
        self.assertIn("churn_cohort.csv", names)
        self.assertEqual(names["churn_cohort.csv"]["resource_type"], "CSV File")
        self.assertEqual(names["churn_cohort.csv"]["access_status"], "Granted")  # owned by Employee A

        # Discovered schema units & columns populated dynamically
        self.assertIn("gl_transactions", names["prod_finance_pg"]["available_units"])
        self.assertIn("ssn", names["prod_finance_pg"]["available_columns"])
        self.assertIn("Summary", names["Q4_Forecast.xlsx"]["available_units"])
        self.assertIn("billing_contact", names["churn_cohort.csv"]["available_columns"])

    def test_grant_modify_revoke_enforcement_isolation_and_audit(self) -> None:
        # 1. Invalid operation & invalid table rejected
        r_bad_op = self.client.put(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/permissions",
            json={"allowed_units": ["gl_transactions"], "restricted_columns": [], "operations": ["Drop Table"], "reason": "Bad"},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_bad_op.status_code, 400)

        r_bad_tbl = self.client.put(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/permissions",
            json={"allowed_units": ["nonexistent_table"], "restricted_columns": [], "operations": ["Read"], "reason": "Bad"},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_bad_tbl.status_code, 400)

        # 2. Grant scoped PostgreSQL access to Employee A (Read + AI Query, no Export, restricted ssn)
        r_grant = self.client.put(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/permissions",
            json={
                "allowed_units": ["gl_transactions"],
                "restricted_columns": ["ssn"],
                "operations": ["Read", "AI Query"],
                "reason": "Q4 analytics scope",
            },
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_grant.status_code, 200, r_grant.text)
        dec_q = server.ENTERPRISE_AUTH.authorize_registry_database(self.emp_a["id"], self.pg_db["id"], "execute_query")
        self.assertTrue(dec_q.allowed)
        self.assertEqual(dec_q.restrictions.get("allowed_tables"), ["gl_transactions"])
        self.assertIn("ssn", (dec_q.restrictions.get("denied_columns") or {}).get("gl_transactions", []))
        dec_exp = server.ENTERPRISE_AUTH.authorize_registry_database(self.emp_a["id"], self.pg_db["id"], "export_results")
        self.assertFalse(dec_exp.allowed)

        # 3. Revoke Employee A's access to prod_finance_pg -> Employee A blocked, Employee B unaffected, snapshot intact
        r_rev = self.client.post(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/revoke",
            json={"reason": "Project ended"},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_rev.status_code, 200, r_rev.text)
        self.assertFalse(
            server.ENTERPRISE_AUTH.authorize_registry_database(self.emp_a["id"], self.pg_db["id"], "execute_query").allowed
        )
        # Employee B still has org-open access to prod_finance_pg
        self.assertTrue(
            server.ENTERPRISE_AUTH.authorize_registry_database(self.emp_b["id"], self.pg_db["id"], "execute_query").allowed
        )
        # Shared schema snapshot still intact
        with server.ENTERPRISE_AUTH._connect() as conn:
            snap = conn.execute("SELECT id FROM schema_snapshots WHERE id = 'snap_pg_1'").fetchone()
            self.assertIsNotNone(snap)

        # 4. Revoke Employee A's CSV file -> /api/schema for that CSV returns 403, file on disk NOT deleted
        resources = self.client.get(
            f"/api/admin/employees/{self.emp_a['id']}/resources", cookies=self.admin_cookies
        ).json()["items"]
        csv_res = next(i for i in resources if i["name"] == "churn_cohort.csv")
        r_rev_csv = self.client.post(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{csv_res['resource_id']}/revoke",
            json={"reason": "Restrict PII CSV"},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_rev_csv.status_code, 200)
        r_schema_denied = self.client.get(
            f"/api/schema?source_id=file:{self.csv_filename}", cookies=self.emp_a_cookies
        )
        self.assertEqual(r_schema_denied.status_code, 403)
        self.assertTrue((self.upload_dir / str(self.emp_a["id"]) / self.csv_filename).exists())

        # 5. Grant Excel access to Employee A and verify authorized + audit history recorded
        xlsx_res = next(i for i in resources if i["name"] == "Q4_Forecast.xlsx")
        r_grant_xlsx = self.client.put(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{xlsx_res['resource_id']}/permissions",
            json={
                "allowed_units": ["Summary"],
                "restricted_columns": ["rep_commission"],
                "operations": ["Read", "AI Query"],
                "reason": "Allow Summary sheet only",
            },
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_grant_xlsx.status_code, 200)
        fdec = server.ENTERPRISE_AUTH.authorize_file_resource(self.emp_a["id"], xlsx_res["resource_id"], "execute_query")
        self.assertTrue(fdec.allowed)
        self.assertEqual(fdec.restrictions.get("allowed_sheets"), ["Summary"])

        # 6. Audit history contains all grant/modify/revoke actions with reasons
        r_audit = self.client.get(f"/api/admin/employees/{self.emp_a['id']}/audit", cookies=self.admin_cookies)
        self.assertEqual(r_audit.status_code, 200)
        audit_items = r_audit.json()["items"]
        self.assertGreaterEqual(len(audit_items), 4)
        reasons = {a["reason"] for a in audit_items}
        self.assertIn("Q4 analytics scope", reasons)
        self.assertIn("Project ended", reasons)
        self.assertIn("Restrict PII CSV", reasons)
        self.assertIn("Allow Summary sheet only", reasons)

    def test_usage_semantics_excludes_schema_discovery_and_failed_auth(self) -> None:
        # Trigger failed authorization on Excel file (should NOT count as usage)
        resources = self.client.get(
            f"/api/admin/employees/{self.emp_a['id']}/resources", cookies=self.admin_cookies
        ).json()["items"]
        xlsx_res = next(i for i in resources if i["name"] == "Q4_Forecast.xlsx")
        dec = server.ENTERPRISE_AUTH.authorize_file_resource(self.emp_a["id"], xlsx_res["resource_id"], "read_file")
        self.assertFalse(dec.allowed)

        # Usage should still be empty (file upload + failed auth != analytical usage)
        r_usage_empty = self.client.get(f"/api/admin/employees/{self.emp_a['id']}/usage", cookies=self.admin_cookies)
        self.assertEqual(r_usage_empty.status_code, 200)
        self.assertEqual(r_usage_empty.json()["items"], [])

        # Record a verified analytical usage event for prod_finance_pg (recent) and an old one (>30d) for telemetry_mysql
        server.ENTERPRISE_AUTH.record_resource_usage(
            org_id=DEFAULT_ORG_ID,
            user_id=self.emp_a["id"],
            resource_id=self.pg_db["id"],
            resource_kind="database",
            resource_name=self.pg_db["name"],
            resource_type="PostgreSQL",
            activity_type="AI Query (SQL)",
            detail="Monthly ARR query",
            table_or_sheet="revenue_monthly",
            execution_status="success",
        )
        old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        with server.ENTERPRISE_AUTH._connect() as conn:
            conn.execute(
                """
                INSERT INTO resource_usage_events
                (org_id, user_id, resource_id, resource_kind, resource_name, resource_type,
                 activity_type, detail, table_or_sheet, execution_status, created_at)
                VALUES (?, ?, ?, 'database', ?, 'MySQL', 'AI Query (SQL)', 'Old query', 'events', 'success', ?)
                """,
                (DEFAULT_ORG_ID, self.emp_a["id"], self.mysql_db["id"], self.mysql_db["name"], old_ts),
            )

        res_after = {
            i["name"]: i
            for i in self.client.get(
                f"/api/admin/employees/{self.emp_a['id']}/resources", cookies=self.admin_cookies
            ).json()["items"]
        }
        self.assertEqual(res_after["prod_finance_pg"]["usage_status"], "Used")
        self.assertEqual(res_after["telemetry_mysql"]["usage_status"], "Not recently used")
        self.assertEqual(res_after["erp_orders_mssql"]["usage_status"], "Never used")

        r_usage = self.client.get(f"/api/admin/employees/{self.emp_a['id']}/usage", cookies=self.admin_cookies)
        self.assertEqual(r_usage.status_code, 200)
        self.assertEqual(r_usage.json()["total"], 2)

    def test_optional_revocation_reason_and_audit_recording(self) -> None:
        # Revoke with EMPTY reason -> must succeed and record audit event
        r_empty = self.client.post(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.pg_db['id']}/revoke",
            json={"reason": ""},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_empty.status_code, 200, r_empty.text)

        # Revoke another resource with a supplied reason -> must persist exact reason
        r_supplied = self.client.post(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.mysql_db['id']}/revoke",
            json={"reason": "Quarterly access audit"},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_supplied.status_code, 200, r_supplied.text)

        audit = self.client.get(
            f"/api/admin/employees/{self.emp_a['id']}/audit", cookies=self.admin_cookies
        ).json()["items"]
        by_res = {a["resource"]: a for a in audit}
        self.assertIn("prod_finance_pg", by_res)
        self.assertEqual(by_res["prod_finance_pg"]["action"], "Access Revoked")
        self.assertEqual(by_res["prod_finance_pg"]["reason"], "")
        self.assertIn("telemetry_mysql", by_res)
        self.assertEqual(by_res["telemetry_mysql"]["reason"], "Quarterly access audit")

    def test_multiple_sessions_expired_revoked_and_live_status_updates(self) -> None:
        # Employee B starts Offline (logged out in setUp). Add an expired session -> still Offline.
        expired_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        server.USERS.record_session("sess-exp-1", self.emp_b["id"], "expired-tok-b-1", expired_ts)
        items = {
            i["email"]: i
            for i in self.client.get("/api/admin/employees", cookies=self.admin_cookies).json()["items"]
        }
        self.assertEqual(items["meera.finance@company.io"]["logged_in_status"], "Offline")

        # Employee B logs in twice (2 concurrent active sessions) -> Online
        self.client.cookies.clear()
        r_l1 = self.client.post("/api/auth/login", json={"email": "meera.finance@company.io", "password": "FinancePassword123!"})
        self.assertEqual(r_l1.status_code, 200)
        ck1 = dict(r_l1.cookies)
        self.client.cookies.clear()
        r_l2 = self.client.post("/api/auth/login", json={"email": "meera.finance@company.io", "password": "FinancePassword123!"})
        self.assertEqual(r_l2.status_code, 200)
        ck2 = dict(r_l2.cookies)

        self.client.cookies.clear()
        items = {
            i["email"]: i
            for i in self.client.get("/api/admin/employees", cookies=self.admin_cookies).json()["items"]
        }
        self.assertEqual(items["meera.finance@company.io"]["logged_in_status"], "Online")

        # Log out only session 1 -> still Online because session 2 is active
        self.client.cookies.clear()
        self.client.post("/api/auth/logout", cookies=ck1)
        self.client.cookies.clear()
        items = {
            i["email"]: i
            for i in self.client.get("/api/admin/employees", cookies=self.admin_cookies).json()["items"]
        }
        self.assertEqual(items["meera.finance@company.io"]["logged_in_status"], "Online")

        # Log out session 2 -> immediately Offline
        self.client.cookies.clear()
        self.client.post("/api/auth/logout", cookies=ck2)
        self.client.cookies.clear()
        items = {
            i["email"]: i
            for i in self.client.get("/api/admin/employees", cookies=self.admin_cookies).json()["items"]
        }
        self.assertEqual(items["meera.finance@company.io"]["logged_in_status"], "Offline")

    def test_revocation_disconnects_workspace_cancels_jobs_and_edit_never_autoconnects(self) -> None:
        import threading

        # 1. Create a saved DB connection for Employee A linked to telemetry_mysql (NOT connected yet)
        conn_row = server.DBS.add_connection(
            self.emp_a["id"],
            "Telemetry MySQL",
            "10.0.0.12",
            3306,
            "analyst",
            "secret",
            "telemetry",
            dialect="mysql",
            org_id=DEFAULT_ORG_ID,
            registry_id=self.mysql_db["id"],
            canonical_db_id=self.mysql_db["canonical_db_id"],
        )
        conn_id = conn_row["id"]
        ws_a = server.workspace(self.emp_a["id"])
        self.assertNotIn(conn_id, ws_a.connectors)

        # 2. Editing permissions on a DISCONNECTED datasource must NOT auto-connect it
        r_edit = self.client.put(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.mysql_db['id']}/permissions",
            json={
                "allowed_units": [],
                "restricted_columns": [],
                "operations": ["Read", "AI Query"],
                "reason": "Scoped access",
            },
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_edit.status_code, 200)
        self.assertNotIn(conn_id, ws_a.connectors)

        # 3. Simulate Employee A explicitly connecting the datasource + running a background job
        class _DummyConnector:
            closed = False
            def close(self):
                self.closed = True

        dummy_conn = _DummyConnector()
        cancel_ev = threading.Event()
        with ws_a.state_lock:
            ws_a.connectors[conn_id] = dummy_conn
            ws_a.active_requests["req-live-1"] = cancel_ev
            ws_a.active_jobs["req-live-1"] = {"status": "running"}

        # Editing permissions while connected (still permitting Read + AI Query) preserves connection & updates scope
        r_edit2 = self.client.put(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.mysql_db['id']}/permissions",
            json={
                "allowed_units": [],
                "restricted_columns": [],
                "operations": ["Read", "AI Query", "Export"],
                "reason": "Add export operation",
            },
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_edit2.status_code, 200)
        self.assertIn(conn_id, ws_a.connectors)
        self.assertFalse(dummy_conn.closed)

        # 4. Revoking access immediately disconnects connector, closes it, and cancels active job
        r_rev = self.client.post(
            f"/api/admin/employees/{self.emp_a['id']}/resources/{self.mysql_db['id']}/revoke",
            json={"reason": ""},
            cookies=self.admin_cookies,
        )
        self.assertEqual(r_rev.status_code, 200)
        self.assertNotIn(conn_id, ws_a.connectors)
        self.assertTrue(dummy_conn.closed)
        self.assertTrue(cancel_ev.is_set())
        self.assertEqual(ws_a.active_jobs["req-live-1"]["status"], "cancelled")

        # 5. Employee A sees access_revoked=True, connected=False; cannot reconnect or edit; CAN delete entry
        self.client.cookies.clear()
        dbs_a = self.client.get("/api/databases", cookies=self.emp_a_cookies).json()
        mine = next(d for d in dbs_a if d["id"] == conn_id)
        self.assertTrue(mine["access_revoked"])
        self.assertFalse(mine["connected"])

        self.assertEqual(
            self.client.post(f"/api/databases/{conn_id}/connect", cookies=self.emp_a_cookies).status_code,
            403,
        )
        self.assertEqual(
            self.client.put(
                f"/api/databases/{conn_id}",
                json={
                    "label": "Telemetry MySQL",
                    "host": "10.0.0.12",
                    "port": 3306,
                    "username": "analyst",
                    "database": "telemetry",
                    "dialect": "mysql",
                },
                cookies=self.emp_a_cookies,
            ).status_code,
            403,
        )

        # Deleting the revoked entry removes ONLY Employee A's connection; org registry remains intact
        self.assertEqual(
            self.client.delete(f"/api/databases/{conn_id}", cookies=self.emp_a_cookies).status_code,
            200,
        )
        self.assertIsNotNone(server.ENTERPRISE_AUTH.get_registered_database(self.mysql_db["id"]))


if __name__ == "__main__":
    unittest.main()
