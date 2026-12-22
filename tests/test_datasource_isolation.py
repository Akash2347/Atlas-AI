from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from agent.gemini_qwen_pipeline import (
    AtlasPipeline,
    DynamicSchemaBuilder,
    SQLQuery,
    SQLVerifier,
    _active_analysis_context,
)
from agent.schema_understanding import SchemaUnderstanding
from connectors.excel_connector import ExcelConnector
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from web_api import server


def _create_realestate_like_sqlite(path: Path) -> SQLAlchemyConnector:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE projects (
                project_id INTEGER PRIMARY KEY,
                project_name TEXT NOT NULL,
                city TEXT NOT NULL
            );
            CREATE TABLE bookings (
                booking_id INTEGER PRIMARY KEY,
                project_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                status TEXT NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(project_id)
            );
            INSERT INTO projects VALUES (1, 'Skyline Heights', 'Mumbai'), (2, 'Harbor View', 'Pune');
            INSERT INTO bookings VALUES
                (101, 1, 500000.0, 'Confirmed'),
                (102, 1, 300000.0, 'Confirmed'),
                (103, 2, 200000.0, 'Confirmed');
            """
        )
        conn.commit()
    finally:
        conn.close()
    return SQLAlchemyConnector(
        host="",
        port=0,
        username="",
        password="",
        database=str(path),
        dialect="sqlite",
        connection_id="sql_real_estate",
        label="RealEstateDB (SQLite Test)",
    )


def _create_excel_workbook(path: Path) -> dict[str, pd.DataFrame]:
    inv_df = pd.DataFrame(
        [
            {"sku_code": "SKU-1", "warehouse": "North", "stock_value": 1200.0, "units_on_hand": 40},
            {"sku_code": "SKU-2", "warehouse": "South", "stock_value": 800.0, "units_on_hand": 25},
        ]
    )
    suppliers_df = pd.DataFrame(
        [
            {"supplier_code": "SUP-A", "country": "Germany", "lead_days": 14},
            {"supplier_code": "SUP-B", "country": "Japan", "lead_days": 9},
        ]
    )
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        inv_df.to_excel(writer, sheet_name="Inventory", index=False)
        suppliers_df.to_excel(writer, sheet_name="Suppliers", index=False)
    return ExcelConnector(path).load_all()


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        ev_name = ""
        ev_data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                ev_data = line[len("data:"):].strip()
        if ev_name and ev_data:
            events.append((ev_name, json.loads(ev_data)))
    return events


class _StubQwen:
    model = "stub-qwen"

    def generate_json(self, system: str, user: str) -> dict:
        payload = json.loads(user)
        # Schema builder request
        if "sources" in payload and "question" not in payload:
            hints = {}
            for src in payload["sources"]:
                sid = str(src["source_id"])
                if src.get("kind") == "file":
                    tbl = (src.get("tables") or {}).get(sid) or {}
                    cols = {c: f"Column {c}" for c in (tbl.get("columns") or {})}
                    hints[sid] = {"columns": cols, "tables": {sid: {"description": f"Sheet {sid}"}}}
                else:
                    hints[sid] = {
                        "tables": {
                            t: {"description": f"Table {t}"}
                            for t in (src.get("tables") or {})
                        }
                    }
            return {"hints": hints, "unresolved": []}
        # Result interpretation request
        rows = payload.get("rows") or []
        return {
            "answer": f"Computed {len(rows)} row(s) from executed data: {json.dumps(rows[:2], default=str)}",
            "description": "",
            "visualization": {"recommended": False},
            "follow_up_suggestions": ["Break down further by group"],
        }


class _RecordingSQLProvider:
    model = "stub-sql"

    def __init__(self, *, force_cross_source_table: bool = False):
        self.seen_prompts: list[dict] = []
        self.lock = threading.Lock()
        self.force_cross_source_table = force_cross_source_table

    def generate_json(self, system: str, user: str) -> dict:
        payload = json.loads(user)
        with self.lock:
            self.seen_prompts.append(payload)
        sources = payload.get("sources") or []
        assert len(sources) >= 1
        src = sources[0]
        sid = str(src["source_id"])
        if self.force_cross_source_table:
            # Deliberately try to reference an unrelated table from the other datasource
            return {
                "source_id": sid,
                "sql": "SELECT COUNT(*) AS total FROM bookings JOIN Inventory ON bookings.booking_id = Inventory.units_on_hand",
                "parameters": [],
            }
        if src.get("kind") == "sql":
            return {
                "source_id": sid,
                "sql": "SELECT SUM(amount) AS total_amount, COUNT(*) AS record_count FROM bookings",
                "parameters": [],
            }
        # Spreadsheet source: quote the exact table/sheet name
        quoted = f'"{sid}"'
        return {
            "source_id": sid,
            "sql": f"SELECT SUM(stock_value) AS total_amount, COUNT(*) AS record_count FROM {quoted}",
            "parameters": [],
        }


@pytest.fixture()
def multi_source_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")

    db_path = tmp_path / "app_state.db"
    monkeypatch.setattr(server, "USERS", server.UserStore(db_path))
    monkeypatch.setattr(server, "CHATS", server.ChatHistory(db_path))
    monkeypatch.setattr(server, "DBS", server.DatabaseStore(db_path))
    monkeypatch.setattr(server, "EMAILS", server.EmailAccountStore(db_path))
    monkeypatch.setattr(server, "DASHBOARDS", server.DashboardStore(db_path))
    monkeypatch.setattr(server, "KNOWLEDGE", server.KnowledgeStore(db_path))
    monkeypatch.setattr(server, "UPLOAD_ROOT", tmp_path / "uploads")
    monkeypatch.setattr("config.SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "schema_cache.jsonl"))
    monkeypatch.setattr("config.SQL_GENERATION_SCHEMA_PATH", str(tmp_path / "sql_gen_schema.json"))
    monkeypatch.setattr("agent.gemini_qwen_pipeline.SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "schema_cache.jsonl"))
    monkeypatch.setattr("agent.gemini_qwen_pipeline.SQL_GENERATION_SCHEMA_PATH", str(tmp_path / "sql_gen_schema.json"))
    monkeypatch.setattr("agent.schema_understanding.SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "schema_cache.jsonl"))
    monkeypatch.setattr("agent.schema_understanding.SQL_GENERATION_SCHEMA_PATH", str(tmp_path / "sql_gen_schema.json"))
    monkeypatch.setattr("agent.schema_understanding.SCHEMA_UNDERSTANDING_ENABLED", False)
    monkeypatch.setattr("agent.gemini_qwen_pipeline.QwenClient", _StubQwen)

    server._workspaces.clear()
    user, _ = server.USERS.create_user("Isolation Analyst", "iso@example.com", "StrongPass!123")
    server.app.dependency_overrides[server._current_user] = lambda: user

    sql_connector = _create_realestate_like_sqlite(tmp_path / "realestate_test.db")
    excel_dir = tmp_path / "uploads" / str(user["id"])
    excel_dir.mkdir(parents=True, exist_ok=True)
    excel_file = excel_dir / "warehouse_ops_11223344.xlsx"
    sheets = _create_excel_workbook(excel_file)

    ws = server.workspace(user["id"])
    with ws.state_lock:
        ws.connectors = {sql_connector.connection_id: sql_connector}
        ws.sheets = dict(sheets)
        ws.agent = None
        ws.cached_schema = None
        ws.cached_schemas.clear()
        ws.dirty_sources.clear()
        ws.source_agent_schemas.clear()

    client = TestClient(server.app)
    try:
        yield {
            "client": client,
            "user": user,
            "ws": ws,
            "sql_id": sql_connector.connection_id,
            "sql_connector": sql_connector,
            "excel_file": excel_file,
            "excel_source_id": f"file:{excel_file.name}",
            "tmp_path": tmp_path,
        }
    finally:
        server.app.dependency_overrides.clear()
        sql_connector.close()
        server._workspaces.clear()


def test_overview_and_schema_endpoints_isolate_sql_and_excel_sources(multi_source_env):
    client = multi_source_env["client"]
    ws = multi_source_env["ws"]
    sql_id = multi_source_env["sql_id"]
    excel_id = multi_source_env["excel_source_id"]

    # 1. Overview lists SQL DB and Excel workbook as separate canonical sources
    ov = client.get("/api/overview")
    assert ov.status_code == 200
    sources = ov.json()["sources"]
    ids = {s["id"] for s in sources}
    assert sql_id in ids
    assert excel_id in ids
    excel_meta = next(s for s in sources if s["id"] == excel_id)
    assert excel_meta["kind"] == "excel"
    assert excel_meta["label"] == "warehouse_ops.xlsx"
    assert len(excel_meta["sheets"]) == 2

    # 2. Scoped /api/schema for SQL DB returns ONLY SQL tables/relationships and ZERO Excel sheets
    sql_schema_resp = client.get(f"/api/schema?source_id={sql_id}")
    assert sql_schema_resp.status_code == 200
    sql_body = sql_schema_resp.json()
    assert sql_body["source_id"] == sql_id
    assert set(sql_body["schema"]["sql"].keys()) == {sql_id}
    assert sql_body["schema"]["excel"] == {}
    assert set(sql_body["schema"]["sql"][sql_id]["tables"].keys()) == {"projects", "bookings"}
    assert len(sql_body["schema"]["sql"][sql_id]["relationships"]) == 1

    # 3. Scoped /api/schema for Excel workbook returns ONLY Excel sheets and ZERO SQL tables
    excel_schema_resp = client.get(f"/api/schema?source_id={excel_id}")
    assert excel_schema_resp.status_code == 200
    excel_body = excel_schema_resp.json()
    assert excel_body["source_id"] == excel_id
    assert excel_body["schema"]["sql"] == {}
    assert len(excel_body["schema"]["excel"]) == 2
    sheet_names = {meta["sheet"] for meta in excel_body["schema"]["excel"].values()}
    assert sheet_names == {"Inventory", "Suppliers"}
    # Ensure zero SQL table names leaked
    for key in excel_body["schema"]["excel"]:
        assert "bookings" not in key.lower()
        assert "projects" not in key.lower()

    # 4. Unknown source_id returns 404 (never silently falls back to another source)
    missing = client.get("/api/schema?source_id=nonexistent_source")
    assert missing.status_code == 404

    # 5. Refreshing ONLY SQL source preserves Excel cached schema untouched
    assert sql_id in ws.cached_schemas
    assert excel_id in ws.cached_schemas
    sentinel_excel_cache = ws.cached_schemas[excel_id]
    refresh_resp = client.get(f"/api/schema?source_id={sql_id}&refresh=true")
    assert refresh_resp.status_code == 200
    assert ws.cached_schemas[excel_id] is sentinel_excel_cache


def test_identical_questions_against_different_sources_and_followup_isolation(multi_source_env):
    client = multi_source_env["client"]
    ws = multi_source_env["ws"]
    sql_id = multi_source_env["sql_id"]
    excel_id = multi_source_env["excel_source_id"]

    provider = _RecordingSQLProvider()
    qwen = _StubQwen()

    # Attach stub providers on ws.agent so isolated_agent_for_request inherits them
    base_agent = server.agent_for(ws)
    base_agent.pipeline.sql_provider = provider
    base_agent.pipeline.generator.provider = provider
    base_agent.pipeline.qwen = qwen
    base_agent.pipeline.interpreter.qwen = qwen
    base_agent.pipeline.schema_builder.qwen = qwen

    # Turn 1: Ask against SQL DB
    r1 = client.post("/api/chat/ask", json={"question": "What is the total amount?", "source_id": sql_id})
    assert r1.status_code == 200
    ev1 = _parse_sse_events(r1.text)
    ans1 = next(data for name, data in ev1 if name == "answer")
    chat_id = ans1["chat_id"]
    assert ans1["result"]["source_id"] == sql_id
    assert ans1["result"]["rows"][0]["total_amount"] == 1000000.0
    assert ans1["result"]["rows"][0]["record_count"] == 3

    # Verify prompt sent to SQL provider contained ONLY SQL DB schema, ZERO Excel sheets!
    p1 = provider.seen_prompts[-1]
    assert [s["source_id"] for s in p1["sources"]] == [sql_id]
    assert p1["sql_generation_schema"]["excel"] == {}
    assert set(p1["sql_generation_schema"]["sql"]["databases"].keys()) == {sql_id}

    # Turn 2: Follow-up in same chat OMITTING source_id -> must preserve sql_id automatically!
    r2 = client.post("/api/chat/ask", json={"question": "And what about its count?", "chat_id": chat_id})
    assert r2.status_code == 200
    ev2 = _parse_sse_events(r2.text)
    ans2 = next(data for name, data in ev2 if name == "answer")
    assert ans2["result"]["source_id"] == sql_id
    assert ans2["result"]["rows"][0]["total_amount"] == 1000000.0

    # Turn 3: Switch source in the SAME chat to the Excel workbook with the IDENTICAL question!
    r3 = client.post("/api/chat/ask", json={"question": "What is the total amount?", "chat_id": chat_id, "source_id": excel_id})
    assert r3.status_code == 200
    ev3 = _parse_sse_events(r3.text)
    ans3 = next(data for name, data in ev3 if name == "answer")
    assert ans3["result"]["source_id"] == excel_id
    assert ans3["result"]["source_kind"] == "spreadsheet"
    assert ans3["result"]["rows"][0]["total_amount"] == 2000.0
    assert ans3["result"]["rows"][0]["record_count"] == 2

    # Verify Turn 3 prompt contained ONLY the Excel workbook, ZERO SQL DB schema, and ZERO leaked SQL DB active_analysis!
    p3 = provider.seen_prompts[-1]
    assert p3["sql_generation_schema"]["sql"]["databases"] == {}
    assert len(p3["sql_generation_schema"]["excel"]) == 2
    assert all(s["kind"] == "file" for s in p3["sources"])
    assert p3["active_analysis"] == {}

    # GET /api/chats/{chat_id} reports active_source_id as the latest switched source
    chat_resp = client.get(f"/api/chats/{chat_id}")
    assert chat_resp.status_code == 200
    assert chat_resp.json()["active_source_id"] == excel_id


def test_concurrent_conversations_different_sources_have_zero_leakage(multi_source_env):
    client = multi_source_env["client"]
    ws = multi_source_env["ws"]
    sql_id = multi_source_env["sql_id"]
    excel_id = multi_source_env["excel_source_id"]

    provider = _RecordingSQLProvider()
    qwen = _StubQwen()
    base_agent = server.agent_for(ws)
    base_agent.pipeline.sql_provider = provider
    base_agent.pipeline.generator.provider = provider
    base_agent.pipeline.qwen = qwen
    base_agent.pipeline.interpreter.qwen = qwen
    base_agent.pipeline.schema_builder.qwen = qwen

    def run_for_source(target_source_id: str):
        resp = client.post(
            "/api/chat/ask",
            json={"question": "Show total amount and record count", "source_id": target_source_id},
        )
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        return next(data for name, data in events if name == "answer")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_sql = pool.submit(run_for_source, sql_id)
        f_excel = pool.submit(run_for_source, excel_id)
        ans_sql = f_sql.result(timeout=15)
        ans_excel = f_excel.result(timeout=15)

    assert ans_sql["result"]["source_id"] == sql_id
    assert ans_sql["result"]["rows"][0]["total_amount"] == 1000000.0
    assert ans_excel["result"]["source_id"] == excel_id
    assert ans_excel["result"]["rows"][0]["total_amount"] == 2000.0

    # Every recorded SQL prompt must contain strictly ONE datasource kind (never both SQL and Excel!)
    for prompt in provider.seen_prompts:
        has_sql = bool((prompt["sql_generation_schema"].get("sql") or {}).get("databases"))
        has_excel = bool(prompt["sql_generation_schema"].get("excel"))
        assert has_sql ^ has_excel, "SQL generation prompt mixed SQL and Excel schemas!"


def test_cross_source_join_and_disconnected_source_are_strictly_rejected(multi_source_env):
    client = multi_source_env["client"]
    ws = multi_source_env["ws"]
    sql_id = multi_source_env["sql_id"]

    # 1. Explicit disconnected source_id returns SOURCE_NOT_CONNECTED error (never silently falls back)
    r_missing = client.post(
        "/api/chat/ask",
        json={"question": "Show totals", "source_id": "disconnected_db_999"},
    )
    assert r_missing.status_code == 200
    ev_missing = _parse_sse_events(r_missing.text)
    err = next(data for name, data in ev_missing if name == "error")
    assert err["code"] == "SOURCE_NOT_CONNECTED"

    # 2. Cross-source table reference / join in generated SQL is rejected by SQLVerifier
    bad_provider = _RecordingSQLProvider(force_cross_source_table=True)
    qwen = _StubQwen()
    base_agent = server.agent_for(ws)
    base_agent.pipeline.sql_provider = bad_provider
    base_agent.pipeline.generator.provider = bad_provider
    base_agent.pipeline.qwen = qwen
    base_agent.pipeline.interpreter.qwen = qwen
    base_agent.pipeline.schema_builder.qwen = qwen

    r_bad = client.post(
        "/api/chat/ask",
        json={"question": "Join bookings with Inventory", "source_id": sql_id},
    )
    assert r_bad.status_code == 200
    ev_bad = _parse_sse_events(r_bad.text)
    assert any(name == "error" for name, _ in ev_bad)
    assert not any(name == "answer" for name, _ in ev_bad)


def test_cache_key_isolation_for_dynamic_schema_builder_and_active_analysis():
    # DynamicSchemaBuilder keys include both authorization_context and source_id
    src_a = {"source_id": "db_a", "kind": "sql", "dialect": "mssql", "database_name": "SharedName"}
    src_b = {"source_id": "db_b", "kind": "sql", "dialect": "mssql", "database_name": "SharedName"}
    k_user1_a = DynamicSchemaBuilder._source_key(src_a, authorization_context="user_1")
    k_user1_b = DynamicSchemaBuilder._source_key(src_b, authorization_context="user_1")
    k_user2_a = DynamicSchemaBuilder._source_key(src_a, authorization_context="user_2")
    assert len({k_user1_a, k_user1_b, k_user2_a}) == 3

    # _active_analysis_context refuses to carry forward SQL from a different datasource
    history = [
        {"role": "user", "content": "Show total sales by project"},
        {
            "role": "assistant",
            "content": "Total sales...",
            "result": {
                "source_id": "sql_real_estate",
                "sql": "SELECT project_id, SUM(amount) FROM bookings GROUP BY project_id",
                "analysis_context": {
                    "question": "Show total sales by project",
                    "source_id": "sql_real_estate",
                    "sql": "SELECT project_id, SUM(amount) FROM bookings GROUP BY project_id",
                    "execution_status": "success",
                },
            },
        },
    ]
    # Same source -> context preserved
    same_ctx = _active_analysis_context(
        "and now compare its top rows", history, allowed_source_ids={"sql_real_estate"}
    )
    assert same_ctx.get("source_id") == "sql_real_estate"
    # Different source -> context strictly excluded
    diff_ctx = _active_analysis_context(
        "and now compare its top rows", history, allowed_source_ids={"file:warehouse_ops.xlsx"}
    )
    assert diff_ctx == {}
