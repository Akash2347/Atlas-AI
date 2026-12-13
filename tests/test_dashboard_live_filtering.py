"""Tests for instant live dashboard filtering: dependency scoping, CTE/FK injection, caching, cancellation, isolation, and zero LLM calls."""
from __future__ import annotations

import logging
from pathlib import Path
import sqlite3
import threading
import time

import pytest

from agent.dashboard.orchestrator import (
    DashboardOrchestrator,
    _inject_filters_into_sql,
    resolve_widget_filter_dependencies,
)
from agent.gemini_qwen_pipeline import AtlasPipeline
from agent.runtime.result_store import ResultStore
from memory.dashboard_store import DashboardStore


class _TrackedSQLiteConnector:
    def __init__(self, db_path: Path, connection_id: str, schema_meta: dict, *, query_delay_s: float = 0.0, schema_delay_s: float = 0.0):
        self.connection_id = connection_id
        self.database_name = db_path.name
        self.label = connection_id
        self.dialect = "sqlite"
        self.parameter_style = "named"
        self.host = ""
        self.port = 0
        self._db_path = db_path
        self._schema_meta = schema_meta
        self.query_delay_s = query_delay_s
        self.schema_delay_s = schema_delay_s
        self.query_count = 0
        self.schema_inspections = 0
        self._lock = threading.Lock()

    def get_schema_metadata(self):
        if self.schema_delay_s:
            time.sleep(self.schema_delay_s)
        with self._lock:
            self.schema_inspections += 1
        return self._schema_meta

    def execute_select(self, sql: str, params=None, max_rows=500):
        if self.query_delay_s:
            time.sleep(self.query_delay_s)
        with self._lock:
            self.query_count += 1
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


class _ForbidLLMProvider:
    model = "forbidden-during-filter"

    def generate_json(self, *args, **kwargs):
        raise AssertionError("Filter refresh must NOT invoke external AI SQL generation when parameterized injection applies!")


def _multi_table_fixture(tmp_path: Path, *, query_delay_s: float = 0.0, schema_delay_s: float = 0.0):
    db_path = tmp_path / "portfolio.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE projects (
            project_id INTEGER PRIMARY KEY,
            project_name TEXT NOT NULL
        );
        CREATE TABLE bookings (
            booking_id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            product_type TEXT NOT NULL,
            inventory_status TEXT NOT NULL,
            booking_date TEXT NOT NULL,
            sale_value REAL NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(project_id)
        );
        CREATE TABLE support_tickets (
            ticket_id INTEGER PRIMARY KEY,
            priority TEXT NOT NULL,
            resolution_hours REAL NOT NULL
        );
        INSERT INTO projects VALUES (1, 'Project A'), (2, 'Project B');
        INSERT INTO bookings VALUES (1, 1, 'Villas', 'Booked', '2026-01-15', 500000);
        INSERT INTO bookings VALUES (2, 1, 'Apartments', 'Available', '2026-02-10', 300000);
        INSERT INTO bookings VALUES (3, 2, 'Villas', 'Booked', '2026-03-05', 700000);
        INSERT INTO bookings VALUES (4, 2, 'Plots', 'Sold', '2026-04-20', 250000);
        INSERT INTO support_tickets VALUES (1, 'High', 4.0), (2, 'Low', 12.0);
        """
    )
    conn.commit()
    conn.close()

    schema_meta = {
        "database_id": "port_db",
        "database_name": "portfolio.sqlite3",
        "label": "Portfolio",
        "dialect": "sqlite",
        "parameter_style": "named",
        "tables": {
            "projects": {
                "columns": {
                    "project_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "project_name": {"type": "TEXT", "pk": False, "nullable": False},
                }
            },
            "bookings": {
                "columns": {
                    "booking_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "project_id": {"type": "INTEGER", "pk": False, "nullable": False},
                    "product_type": {"type": "TEXT", "pk": False, "nullable": False},
                    "inventory_status": {"type": "TEXT", "pk": False, "nullable": False},
                    "booking_date": {"type": "DATE", "pk": False, "nullable": False},
                    "sale_value": {"type": "REAL", "pk": False, "nullable": False},
                }
            },
            "support_tickets": {
                "columns": {
                    "ticket_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "priority": {"type": "TEXT", "pk": False, "nullable": False},
                    "resolution_hours": {"type": "REAL", "pk": False, "nullable": False},
                }
            },
        },
        "relationships": [
            {
                "from_table": "bookings",
                "from_columns": ["project_id"],
                "to_table": "projects",
                "to_columns": ["project_id"],
                "verified": True,
            }
        ],
    }
    connector = _TrackedSQLiteConnector(
        db_path, "port_db", schema_meta, query_delay_s=query_delay_s, schema_delay_s=schema_delay_s
    )
    return connector, {"sql": {"databases": {"port_db": schema_meta}}, "excel": {}}


def test_cte_and_verified_fk_exists_parameterized_filter_injection(tmp_path):
    _, full_schema = _multi_table_fixture(tmp_path)
    src_schema = full_schema["sql"]["databases"]["port_db"]

    # 1. CTE query with parent-table FK filter (projects.project_name) + multi-select + date range
    cte_sql = (
        "WITH monthly AS ("
        "SELECT strftime('%Y-%m', booking_date) AS month, SUM(sale_value) AS total_sales "
        "FROM bookings GROUP BY strftime('%Y-%m', booking_date)"
        ") SELECT month, total_sales FROM monthly ORDER BY month"
    )
    filters = [
        {"id": "f_proj", "table": "projects", "column": "project_name", "filter_type": "category", "value": "Project A"},
        {"id": "f_type", "table": "bookings", "column": "product_type", "filter_type": "category", "value": ["Villas", "Apartments"]},
        {"id": "f_date", "table": "bookings", "column": "booking_date", "filter_type": "date_range", "value": {"from": "2026-01-01", "to": "2026-03-31"}},
        # Unrelated table filter must be cleanly ignored rather than failing!
        {"id": "f_prio", "table": "support_tickets", "column": "priority", "filter_type": "category", "value": "High"},
    ]
    injected = _inject_filters_into_sql(cte_sql, [], filters, src_schema, "sqlite")
    assert injected is not None
    new_sql, params = injected
    assert "EXISTS (SELECT 1 FROM \"projects\"" in new_sql
    assert "IN (:p1, :p2)" in new_sql
    assert ":p3" in new_sql and ":p4" in new_sql
    assert params == ["Project A", "Apartments", "Villas", "2026-01-01", "2026-03-31"]
    assert "support_tickets" not in new_sql


def test_dependency_scoping_zero_llm_cache_hits_reset_and_stale_cancellation(tmp_path, caplog):
    connector, full_schema = _multi_table_fixture(tmp_path)
    store = DashboardStore(tmp_path / "live_dash.db")
    rstore = ResultStore(tmp_path / "live_results")
    pipeline = AtlasPipeline({"port_db": connector}, {}, gemini=_ForbidLLMProvider(), qwen=object())
    orch = DashboardOrchestrator(pipeline, store=store, result_store=rstore)

    filters = [
        {"id": "f_proj", "label": "Project", "table": "projects", "column": "project_name", "filter_type": "category", "options": ["Project A", "Project B"], "value": None},
        {"id": "f_type", "label": "Product Type", "table": "bookings", "column": "product_type", "filter_type": "category", "options": ["Villas", "Apartments", "Plots"], "value": None},
        {"id": "f_status", "label": "Inventory Status", "table": "bookings", "column": "inventory_status", "filter_type": "category", "options": ["Booked", "Available", "Sold"], "value": None},
        {"id": "f_date", "label": "Booking Date", "table": "bookings", "column": "booking_date", "filter_type": "date_range", "value": None},
        {"id": "f_prio", "label": "Ticket Priority", "table": "support_tickets", "column": "priority", "filter_type": "category", "options": ["High", "Low"], "value": None},
    ]
    widgets = [
        {
            "id": "w_sales_kpi",
            "widget_type": "kpi",
            "title": "Total Sales Value",
            "question": "Total sales",
            "source_id": "port_db",
            "sql": "SELECT SUM(sale_value) AS total_sales_value FROM bookings",
            "dialect": "sqlite",
            "status": "ready",
        },
        {
            "id": "w_monthly_cte",
            "widget_type": "chart",
            "title": "Monthly Sales",
            "question": "Monthly sales",
            "source_id": "port_db",
            "sql": "WITH m AS (SELECT strftime('%Y-%m', booking_date) AS month, SUM(sale_value) AS total_sales FROM bookings GROUP BY strftime('%Y-%m', booking_date)) SELECT month, total_sales FROM m ORDER BY month",
            "dialect": "sqlite",
            "status": "ready",
        },
        {
            "id": "w_tickets_kpi",
            "widget_type": "kpi",
            "title": "Average Resolution Hours",
            "question": "Average ticket resolution hours",
            "source_id": "port_db",
            "sql": "SELECT AVG(resolution_hours) AS avg_hours FROM support_tickets",
            "dialect": "sqlite",
            "status": "ready",
        },
    ]

    dash = store.create_dashboard(
        owner_user_id=10,
        title="Portfolio Live Board",
        source_ids=["port_db"],
        definition={"source_id": "port_db"},
        widgets=widgets,
        filters=filters,
    )
    dash_id = dash["dashboard_id"]

    # Check dynamic dependency graph: bookings widgets depend on f_proj (via FK!), f_type, f_status, f_date; NOT f_prio!
    deps = resolve_widget_filter_dependencies(widgets, filters, full_schema["sql"]["databases"]["port_db"], "sqlite")
    assert set(deps["w_sales_kpi"]) == {"f_proj", "f_type", "f_status", "f_date"}
    assert set(deps["w_monthly_cte"]) == {"f_proj", "f_type", "f_status", "f_date"}
    assert deps["w_tickets_kpi"] == ["f_prio"]

    # 1. Select Project A -> ONLY bookings widgets refresh; w_tickets_kpi is UNTOUCHED! ZERO LLM calls!
    with caplog.at_level(logging.INFO, logger="atlas.performance"):
        f1 = [{**f, "value": "Project A" if f["id"] == "f_proj" else None} for f in filters]
        res1 = orch.refresh_dashboard(dash_id, 10, full_schema, filters=f1, changed_filter_ids=["f_proj"], request_id="r1", request_version=1)
    assert set(res1["refresh_meta"]["refreshed_widget_ids"]) == {"w_sales_kpi", "w_monthly_cte"}
    assert res1["refresh_meta"]["unchanged_widget_ids"] == ["w_tickets_kpi"]
    by_id = {w["id"]: w for w in res1["widgets"]}
    assert by_id["w_sales_kpi"]["rows"][0]["total_sales_value"] == pytest.approx(800000.0)
    assert len(by_id["w_monthly_cte"]["rows"]) == 2
    assert connector.schema_inspections == 1  # Batch inspected ONCE, not per widget!
    # Version did NOT churn on transient filter change
    assert store.get_dashboard(dash_id, 10)["active_version"] == 1

    # Verify required performance log events emitted without leaking sensitive filter values
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    for event in ("FILTER_STATE_UPDATED", "FILTER_DEPENDENCY_RESOLVED", "WIDGET_REFRESH_REQUESTED", "CACHE_MISS", "WIDGET_QUERY_STARTED", "WIDGET_QUERY_COMPLETED", "FILTER_REFRESH_COMPLETED"):
        assert event in log_text
    assert "Project A" not in log_text  # Filter values must not leak into logs

    # 2. Multi-filter combination: Project A + Villas + Booked
    f2 = [
        {**f, "value": "Project A" if f["id"] == "f_proj" else ("Villas" if f["id"] == "f_type" else ("Booked" if f["id"] == "f_status" else None))}
        for f in filters
    ]
    res2 = orch.refresh_dashboard(dash_id, 10, full_schema, filters=f2, changed_filter_ids=["f_type", "f_status"], request_id="r2", request_version=2)
    by_id2 = {w["id"]: w for w in res2["widgets"]}
    assert by_id2["w_sales_kpi"]["rows"][0]["total_sales_value"] == pytest.approx(500000.0)

    # 3. Switching back to Project A hits the FILTER CACHE (0 DB queries!)
    queries_before_cache = connector.query_count
    res3 = orch.refresh_dashboard(dash_id, 10, full_schema, filters=f1, changed_filter_ids=["f_type", "f_status"], request_id="r3", request_version=3)
    assert connector.query_count == queries_before_cache
    assert res3["refresh_meta"]["cache_hits"] == 2
    assert res3["refresh_meta"]["cache_misses"] == 0

    # 4. Separate filter (f_prio = High) refreshes ONLY w_tickets_kpi (bookings widgets untouched!)
    f_prio = [{**f, "value": "High" if f["id"] == "f_prio" else f1[i]["value"]} for i, f in enumerate(filters)]
    res4 = orch.refresh_dashboard(dash_id, 10, full_schema, filters=f_prio, changed_filter_ids=["f_prio"], request_id="r4", request_version=4)
    assert res4["refresh_meta"]["refreshed_widget_ids"] == ["w_tickets_kpi"]
    assert set(res4["refresh_meta"]["unchanged_widget_ids"]) == {"w_sales_kpi", "w_monthly_cte"}
    assert next(w for w in res4["widgets"] if w["id"] == "w_tickets_kpi")["rows"][0]["avg_hours"] == pytest.approx(4.0)

    # 5. Reset all filters restores full unfiltered totals (1,750,000) in ONE batched operation
    f_reset = [{**f, "value": None} for f in filters]
    res_reset = orch.refresh_dashboard(dash_id, 10, full_schema, filters=f_reset, changed_filter_ids=["f_proj", "f_prio"], request_id="r5", request_version=5)
    assert next(w for w in res_reset["widgets"] if w["id"] == "w_sales_kpi")["rows"][0]["total_sales_value"] == pytest.approx(1750000.0)

    # 6. Pre-cancelled stale request is ignored cleanly without running queries or overwriting state
    stale_ev = threading.Event()
    stale_ev.set()
    q_before_stale = connector.query_count
    res_stale = orch.refresh_dashboard(dash_id, 10, full_schema, filters=f2, changed_filter_ids=["f_proj"], request_id="r_stale", request_version=1, cancel_event=stale_ev)
    assert res_stale.get("stale") is True
    assert connector.query_count == q_before_stale

    # 7. Multi-user/tenant cache isolation: user 20 MUST NOT read user 10's cached entry
    store.grant_permission(dash_id, 10, 20, "viewer")
    q_before_u20 = connector.query_count
    res_u20 = orch.refresh_dashboard(dash_id, 20, full_schema, filters=f1, changed_filter_ids=["f_proj"], request_id="r_u20", request_version=1)
    assert res_u20["refresh_meta"]["cache_hits"] == 0
    assert connector.query_count > q_before_u20


def test_benchmark_concurrent_dependency_and_cached_refresh_faster_than_sequential(tmp_path):
    """Benchmark: measure real wall-clock speedup of concurrent + dependency-scoped + cached refresh vs sequential full refresh."""
    # Simulate realistic remote DB latency: 50ms query + 30ms live schema inspection per call.
    connector, full_schema = _multi_table_fixture(tmp_path, query_delay_s=0.05, schema_delay_s=0.03)
    store = DashboardStore(tmp_path / "bench.db")
    rstore = ResultStore(tmp_path / "bench_results")
    pipeline = AtlasPipeline({"port_db": connector}, {}, gemini=_ForbidLLMProvider(), qwen=object())
    orch = DashboardOrchestrator(pipeline, store=store, result_store=rstore)

    filters = [
        {"id": "f_proj", "label": "Project", "table": "projects", "column": "project_name", "filter_type": "category", "options": ["Project A", "Project B"], "value": None},
        {"id": "f_prio", "label": "Priority", "table": "support_tickets", "column": "priority", "filter_type": "category", "options": ["High", "Low"], "value": None},
    ]
    widgets = [
        {"id": "w1", "widget_type": "kpi", "title": "Total Sales", "question": "Total sales", "source_id": "port_db", "sql": "SELECT SUM(sale_value) AS v FROM bookings", "dialect": "sqlite", "status": "ready"},
        {"id": "w2", "widget_type": "chart", "title": "By Product", "question": "By product", "source_id": "port_db", "sql": "SELECT product_type, SUM(sale_value) AS v FROM bookings GROUP BY product_type", "dialect": "sqlite", "status": "ready"},
        {"id": "w3", "widget_type": "chart", "title": "By Status", "question": "By status", "source_id": "port_db", "sql": "SELECT inventory_status, COUNT(*) AS c FROM bookings GROUP BY inventory_status", "dialect": "sqlite", "status": "ready"},
        {"id": "w4", "widget_type": "kpi", "title": "Tickets", "question": "Tickets", "source_id": "port_db", "sql": "SELECT COUNT(*) AS c FROM support_tickets", "dialect": "sqlite", "status": "ready"},
        {"id": "w5", "widget_type": "kpi", "title": "Avg Hours", "question": "Avg hours", "source_id": "port_db", "sql": "SELECT AVG(resolution_hours) AS h FROM support_tickets", "dialect": "sqlite", "status": "ready"},
    ]
    dash = store.create_dashboard(
        owner_user_id=1, title="Bench Board", source_ids=["port_db"], definition={"source_id": "port_db"}, widgets=widgets, filters=filters
    )
    dash_id = dash["dashboard_id"]
    f_proj_a = [{**f, "value": "Project A" if f["id"] == "f_proj" else None} for f in filters]

    # Simulate OLD sequential uncached full refresh (5 widgets * (50ms query + 30ms schema) ~= 400ms)
    t0 = time.perf_counter()
    for w in widgets:
        pipeline.rerun_verified_sql("port_db", w["sql"], [], full_schema, owner="1", scope="bench", result_store=rstore)
    baseline_ms = (time.perf_counter() - t0) * 1000

    # NEW cold filter refresh: 1 batch schema check (30ms) + 3 affected widgets in parallel (50ms) ~= 80-110ms (2 unaffected skipped!)
    t1 = time.perf_counter()
    r_cold = orch.refresh_dashboard(dash_id, 1, full_schema, filters=f_proj_a, changed_filter_ids=["f_proj"], request_id="bench_cold")
    cold_ms = (time.perf_counter() - t1) * 1000

    # Reset and switch back to Project A -> WARM filter cache hit (< 15ms!)
    orch.refresh_dashboard(dash_id, 1, full_schema, filters=filters, changed_filter_ids=["f_proj"], request_id="bench_reset")
    t2 = time.perf_counter()
    r_warm = orch.refresh_dashboard(dash_id, 1, full_schema, filters=f_proj_a, changed_filter_ids=["f_proj"], request_id="bench_warm")
    warm_ms = (time.perf_counter() - t2) * 1000

    assert len(r_cold["refresh_meta"]["refreshed_widget_ids"]) == 3
    assert len(r_cold["refresh_meta"]["unchanged_widget_ids"]) == 2
    assert r_warm["refresh_meta"]["cache_hits"] == 3
    assert cold_ms < baseline_ms * 0.65, f"Expected cold concurrent+scoped ({cold_ms:.1f}ms) to beat sequential ({baseline_ms:.1f}ms)"
    assert warm_ms < cold_ms * 0.5, f"Expected warm cache hit ({warm_ms:.1f}ms) to beat cold ({cold_ms:.1f}ms)"
    print(f"\nBENCHMARK_RESULT baseline_sequential_ms={baseline_ms:.1f} new_cold_concurrent_scoped_ms={cold_ms:.1f} new_warm_cache_ms={warm_ms:.1f}")
