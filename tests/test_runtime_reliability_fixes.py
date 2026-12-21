"""Regression & integration tests for Rust Inference Engine startup and Dashboard Ask schema reliability.

Clearly separates:
  - Controlled / mocked unit & FastAPI tests (always deterministic, zero external API calls).
  - Real compiled `atlas-inference-engine.exe` lifecycle tests on ephemeral ports.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from agent.gemini_qwen_pipeline import (
    AtlasPipeline,
    DynamicSchemaBuilder,
    ModelGatewayError,
    SCHEMA_UNAVAILABLE_MESSAGE,
    SQLQuery,
    SchemaUnavailableError,
    _source_records,
    validate_analytical_schema,
)
from agent.inference.rust_process import RustInferenceProcessManager, resolve_rust_binary
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from metadata.schema_inspector import invalidate_cached_sql_schema
import web_api.server as srv


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _require_rust_binary() -> Path:
    b = resolve_rust_binary()
    if b is None:
        pytest.skip("atlas-inference-engine binary not built")
    return b


# =============================================================================
# PART 1 — RUST INFERENCE ENGINE LIFECYCLE TESTS (REAL BINARY ON EPHEMERAL PORT)
# =============================================================================

def test_rust_process_manager_starts_deduplicates_and_shuts_down_real_binary():
    binary = _require_rust_binary()
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    token = "test-managed-rust-token-0123456789"
    mgr = RustInferenceProcessManager()

    try:
        st1 = mgr.ensure_running(base_url=url, auth_token=token, binary_path=binary, startup_timeout_s=10.0)
        assert st1.ready is True
        assert st1.status == "started"
        assert st1.category == "ok"
        assert st1.owned is True
        assert st1.pid is not None

        # Repeated startup must NOT create a duplicate process
        st2 = mgr.ensure_running(base_url=url, auth_token=token, binary_path=binary, startup_timeout_s=10.0)
        assert st2.ready is True
        assert st2.status == "already_running"
        assert st2.pid == st1.pid
        assert st2.owned is True

        # Wrong token against the running service must be classified as authentication_failed
        other_mgr = RustInferenceProcessManager()
        st_bad = other_mgr.ensure_running(base_url=url, auth_token="wrong-token-value", binary_path=binary)
        assert st_bad.ready is False
        assert st_bad.category == "authentication_failed"

        # A second manager with the valid token adopts without owning and must NOT kill on shutdown
        st_adopt = other_mgr.ensure_running(base_url=url, auth_token=token, binary_path=binary)
        assert st_adopt.ready is True
        assert st_adopt.status == "already_running"
        assert st_adopt.owned is False
        other_mgr.shutdown()

        # Process must still be alive after non-owner shutdown
        st_still = mgr.ensure_running(base_url=url, auth_token=token, binary_path=binary)
        assert st_still.ready is True
    finally:
        mgr.shutdown()

    # After owner shutdown, port must no longer be listening
    time.sleep(0.25)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        assert s.connect_ex(("127.0.0.1", port)) != 0


def test_rust_process_manager_detects_port_conflict_safely():
    binary = _require_rust_binary()
    port = _free_port()

    class _NonAtlasHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"service":"unrelated-app","status":"ok"}')

    dummy = ThreadingHTTPServer(("127.0.0.1", port), _NonAtlasHandler)
    t = threading.Thread(target=dummy.serve_forever, daemon=True)
    t.start()
    try:
        mgr = RustInferenceProcessManager()
        st = mgr.ensure_running(
            base_url=f"http://127.0.0.1:{port}",
            auth_token="conflict-test-token-123456",
            binary_path=binary,
        )
        assert st.ready is False
        assert st.category == "port_conflict"
        assert st.owned is False
    finally:
        dummy.shutdown()
        dummy.server_close()


def test_rust_process_manager_handles_missing_token_and_python_rollback(monkeypatch):
    mgr = RustInferenceProcessManager()

    # Missing token with explicit URL -> configuration error, no secrets leaked
    st_missing = mgr.ensure_running(base_url=f"http://127.0.0.1:{_free_port()}", auth_token="")
    assert st_missing.ready is False
    assert st_missing.category == "configuration"

    # Explicit Python rollback -> disabled without launching Rust
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")
    st_py = mgr.ensure_running()
    assert st_py.ready is False
    assert st_py.status == "disabled"
    assert st_py.category == "disabled"


# =============================================================================
# PART 2 — /api/model/health STRUCTURED TRANSPORT & PROVIDER DISTINCTION
# =============================================================================

def _make_auth_override():
    return {"id": 9001, "name": "Test User", "email": "test@example.com", "role": "user"}


def test_model_health_distinguishes_rust_unavailable_vs_provider_down_vs_healthy(monkeypatch):
    fake_user = _make_auth_override()
    srv.app.dependency_overrides[srv._current_user] = lambda: fake_user
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "rust")
    monkeypatch.setenv("ATLAS_INFERENCE_TOKEN", "health-test-secret-token-9999")
    dead_port = _free_port()
    monkeypatch.setenv("ATLAS_INFERENCE_URL", f"http://127.0.0.1:{dead_port}")
    monkeypatch.setenv("AMD_API_KEY", "amd-dummy-key-123456")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-dummy-key-123456")

    try:
        # Use Client without triggering lifespan spawn so we test the dead-port path cleanly
        client = TestClient(srv.app)

        # 1. Rust service unreachable -> structured HTTP 200 (NOT 500!), AMD NOT falsely marked unhealthy
        r_down = client.get("/api/model/health?provider=amd")
        assert r_down.status_code == 200
        body_down = r_down.json()
        assert body_down["provider"] == "amd"
        assert body_down["transport"] == "rust"
        assert body_down["service_available"] is False
        assert body_down["provider_available"] is None
        assert body_down["reachable"] is None
        assert body_down["category"] == "rust_service_unavailable"
        assert "health-test-secret-token-9999" not in json.dumps(body_down)

        # Gemini health also reports Rust service unavailable cleanly without HTTP 500
        r_gem_down = client.get("/api/model/health?provider=gemini")
        assert r_gem_down.status_code == 200
        gem_down = r_gem_down.json()
        assert gem_down["transport"] == "rust"
        assert gem_down["service_available"] is False
        assert gem_down["provider_available"] is None
        assert gem_down["category"] == "rust_service_unavailable"

        # 2. Rust service reachable, AMD provider unavailable
        from agent.gemini_qwen_pipeline import AMDTokenLabClient
        monkeypatch.setattr(
            AMDTokenLabClient,
            "check_connection",
            lambda self: {"configured": True, "reachable": False, "model_available": False},
        )
        r_amd_down = client.get("/api/model/health?provider=amd")
        assert r_amd_down.status_code == 200
        amd_down = r_amd_down.json()
        assert amd_down["transport"] == "rust"
        assert amd_down["service_available"] is True
        assert amd_down["provider_available"] is False
        assert amd_down["reachable"] is False
        assert amd_down["category"] == "provider_unavailable"

        # 3. Rust service reachable, AMD provider healthy
        monkeypatch.setattr(
            AMDTokenLabClient,
            "check_connection",
            lambda self: {"configured": True, "reachable": True, "model_available": True},
        )
        r_amd_ok = client.get("/api/model/health?provider=amd")
        assert r_amd_ok.status_code == 200
        amd_ok = r_amd_ok.json()
        assert amd_ok["transport"] == "rust"
        assert amd_ok["service_available"] is True
        assert amd_ok["provider_available"] is True
        assert amd_ok["reachable"] is True
        assert amd_ok["category"] == "ok"

        # 4. Explicit Python rollback preserves health checks cleanly
        monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")
        r_py = client.get("/api/model/health?provider=amd")
        assert r_py.status_code == 200
        assert r_py.json()["transport"] == "python"
        assert r_py.json()["provider_available"] is True
    finally:
        srv.app.dependency_overrides.pop(srv._current_user, None)


# =============================================================================
# PART 3 — PIPELINE SCHEMA GUARDS & DASHBOARD ASK RECOVERY / ISOLATION TESTS
# =============================================================================

def test_pipeline_and_source_records_reject_none_empty_and_malformed_schema():
    # _source_records never raises AttributeError on None or malformed shapes
    with pytest.raises(SchemaUnavailableError):
        _source_records(None)  # type: ignore[arg-type]
    assert _source_records({"sql": None, "excel": "bad"}) == []

    # validate_analytical_schema rejects None, empty, and malformed schemas
    for bad in (None, {}, {"sql": None}, {"sql": {"databases": {}}, "excel": {}}, {"sql": {"databases": {"db1": {"tables": {}}}}}):
        with pytest.raises(SchemaUnavailableError) as exc_info:
            validate_analytical_schema(bad)
        assert SCHEMA_UNAVAILABLE_MESSAGE in str(exc_info.value)

    # DynamicSchemaBuilder.build rejects None cleanly
    builder = DynamicSchemaBuilder(qwen=None)
    with pytest.raises(SchemaUnavailableError):
        builder.build(None)  # type: ignore[arg-type]

    # AtlasPipeline.run fails BEFORE calling SQL generator on None or empty schema
    sql_gen_called = {"count": 0}

    class _StubProvider:
        model = "stub"

        def generate_json(self, *args, **kwargs):
            sql_gen_called["count"] += 1
            return {}

    pipe = AtlasPipeline({}, {}, provider="amd")
    pipe.sql_provider = _StubProvider()
    pipe.generator.provider = pipe.sql_provider
    for bad in (None, {}, {"sql": {"databases": {}}, "excel": {}}):
        with pytest.raises(SchemaUnavailableError):
            pipe.run("What are top projects?", bad)  # type: ignore[arg-type]
    assert sql_gen_called["count"] == 0


def _create_sqlite_fixture(tmp_path: Path) -> tuple[SQLAlchemyConnector, Path]:
    db_path = tmp_path / "dash_ask_fixture.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE sales (sale_id INTEGER PRIMARY KEY, region TEXT NOT NULL, revenue REAL NOT NULL)")
    conn.executemany(
        "INSERT INTO sales (sale_id, region, revenue) VALUES (?, ?, ?)",
        [(1, "North", 1000.0), (2, "South", 2500.0), (3, "North", 1500.0)],
    )
    conn.commit()
    conn.close()
    connector = SQLAlchemyConnector(
        host="", port=None, username="", password="",
        database=str(db_path), connection_id="dash_src_1", label="Sales Fixture", dialect="sqlite",
    )
    return connector, db_path


def test_dashboard_ask_recovery_invalidation_failure_auth_and_concurrency(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")

    connector, _ = _create_sqlite_fixture(tmp_path)
    user_id = 9101
    fake_user = {"id": user_id, "name": "Analyst", "email": "analyst@example.com", "role": "user"}

    # Isolated DashboardStore & Workspace
    from memory.dashboard_store import DashboardStore
    dash_store = DashboardStore(tmp_path / "dashboards.db")
    rec = dash_store.create_dashboard(
        owner_user_id=user_id,
        title="Regional Sales Dashboard",
        description="Test dashboard",
        definition={"title": "Regional Sales Dashboard"},
        widgets=[
            {
                "id": "w1",
                "title": "Revenue by Region",
                "widget_type": "chart",
                "source_id": "dash_src_1",
                "sql": "SELECT region, SUM(revenue) AS total_revenue FROM sales GROUP BY region",
                "status": "ready",
                "rows": [{"region": "North", "total_revenue": 2500.0}, {"region": "South", "total_revenue": 2500.0}],
                "columns": ["region", "total_revenue"],
            }
        ],
        filters=[],
        layout=[],
    )
    dash_id = rec["dashboard_id"]

    # Deterministic SQL generator & Qwen stub (never calls external network)
    gen_calls = {"count": 0}

    class _FakeSQLProvider:
        model = "DeepSeek-V4.1-Flash"

        def generate_json(self, system, user):
            gen_calls["count"] += 1
            return {
                "database_id": "dash_src_1",
                "sql": "SELECT region, SUM(revenue) AS total_revenue FROM sales GROUP BY region ORDER BY total_revenue DESC",
                "parameters": [],
                "explanation": "Sum revenue by region",
            }

    class _FakeQwen:
        model = "qwen3.5:27b"

        def generate_json(self, system, user):
            return {
                "answer": "North and South each recorded 2,500 in total revenue.",
                "description": "Both regions generated 2,500.",
                "visualization": {"recommended": True, "chart_type": "bar", "x_axis": "region", "y_axis": "total_revenue"},
            }

    ws = srv.Workspace(authorization_context=str(user_id), sql_provider="amd", sql_model="DeepSeek-V4.1-Flash")
    ws.connectors["dash_src_1"] = connector
    # Pre-create workspace agent with stub providers & schema=None (simulating post-restart/invalidation state)
    base_agent = srv.DataAgent(
        sql_connectors=dict(ws.connectors),
        excel_sources={},
        llm_provider="amd",
        sql_model="DeepSeek-V4.1-Flash",
        authorization_context=str(user_id),
    )
    base_agent.pipeline.sql_provider = _FakeSQLProvider()
    base_agent.pipeline.generator.provider = base_agent.pipeline.sql_provider
    base_agent.pipeline.qwen = _FakeQwen()
    base_agent.pipeline.interpreter.qwen = base_agent.pipeline.qwen
    base_agent.pipeline.schema_builder.qwen = base_agent.pipeline.qwen
    base_agent._schema = None
    ws.agent = base_agent

    monkeypatch.setattr(srv, "DASHBOARDS", dash_store)
    monkeypatch.setattr(srv, "workspace", lambda uid: ws)
    monkeypatch.setattr(srv, "_sync_workspace_provider", lambda _ws: {"provider": "amd", "model": "DeepSeek-V4.1-Flash"})
    monkeypatch.setattr(srv.DBS, "list_connections", lambda uid: [{"id": "dash_src_1"}] if uid == user_id else [])
    srv.app.dependency_overrides[srv._current_user] = lambda: fake_user

    client = TestClient(srv.app)
    try:
        # 1. Schema is None -> recovers automatically via build_schema_context() and answers!
        r1 = client.post(f"/api/dashboards/{dash_id}/ask", json={"question": "Compare revenue by region"})
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["row_count"] == 2
        assert "SELECT" in (b1.get("sql") or "").upper()
        assert ws.agent._schema is not None

        # 2. Valid cached schema -> normal dashboard Ask succeeds
        r2 = client.post(f"/api/dashboards/{dash_id}/ask", json={"question": "Show top regions by revenue"})
        assert r2.status_code == 200
        assert r2.json()["row_count"] == 2

        # 3. Schema cache invalidation + malformed cached schema -> safely reloads and succeeds
        invalidate_cached_sql_schema(connector)
        ws.agent._schema = {"sql": None, "excel": {}}
        r3 = client.post(f"/api/dashboards/{dash_id}/ask", json={"question": "Total revenue per region"})
        assert r3.status_code == 200
        assert r3.json()["row_count"] == 2

        # 4. Concurrent dashboard Ask requests on cold schema (6 threads)
        invalidate_cached_sql_schema(connector)
        ws.agent._schema = None

        def _ask_once(i: int):
            resp = client.post(f"/api/dashboards/{dash_id}/ask", json={"question": f"Revenue by region check {i}"})
            return resp.status_code, resp.json().get("row_count")

        with ThreadPoolExecutor(max_workers=6) as pool:
            conc = list(pool.map(_ask_once, range(6)))
        assert all(code == 200 and rc == 2 for code, rc in conc), conc

        # 5. Datasource temporarily unavailable / schema reload fails -> HTTP 503 SCHEMA_UNAVAILABLE, zero SQL generated
        calls_before = gen_calls["count"]
        ws.agent._schema = None
        ws.connectors.clear()
        monkeypatch.setattr(srv.DBS, "list_connections", lambda uid: [{"id": "dash_src_1"}] if uid == user_id else [])
        monkeypatch.setattr(srv.DBS, "build_connector", lambda uid, sid: (_ for _ in ()).throw(ConnectionError("db offline")))
        r_fail = client.post(f"/api/dashboards/{dash_id}/ask", json={"question": "Show revenue"})
        assert r_fail.status_code == 503
        body_fail = r_fail.json()
        assert body_fail["error"]["code"] == "SCHEMA_UNAVAILABLE"
        assert body_fail["error"]["message"] == SCHEMA_UNAVAILABLE_MESSAGE
        assert body_fail["error"].get("correlation_id")
        assert gen_calls["count"] == calls_before  # No SQL generated against missing schema

        # 6. Unauthorized datasource access (source owned by another user) -> HTTP 403, zero SQL generated
        other_rec = dash_store.create_dashboard(
            owner_user_id=user_id,
            title="Foreign Source Dashboard",
            description="",
            definition={"title": "Foreign Source Dashboard"},
            widgets=[{"id": "w_foreign", "title": "Secret", "widget_type": "kpi", "source_id": "foreign_db_999", "status": "ready", "rows": [], "columns": []}],
            filters=[],
            layout=[],
        )

        class _FakeConn:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql, params=None):
                class _Cur:
                    def fetchone(self):
                        return (1,) if params and params[0] == "foreign_db_999" else None
                return _Cur()

        monkeypatch.setattr(srv.DBS, "list_connections", lambda uid: [])
        monkeypatch.setattr(srv.DBS, "_connect", lambda: _FakeConn())
        r_unauth = client.post(f"/api/dashboards/{other_rec['dashboard_id']}/ask", json={"question": "Show secret sales"})
        assert r_unauth.status_code == 403
        assert gen_calls["count"] == calls_before
    finally:
        srv.app.dependency_overrides.pop(srv._current_user, None)
        connector.close()
