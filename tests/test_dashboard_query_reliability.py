"""Permanent regression tests for:
  A. Scope-aware SQL GROUP BY / CTE / Window / HAVING / UNION validation.
  B. Evidence-first Dashboard Ask routing, filter/dimension checks & strict mixed-auth rejection.
  C. Structured provider/model/transport error classification, retry policy & normal-vs-dashboard parity.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from agent.dashboard.sql_guard import validate_analytical_sql
from agent.gemini_qwen_pipeline import AtlasPipeline, ModelGatewayError
from connectors.sqlalchemy_connector import SQLAlchemyConnector
import web_api.server as srv


_SCHEMA = {
    "tables": {
        "project": {
            "name": "project",
            "columns": {
                "project_id": {"type": "INTEGER", "primary_key": True},
                "project_name": {"type": "NVARCHAR(100)"},
                "city_id": {"type": "INTEGER"},
            },
        },
        "city": {
            "name": "city",
            "columns": {
                "city_id": {"type": "INTEGER", "primary_key": True},
                "city_name": {"type": "NVARCHAR(100)"},
            },
        },
        "booking": {
            "name": "booking",
            "columns": {
                "booking_id": {"type": "INTEGER", "primary_key": True},
                "project_id": {"type": "INTEGER"},
                "total_sale_value": {"type": "DECIMAL(16, 2)"},
                "booking_date": {"type": "DATE"},
                "booking_status": {"type": "NVARCHAR(30)"},
            },
        },
    },
    "relationships": [
        {"from_table": "booking", "from_columns": ["project_id"], "to_table": "project", "to_columns": ["project_id"]},
        {"from_table": "project", "from_columns": ["city_id"], "to_table": "city", "to_columns": ["city_id"]},
    ],
}


# =============================================================================
# A. SQL GROUPING & SCOPE TESTS
# =============================================================================

@pytest.mark.parametrize(
    "name,dialect,sql",
    [
        (
            "simple_agg",
            "mssql",
            "SELECT p.project_name, COUNT(*) AS booking_count, SUM(b.total_sale_value) AS total_sale_value "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name",
        ),
        (
            "cte_outer_projection_no_groupby",
            "mssql",
            "WITH project_metrics AS ("
            "  SELECT p.project_name, COUNT(*) AS booking_count, SUM(b.total_sale_value) AS total_sale_value "
            "  FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name"
            ") SELECT project_name, booking_count, total_sale_value FROM project_metrics ORDER BY total_sale_value DESC",
        ),
        (
            "cte_outer_window_share_of_total",
            "mssql",
            "WITH project_metrics AS ("
            "  SELECT p.project_name, COUNT(*) AS booking_count, SUM(b.total_sale_value) AS total_sale_value "
            "  FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name"
            ") SELECT TOP 10 project_name, booking_count, total_sale_value, "
            "  100.0 * total_sale_value / NULLIF(SUM(total_sale_value) OVER (), 0) AS share_pct "
            "FROM project_metrics ORDER BY total_sale_value DESC",
        ),
        (
            "multiple_chained_ctes",
            "mssql",
            "WITH base AS (SELECT project_id, SUM(total_sale_value) AS total_sale_value FROM booking GROUP BY project_id), "
            "named AS (SELECT p.project_name, b.total_sale_value FROM base b JOIN project p ON p.project_id = b.project_id) "
            "SELECT project_name, total_sale_value, RANK() OVER (ORDER BY total_sale_value DESC) AS rnk FROM named",
        ),
        (
            "nested_derived_table",
            "mssql",
            "SELECT d.project_name, d.total_sale_value FROM ("
            "  SELECT p.project_name, SUM(b.total_sale_value) AS total_sale_value "
            "  FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name"
            ") d ORDER BY d.total_sale_value DESC",
        ),
        (
            "group_by_alias_postgres",
            "postgresql",
            "SELECT p.project_name AS proj, SUM(b.total_sale_value) AS rev "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY proj",
        ),
        (
            "group_by_positional_sqlite",
            "sqlite",
            "SELECT p.project_name, SUM(b.total_sale_value) AS rev "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY 1",
        ),
        (
            "having_with_aggregate_alias",
            "postgresql",
            "SELECT p.project_name, SUM(b.total_sale_value) AS total_sales "
            "FROM booking b JOIN project p ON p.project_id = b.project_id "
            "GROUP BY p.project_name HAVING total_sales > 1000",
        ),
        (
            "window_over_aggregate_in_grouped_query",
            "mssql",
            "SELECT p.project_name, SUM(b.total_sale_value) AS total_sales, "
            "  100.0 * SUM(b.total_sale_value) / NULLIF(SUM(SUM(b.total_sale_value)) OVER (), 0) AS share_pct "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name",
        ),
        (
            "scalar_subquery_agg_in_ungrouped_outer",
            "mssql",
            "WITH pm AS (SELECT p.project_name, SUM(b.total_sale_value) AS total_sales "
            "  FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name) "
            "SELECT project_name, total_sales, 100.0 * total_sales / NULLIF((SELECT SUM(total_sales) FROM pm), 0) AS pct FROM pm",
        ),
        (
            "union_all_independent_aggregated_branches",
            "mssql",
            "SELECT p.project_name AS entity, SUM(b.total_sale_value) AS total_sales "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name "
            "UNION ALL "
            "SELECT c.city_name AS entity, SUM(b.total_sale_value) AS total_sales "
            "FROM booking b JOIN project p ON p.project_id = b.project_id JOIN city c ON c.city_id = p.city_id GROUP BY c.city_name",
        ),
    ],
)
def test_valid_sql_scopes_pass_analytical_guard(name, dialect, sql):
    res = validate_analytical_sql(sql, _SCHEMA, dialect, strict_fanout=True)
    assert res.passed, f"{name} should pass, got errors={res.errors}"
    assert res.status == "VALID"


@pytest.mark.parametrize(
    "name,dialect,sql,expected_scope,expected_col",
    [
        (
            "missing_groupby_col",
            "mssql",
            "SELECT p.project_name, COUNT(*) AS booking_count, b.total_sale_value "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name",
            "outer SELECT",
            "total_sale_value",
        ),
        (
            "nested_cte_missing_groupby_col",
            "mssql",
            "WITH bad_cte AS ("
            "  SELECT p.project_name, b.booking_status, SUM(b.total_sale_value) AS rev "
            "  FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name"
            ") SELECT project_name, booking_status, rev FROM bad_cte",
            "CTE 'bad_cte'",
            "booking_status",
        ),
        (
            "derived_table_missing_groupby_col",
            "mssql",
            "SELECT d.project_name, d.rev FROM ("
            "  SELECT p.project_name, b.booking_status, SUM(b.total_sale_value) AS rev "
            "  FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name"
            ") d",
            "derived table 'd'",
            "booking_status",
        ),
        (
            "having_ungrouped_column",
            "mssql",
            "SELECT p.project_name, SUM(b.total_sale_value) AS rev "
            "FROM booking b JOIN project p ON p.project_id = b.project_id "
            "GROUP BY p.project_name HAVING b.booking_status = 'Active'",
            "outer SELECT",
            "booking_status",
        ),
        (
            "grouped_query_window_over_ungrouped_col",
            "mssql",
            "SELECT p.project_name, SUM(b.total_sale_value) AS rev, SUM(b.total_sale_value) OVER () AS bad_win "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name",
            "outer SELECT",
            "total_sale_value",
        ),
        (
            "union_branch_missing_groupby",
            "mssql",
            "SELECT p.project_name AS entity, SUM(b.total_sale_value) AS rev "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name "
            "UNION ALL "
            "SELECT c.city_name AS entity, SUM(b.total_sale_value) AS rev "
            "FROM booking b JOIN project p ON p.project_id = b.project_id JOIN city c ON c.city_id = p.city_id",
            "UNION branch SELECT",
            "city_name",
        ),
    ],
)
def test_invalid_sql_scopes_rejected_with_structured_scope_feedback(name, dialect, sql, expected_scope, expected_col):
    res = validate_analytical_sql(sql, _SCHEMA, dialect, strict_fanout=True)
    assert not res.passed, f"{name} should fail"
    assert res.status == "INVALID"
    assert any(expected_col in e for e in res.errors), res.errors
    assert any(se["scope"] == expected_scope for se in res.structured_errors), res.structured_errors
    assert all(se.get("expected_correction") and se.get("rule") for se in res.structured_errors)


# =============================================================================
# B. EVIDENCE-FIRST DASHBOARD ROUTING & MIXED AUTHORIZATION TESTS
# =============================================================================

def _make_sqlite_fixture(tmp_path: Path) -> SQLAlchemyConnector:
    db_path = tmp_path / "dash_rel.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE sales (sale_id INTEGER PRIMARY KEY, project_name TEXT, city_name TEXT, total_sale_value REAL)")
    conn.executemany(
        "INSERT INTO sales VALUES (?, ?, ?, ?)",
        [
            (1, "Alpha", "Gurugram", 5000.0),
            (2, "Beta", "Mumbai", 3000.0),
            (3, "Alpha", "Gurugram", 2000.0),
            (4, "Gamma", "Noida", 1000.0),
        ],
    )
    conn.commit()
    conn.close()
    return SQLAlchemyConnector(
        host="", port=None, username="", password="",
        database=str(db_path), connection_id="src_auth", label="SalesDB", dialect="sqlite",
    )


def test_dashboard_ask_evidence_first_routing_and_strict_mixed_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")

    connector = _make_sqlite_fixture(tmp_path)
    user_id = 9201
    fake_user = {"id": user_id, "name": "Analyst", "email": "a@example.com", "role": "user"}

    from memory.dashboard_store import DashboardStore
    from agent.runtime.result_store import ResultStore
    dash_store = DashboardStore(tmp_path / "dash.db")
    res_store = ResultStore(tmp_path / "results")
    snap = res_store.materialize(
        [{
            "columns": ["project_name", "total_sale_value"],
            "rows": [
                {"project_name": "Alpha", "total_sale_value": 7000.0},
                {"project_name": "Beta", "total_sale_value": 3000.0},
                {"project_name": "Gamma", "total_sale_value": 1000.0},
            ],
        }],
        owner=str(user_id),
        scope="test_dash",
    )
    rec = dash_store.create_dashboard(
        owner_user_id=user_id,
        title="Real Estate Business Overview",
        description="Overview",
        definition={"title": "Real Estate Business Overview"},
        widgets=[
            {
                "id": "w_proj",
                "title": "Sales Value by Project",
                "widget_type": "chart",
                "source_id": "src_auth",
                "sql": "SELECT project_name, SUM(total_sale_value) AS total_sale_value FROM sales GROUP BY project_name",
                "status": "ready",
                "result_id": snap["result_id"],
                "columns": ["project_name", "total_sale_value"],
            }
        ],
        filters=[],
        layout=[],
    )
    monkeypatch.setattr(srv, "RESULTS", res_store)
    dash_id = rec["dashboard_id"]

    sql_calls = {"count": 0}

    class _StubSQL:
        model = "DeepSeek-V4.1-Flash"

        def generate_json(self, system, user):
            sql_calls["count"] += 1
            return {
                "database_id": "src_auth",
                "sql": "SELECT city_name, SUM(total_sale_value) AS total_sale_value FROM sales GROUP BY city_name ORDER BY total_sale_value DESC",
                "parameters": [],
                "explanation": "Sales by city",
            }

    class _StubQwen:
        model = "qwen3.5:27b"

        def generate_json(self, system, user):
            return {
                "answer": "Gurugram leads with 7,000 in total sale value, followed by Mumbai (3,000) and Noida (1,000).",
                "description": "Gurugram is the top city.",
                "visualization": {"recommended": True, "chart_type": "bar", "x_axis": "city_name", "y_axis": "total_sale_value"},
            }

    ws = srv.Workspace(authorization_context=str(user_id), sql_provider="amd", sql_model="DeepSeek-V4.1-Flash")
    ws.connectors["src_auth"] = connector
    base_agent = srv.DataAgent(
        sql_connectors=dict(ws.connectors), excel_sources={},
        llm_provider="amd", sql_model="DeepSeek-V4.1-Flash", authorization_context=str(user_id),
    )
    base_agent.pipeline.sql_provider = _StubSQL()
    base_agent.pipeline.generator.provider = base_agent.pipeline.sql_provider
    base_agent.pipeline.qwen = _StubQwen()
    base_agent.pipeline.interpreter.qwen = base_agent.pipeline.qwen
    base_agent.pipeline.schema_builder.qwen = base_agent.pipeline.qwen
    ws.agent = base_agent

    monkeypatch.setattr(srv, "DASHBOARDS", dash_store)
    monkeypatch.setattr(srv, "workspace", lambda uid: ws)
    monkeypatch.setattr(srv, "_sync_workspace_provider", lambda _ws: {"provider": "amd", "model": "DeepSeek-V4.1-Flash"})
    monkeypatch.setattr(srv.DBS, "list_connections", lambda uid: [{"id": "src_auth"}] if uid == user_id else [])
    srv.app.dependency_overrides[srv._current_user] = lambda: fake_user

    client = TestClient(srv.app)
    try:
        # 1. Existing hydrated widget answers "top contributors" WITHOUT SQL generation!
        r_ev = client.post(
            f"/api/dashboards/{dash_id}/ask",
            json={"question": "What are the top contributors in Real Estate Business Overview?"},
        )
        assert r_ev.status_code == 200, r_ev.text
        b_ev = r_ev.json()
        assert b_ev["route"] == "dashboard_evidence"
        assert b_ev["sql"] is None
        assert b_ev["performance"]["model_calls"] == 0
        assert "Alpha" in b_ev["answer"]
        assert sql_calls["count"] == 0

        # 2. Question asking for dimension NOT in hydrated widgets ("cities") triggers analytical SQL!
        r_sql = client.post(
            f"/api/dashboards/{dash_id}/ask",
            json={"question": "Which cities contribute the most revenue?"},
        )
        assert r_sql.status_code == 200, r_sql.text
        b_sql = r_sql.json()
        assert b_sql["route"] == "analytical_sql"
        assert "city_name" in (b_sql.get("sql") or "").lower()
        assert sql_calls["count"] == 1
        assert b_sql.get("correlation_id")

        # 3. Mixed authorized + unauthorized datasource dashboard MUST be rejected with HTTP 403!
        mixed_rec = dash_store.create_dashboard(
            owner_user_id=user_id,
            title="Mixed Auth Dashboard",
            description="",
            definition={"title": "Mixed Auth Dashboard"},
            widgets=[
                {"id": "w_ok", "title": "Auth Widget", "widget_type": "kpi", "source_id": "src_auth", "status": "ready", "rows": [{"v": 1}], "columns": ["v"]},
                {"id": "w_bad", "title": "Foreign Widget", "widget_type": "kpi", "source_id": "foreign_secret_db", "status": "ready", "rows": [], "columns": []},
            ],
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
                        return (1,) if params and params[0] == "foreign_secret_db" else None
                return _Cur()

        monkeypatch.setattr(srv.DBS, "_connect", lambda: _FakeConn())
        r_mixed = client.post(
            f"/api/dashboards/{mixed_rec['dashboard_id']}/ask",
            json={"question": "Summarize this dashboard"},
        )
        assert r_mixed.status_code == 403
        assert sql_calls["count"] == 1  # No SQL generated for mixed unauthorized dashboard
    finally:
        srv.app.dependency_overrides.pop(srv._current_user, None)
        connector.close()


# =============================================================================
# C. STRUCTURED PROVIDER ERROR CLASSIFICATION & INTELLIGENT RETRY TESTS
# =============================================================================

@pytest.mark.parametrize(
    "exc,expected_code,expected_max_calls",
    [
        (
            ModelGatewayError("Rust down", provider="amd", model="DeepSeek-V4.1-Flash", category="provider_unavailable", provider_code="RUST_SERVICE_UNAVAILABLE", retryable=False),
            "RUST_SERVICE_UNAVAILABLE",
            1,
        ),
        (
            ModelGatewayError("Bad key", provider="amd", model="DeepSeek-V4.1-Flash", category="authentication_failed", retryable=False),
            "PROVIDER_AUTHENTICATION_FAILED",
            1,
        ),
        (
            ModelGatewayError("Model missing", provider="amd", model="DeepSeek-V4.1-Flash", category="unavailable_model", retryable=False),
            "MODEL_UNAVAILABLE",
            1,
        ),
        (
            ModelGatewayError("Timed out", provider="amd", model="DeepSeek-V4.1-Flash", category="timeout", retryable=False),
            "PROVIDER_TIMEOUT",
            1,
        ),
    ],
)
def test_pipeline_error_classification_and_no_wasted_retries(exc, expected_code, expected_max_calls):
    calls = {"n": 0}

    class _FailProvider:
        model = "DeepSeek-V4.1-Flash"

        def generate_json(self, *args, **kwargs):
            calls["n"] += 1
            raise exc

    pipe = AtlasPipeline({}, {}, provider="amd")
    pipe.sql_provider = _FailProvider()
    pipe.generator.provider = pipe.sql_provider
    schema = {"sql": {"databases": {"db1": _SCHEMA}}, "excel": {}}
    _, result, timing = pipe.run("Top projects", schema, sql_generation_schema=schema)
    assert result["error"]["code"] == expected_code
    assert calls["n"] == expected_max_calls
    assert timing["model_calls"] == expected_max_calls
    assert timing.get("stop_reason")


def test_pipeline_sql_validation_failure_not_disguised_as_model_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
    connector = _make_sqlite_fixture(tmp_path)
    calls = {"n": 0}

    class _BadSQLProvider:
        model = "DeepSeek-V4.1-Flash"

        def generate_json(self, *args, **kwargs):
            calls["n"] += 1
            # Genuine invalid GROUP BY (city_name missing from GROUP BY)
            return {
                "database_id": "src_auth",
                "sql": "SELECT project_name, city_name, SUM(total_sale_value) AS rev FROM sales GROUP BY project_name",
                "parameters": [],
                "explanation": "Invalid grouping",
            }

    try:
        pipe = AtlasPipeline({"src_auth": connector}, {}, provider="amd")
        pipe.sql_provider = _BadSQLProvider()
        pipe.generator.provider = pipe.sql_provider
        from metadata.schema_inspector import compact_schema, inspect_sql_database
        schema = {"sql": {"databases": {"src_auth": compact_schema(inspect_sql_database(connector))}}, "excel": {}}
        _, result, timing = pipe.run("Sales by project", schema, sql_generation_schema=schema)
        assert result["error"]["code"] == "SQL_VALIDATION_FAILED"
        assert "unavailable" not in result["answer"].lower()
        assert calls["n"] == 2  # stops immediately on duplicate SQL on attempt 2
    finally:
        connector.close()
