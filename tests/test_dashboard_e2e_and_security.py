"""End-to-end tests for dynamic schemas, data minimization, persistence, versioning, follow-ups, and multi-user security."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from agent.dashboard.intent import classify_dashboard_intent
from agent.dashboard.orchestrator import DashboardOrchestrator
from agent.gemini_qwen_pipeline import AtlasPipeline
from agent.runtime.result_store import ResultStore
from memory.dashboard_store import DashboardAccessError, DashboardStore


class _SQLiteConnector:
    def __init__(self, db_path: Path, connection_id: str, schema_meta: dict):
        self.connection_id = connection_id
        self.database_name = db_path.name
        self.label = connection_id
        self.dialect = "sqlite"
        self.parameter_style = "named"
        self.host = ""
        self.port = 0
        self._db_path = db_path
        self._schema_meta = schema_meta

    def get_schema_metadata(self):
        return self._schema_meta

    def get_tables(self):
        return list((self._schema_meta.get("tables") or {}).keys())

    def execute_select(self, sql: str, params=None, max_rows=500):
        conn = sqlite3.connect(self._db_path)
        try:
            cur = conn.cursor()
            values = {f"p{i}": v for i, v in enumerate(params or [])}
            cur.execute(sql, values)
            cols = [d[0] for d in (cur.description or [])]
            rows = [dict(zip(cols, r)) for r in cur.fetchmany(max_rows or 500)]
            return {"columns": cols, "rows": rows, "row_count": len(rows), "truncated": False}
        finally:
            conn.close()

    def iter_select(self, sql: str, params=None, batch_size=500):
        res = self.execute_select(sql, params=params, max_rows=5000)
        yield {"columns": res["columns"], "rows": res["rows"]}


class _RecordingDynamicProvider:
    """Deterministic mock provider recording payloads for data-minimization verification."""

    def __init__(self, source_id: str, plan_response: dict, sql_by_keyword: list[tuple[str, str]], fail_keyword: str | None = None):
        self.model = "mock-sql-model"
        self.source_id = source_id
        self.plan_response = plan_response
        self.sql_by_keyword = sql_by_keyword
        self.fail_keyword = fail_keyword
        self.calls: list[dict] = []

    def generate_json(self, system: str, user: str) -> dict:
        payload = json.loads(user)
        self.calls.append({"system": system, "payload": payload})
        if "BI Dashboard Planner" in system:
            return self.plan_response
        if "Plan one BI dashboard widget" in system:
            return {
                "widget_type": "chart",
                "title": "Added Breakdown",
                "question": payload["request"],
                "preferred_chart_type": payload.get("preferred_chart_type") or "bar",
            }
        q = str(payload.get("question") or "").lower()
        if self.fail_keyword and self.fail_keyword in q:
            return {"source_id": self.source_id, "sql": "SELECT nonexistent_col FROM nonexistent_tbl", "parameters": []}
        for kw, sql in self.sql_by_keyword:
            if kw in q:
                return {"source_id": self.source_id, "sql": sql, "parameters": []}
        return {"source_id": self.source_id, "sql": self.sql_by_keyword[0][1], "parameters": []}


def _healthcare_fixture(tmp_path: Path):
    db_path = tmp_path / "clinic.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE clinics (clinic_id INTEGER PRIMARY KEY, clinic_name TEXT, city TEXT);
        CREATE TABLE encounters (
            encounter_id INTEGER PRIMARY KEY,
            clinic_id INTEGER,
            department TEXT,
            visit_fee REAL,
            visit_date TEXT,
            patient_email TEXT,
            FOREIGN KEY (clinic_id) REFERENCES clinics(clinic_id)
        );
        CREATE TABLE unrelated_audit_logs (log_id INTEGER PRIMARY KEY, raw_blob TEXT);
        INSERT INTO clinics VALUES (1, 'Central Clinic', 'Austin'), (2, 'Bay Clinic', 'Seattle');
        INSERT INTO encounters VALUES (1, 1, 'Cardiology', 250.0, '2026-01-15', 'alice@secret.test');
        INSERT INTO encounters VALUES (2, 1, 'Orthopedics', 180.0, '2026-02-10', 'bob@secret.test');
        INSERT INTO encounters VALUES (3, 2, 'Cardiology', 300.0, '2026-02-20', 'carol@secret.test');
        INSERT INTO unrelated_audit_logs VALUES (1, 'SENSITIVE_UNRELATED_AUDIT_PAYLOAD');
        """
    )
    conn.commit()
    conn.close()
    schema_meta = {
        "database_id": "clinic_db",
        "database_name": "clinic.sqlite3",
        "label": "Clinic DB",
        "dialect": "sqlite",
        "parameter_style": "named",
        "tables": {
            "clinics": {
                "columns": {
                    "clinic_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "clinic_name": {"type": "TEXT", "pk": False, "nullable": False},
                    "city": {"type": "TEXT", "pk": False, "nullable": True},
                }
            },
            "encounters": {
                "columns": {
                    "encounter_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "clinic_id": {"type": "INTEGER", "pk": False, "nullable": True},
                    "department": {"type": "TEXT", "pk": False, "nullable": True},
                    "visit_fee": {"type": "REAL", "pk": False, "nullable": True},
                    "visit_date": {"type": "DATE", "pk": False, "nullable": True},
                    "patient_email": {"type": "TEXT", "pk": False, "nullable": True},
                }
            },
            "unrelated_audit_logs": {
                "columns": {
                    "log_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "raw_blob": {"type": "TEXT", "pk": False, "nullable": True},
                }
            },
        },
        "relationships": [
            {
                "from_table": "encounters",
                "from_columns": ["clinic_id"],
                "to_table": "clinics",
                "to_columns": ["clinic_id"],
                "verified": True,
            }
        ],
    }
    return _SQLiteConnector(db_path, "clinic_db", schema_meta), {"sql": {"databases": {"clinic_db": schema_meta}}, "excel": {}}


def test_dynamic_schemas_data_minimization_partial_failure_and_followups(tmp_path):
    connector, full_schema = _healthcare_fixture(tmp_path)
    store = DashboardStore(tmp_path / "dash.db")
    rstore = ResultStore(tmp_path / "results")

    plan = {
        "title": "Clinic Encounters Dashboard",
        "description": "Dynamic healthcare overview",
        "filters": [
            {"id": "f_dept", "label": "Department", "table": "encounters", "column": "department", "filter_type": "category"},
            {"id": "f_date", "label": "Visit Date", "table": "encounters", "column": "visit_date", "filter_type": "date_range"},
        ],
        "widgets": [
            {
                "id": "w_kpi_fee",
                "widget_type": "kpi",
                "title": "Total Visit Fees",
                "question": "What is the total visit_fee across encounters?",
                "tables_used": ["encounters"],
                "measures": ["visit_fee"],
            },
            {
                "id": "w_dept_chart",
                "widget_type": "chart",
                "title": "Fees by Department",
                "question": "Show total visit_fee grouped by department in encounters.",
                "preferred_chart_type": "bar",
                "tables_used": ["encounters"],
                "dimensions": ["department"],
                "measures": ["visit_fee"],
                "drilldown_dimension": "department",
            },
            {
                "id": "w_broken",
                "widget_type": "chart",
                "title": "Broken Widget Test",
                "question": "Show broken_metric from encounters.",
                "tables_used": ["encounters"],
            },
        ],
    }
    provider = _RecordingDynamicProvider(
        "clinic_db",
        plan,
        [
            ("department", "SELECT department, SUM(visit_fee) AS total_fee FROM encounters GROUP BY department ORDER BY total_fee DESC"),
            ("city", "SELECT c.city, SUM(e.visit_fee) AS total_fee FROM encounters AS e JOIN clinics AS c ON e.clinic_id = c.clinic_id GROUP BY c.city"),
            ("total visit_fee", "SELECT SUM(visit_fee) AS total_visit_fee FROM encounters"),
        ],
        fail_keyword="broken_metric",
    )
    pipeline = AtlasPipeline({"clinic_db": connector}, {}, gemini=provider, qwen=object())
    orch = DashboardOrchestrator(pipeline, store=store, result_store=rstore)
    # Limit profiler to 2 tables so unrelated_audit_logs is excluded by selective ranking
    orch.profiler.max_tables = 2

    # 1. Explicit creation with partial failure resilience + data minimization check
    intent = classify_dashboard_intent("Build an encounters dashboard showing visit fees by department")
    resp, result, timing = orch.handle_request(
        intent,
        "Build an encounters dashboard showing visit fees by department",
        full_schema,
        owner="101",
        chat_id=10,
        request_id="req-unique-1",
    )
    dash = result["dashboard"]
    assert dash["title"] == "Clinic Encounters Dashboard"
    assert dash["version"] == 1
    assert len(dash["widgets"]) == 3
    by_id = {w["id"]: w for w in dash["widgets"]}
    assert by_id["w_kpi_fee"]["status"] == "ready"
    assert by_id["w_kpi_fee"]["rows"][0]["total_visit_fee"] == pytest.approx(730.0)
    assert by_id["w_dept_chart"]["status"] == "ready"
    assert by_id["w_broken"]["status"] == "error"  # Partial failure did NOT break healthy widgets!

    # Data minimization assertions on recorded external AI payloads
    serialized_calls = json.dumps(provider.calls)
    assert "alice@secret.test" not in serialized_calls
    assert "SENSITIVE_UNRELATED_AUDIT_PAYLOAD" not in serialized_calls
    planner_call = provider.calls[0]["payload"]
    assert "unrelated_audit_logs" not in planner_call["schema"]["tables"]
    assert "encounters" in planner_call["schema"]["tables"]

    # 2. Idempotency: retrying with same request_id returns the SAME dashboard without duplicating
    _, result_retry, _ = orch.handle_request(
        intent,
        "Build an encounters dashboard showing visit fees by department",
        full_schema,
        owner="101",
        chat_id=10,
        request_id="req-unique-1",
    )
    assert result_retry["dashboard"]["dashboard_id"] == dash["dashboard_id"]
    assert len(store.list_dashboards(101, chat_id=10)) == 1

    # 3. Follow-up modification: change chart type (bumps version, no duplicate dashboard)
    history = [{"role": "assistant", "content": resp.answer, "result": result}]
    mod_intent = classify_dashboard_intent("Change the department chart to a pie chart.", history)
    _, mod_res, _ = orch.handle_request(
        mod_intent, "Change the department chart to a pie chart.", full_schema, owner="101", chat_id=10
    )
    assert mod_res["dashboard"]["dashboard_id"] == dash["dashboard_id"]
    assert mod_res["dashboard"]["version"] == 2
    mod_by_id = {w["id"]: w for w in mod_res["dashboard"]["widgets"]}
    assert mod_by_id["w_dept_chart"]["visualization"]["chart_type"] == "pie"

    # 4. Follow-up modification: add widget
    add_intent = classify_dashboard_intent("Add a chart of visit fees by city.", history)
    _, add_res, _ = orch.handle_request(
        add_intent, "Add a chart of visit fees by city.", full_schema, owner="101", chat_id=10
    )
    assert add_res["dashboard"]["version"] == 3
    assert len(add_res["dashboard"]["widgets"]) == 4

    # 5. Refresh with active category filter (parameterized SQL injection, never raw interpolation!)
    filtered = orch.refresh_dashboard(
        dash["dashboard_id"],
        101,
        full_schema,
        widget_id="w_kpi_fee",
        filters=[{"id": "f_dept", "label": "Department", "table": "encounters", "column": "department", "filter_type": "category", "value": "Cardiology"}],
    )
    kpi_filtered = next(w for w in filtered["widgets"] if w["id"] == "w_kpi_fee")
    assert kpi_filtered["rows"][0]["total_visit_fee"] == pytest.approx(550.0)

    # 6. Retrieve without creating a duplicate
    ret_intent = classify_dashboard_intent("Show the dashboard again.", history)
    _, ret_res, _ = orch.handle_request(ret_intent, "Show the dashboard again.", full_schema, owner="101", chat_id=10)
    assert ret_res["dashboard"]["dashboard_id"] == dash["dashboard_id"]
    assert len(store.list_dashboards(101, chat_id=10)) == 1

    # 7. Version restore works
    restored = store.restore_version(dash["dashboard_id"], 101, 1)
    assert len(restored["widgets"]) == 3


def test_dynamic_dashboard_on_csv_spreadsheet_schema(tmp_path):
    """Verify dashboard works dynamically on an Excel/CSV DataFrame source with completely different columns."""
    from metadata.schema_inspector import compact_schema, inspect_dataframe

    df = pd.DataFrame({
        "warehouse": ["WH-East", "WH-East", "WH-West", "WH-North"],
        "stock_units": [100, 150, 220, 80],
        "unit_value": [12.5, 10.0, 8.0, 25.0],
        "recorded_date": pd.to_datetime(["2026-01-01", "2026-02-01", "2026-02-15", "2026-03-01"]),
    })
    excel_schema = {
        "sql": {"databases": {}},
        "excel": {
            "inventory_csv": compact_schema(inspect_dataframe(df, source_name="inventory_csv", sample_size=2))
        },
    }
    provider = _RecordingDynamicProvider(
        "inventory_csv",
        {
            "title": "Warehouse Inventory Dashboard",
            "widgets": [
                {"id": "w_stock", "widget_type": "kpi", "title": "Total Stock Units", "question": "Sum stock_units in inventory_csv"},
                {"id": "w_wh", "widget_type": "chart", "title": "Stock by Warehouse", "question": "Show stock_units by warehouse", "preferred_chart_type": "bar"},
            ],
        },
        [
            ("sum stock_units", "SELECT SUM(stock_units) AS total_units FROM inventory_csv"),
            ("warehouse", "SELECT warehouse, SUM(stock_units) AS units FROM inventory_csv GROUP BY warehouse ORDER BY units DESC"),
        ],
    )
    store = DashboardStore(tmp_path / "sheet_dash.db")
    rstore = ResultStore(tmp_path / "sheet_results")
    pipeline = AtlasPipeline({}, {"inventory_csv": df}, gemini=provider, qwen=object())
    orch = DashboardOrchestrator(pipeline, store=store, result_store=rstore)

    intent = classify_dashboard_intent("Create a dashboard for this inventory file")
    _, res, _ = orch.handle_request(intent, "Create a dashboard for this inventory file", excel_schema, owner="5", chat_id=1)
    dash = res["dashboard"]
    assert dash["title"] == "Warehouse Inventory Dashboard"
    assert dash["widgets"][0]["rows"][0]["total_units"] == 550
    assert len(dash["widgets"][1]["rows"]) == 3


def test_multi_user_security_and_isolation_via_api(tmp_path, monkeypatch):
    """Verify strict authentication, ownership, viewer/editor RBAC, and cross-user isolation on API endpoints."""
    import web_api.server as srv
    from auth.user_store import UserStore
    from memory.chat_history import ChatHistory

    test_db = tmp_path / "security_app.db"
    monkeypatch.setattr(srv, "USERS", UserStore(test_db))
    monkeypatch.setattr(srv, "CHATS", ChatHistory(test_db))
    monkeypatch.setattr(srv, "DASHBOARDS", DashboardStore(test_db))
    monkeypatch.setattr(srv, "RESULTS", ResultStore(tmp_path / "sec_results"))

    client = TestClient(srv.app)

    # Unauthenticated access blocked
    assert client.get("/api/dashboards").status_code == 401

    # Sign up User A
    r_a = client.post("/api/auth/signup", json={"name": "Alice", "email": "alice@example.com", "password": "Password123!"})
    assert r_a.status_code == 200
    user_a = r_a.json()["user"]
    cookie_a = r_a.cookies

    # Create a dashboard owned by User A directly in store
    dash_a = srv.DASHBOARDS.create_dashboard(
        owner_user_id=user_a["id"],
        title="Alice Private Board",
        definition={"source_id": "db_a"},
        widgets=[{"id": "w1", "widget_type": "kpi", "title": "Metric A", "question": "Count rows", "status": "ready"}],
    )
    dash_id = dash_a["dashboard_id"]

    # User A can read and patch
    assert client.get(f"/api/dashboards/{dash_id}", cookies=cookie_a).status_code == 200
    patch_a = client.patch(f"/api/dashboards/{dash_id}", json={"title": "Alice Board v2"}, cookies=cookie_a)
    assert patch_a.status_code == 200
    assert patch_a.json()["version"] == 2

    # Sign up User B
    client_b = TestClient(srv.app)
    r_b = client_b.post("/api/auth/signup", json={"name": "Bob", "email": "bob@example.com", "password": "Password123!"})
    assert r_b.status_code == 200
    user_b = r_b.json()["user"]
    cookie_b = r_b.cookies

    # User B MUST NOT access, list, edit, refresh, export, view versions, or delete User A's dashboard
    assert client_b.get("/api/dashboards", cookies=cookie_b).json() == []
    assert client_b.get(f"/api/dashboards/{dash_id}", cookies=cookie_b).status_code == 403
    assert client_b.patch(f"/api/dashboards/{dash_id}", json={"title": "Hacked"}, cookies=cookie_b).status_code == 403
    assert client_b.post(f"/api/dashboards/{dash_id}/refresh", json={}, cookies=cookie_b).status_code == 403
    assert client_b.get(f"/api/dashboards/{dash_id}/versions", cookies=cookie_b).status_code == 403
    assert client_b.get(f"/api/dashboards/{dash_id}/export", cookies=cookie_b).status_code == 403
    assert client_b.delete(f"/api/dashboards/{dash_id}", cookies=cookie_b).status_code == 403

    # Grant User B viewer permission: can read, CANNOT edit or delete
    perm_resp = client.post(
        f"/api/dashboards/{dash_id}/permissions",
        json={"target_user_id": user_b["id"], "role": "viewer"},
        cookies=cookie_a,
    )
    assert perm_resp.status_code == 200
    assert client_b.get(f"/api/dashboards/{dash_id}", cookies=cookie_b).status_code == 200
    assert client_b.patch(f"/api/dashboards/{dash_id}", json={"title": "Viewer Edit"}, cookies=cookie_b).status_code == 403
    assert client_b.delete(f"/api/dashboards/{dash_id}", cookies=cookie_b).status_code == 403
