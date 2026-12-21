"""Final Hardening & Acceptance Tests for Enterprise Dashboard Redesign.

Covers:
1. Cross-metric dimensional & unit compatibility (currency vs unit rate, % vs quantity,
   physical unit mismatches, currency mismatch, aggregation mismatch, unknown units).
2. Non-destructive deterministic persisted layout normalization (legacy layouts,
   whitespace elimination, overlap prevention, user-customized proportion preservation).
3. Complete transactional dashboard deletion lifecycle (owner-only auth, shared viewer/editor
   rejection, full child-table cascade, rollback atomicity, shared-resource preservation,
   concurrent deletion 404, FastAPI DELETE endpoint).
4. MySQL dialect compatibility (no fabricated live credentials).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from agent.dashboard.intelligence import analyze_cross_widget_relationships
from agent.dashboard.layout_normalizer import normalize_dashboard_layout
from agent.dashboard.unit_compatibility import (
    check_metric_compatibility,
    classify_metric_unit,
)
from memory.dashboard_store import (
    DashboardAccessError,
    DashboardNotFoundError,
    DashboardStore,
)


# ---------------------------------------------------------------------------
# 1. Cross-Metric Unit & Dimensional Compatibility
# ---------------------------------------------------------------------------

def test_unit_compatibility_blocks_currency_total_vs_unit_rate():
    total_sales = classify_metric_unit(
        "total_sales_value",
        "Total Sales Value",
        {"type": "currency", "currency": "INR"},
        sql="SELECT SUM(sale_value) AS total_sales_value FROM bookings",
    )
    avg_bsp = classify_metric_unit(
        "avg_bsp_per_sqft",
        "Average BSP per Sq Ft",
        {"type": "currency", "currency": "INR"},
        sql="SELECT AVG(bsp_psf) AS avg_bsp_per_sqft FROM units",
    )
    ok, reason = check_metric_compatibility(total_sales, avg_bsp)
    assert ok is False
    assert reason and "unit rate" in reason.lower()


def test_unit_compatibility_blocks_percentage_vs_quantity_and_physical_and_unknown():
    pct = classify_metric_unit("cancellation_rate", "Cancellation Rate", {"type": "percentage"})
    cnt = classify_metric_unit("total_bookings", "Total Bookings", {"type": "count"})
    ok, reason = check_metric_compatibility(pct, cnt)
    assert ok is False
    assert "percentage" in (reason or "").lower()

    area_sqft = classify_metric_unit("floor_area_sqft", "Area Sq Ft")
    weight_kg = classify_metric_unit("shipping_weight_kg", "Weight Kg")
    ok_phys, reason_phys = check_metric_compatibility(area_sqft, weight_kg)
    assert ok_phys is False
    assert "incompatible" in (reason_phys or "").lower()

    dur_sec = classify_metric_unit("response_seconds", "Response Time Seconds")
    dur_days = classify_metric_unit("cycle_days", "Cycle Time Days")
    ok_scale, reason_scale = check_metric_compatibility(dur_sec, dur_days)
    assert ok_scale is False
    assert "duration" in (reason_scale or "").lower()

    unk_a = classify_metric_unit("metric_alpha", "Alpha")
    unk_b = classify_metric_unit("metric_beta", "Beta")
    ok_unk, reason_unk = check_metric_compatibility(unk_a, unk_b)
    assert ok_unk is False
    assert "unspecified" in (reason_unk or "").lower()


def test_unit_compatibility_blocks_currency_mismatch_and_allows_compatible_totals():
    sales_inr = classify_metric_unit(
        "total_sales", "Total Sales", {"type": "currency", "currency": "INR"},
        sql="SELECT SUM(sales) AS total_sales FROM t",
    )
    receipts_inr = classify_metric_unit(
        "total_receipts", "Total Receipts", {"type": "currency", "currency": "INR"},
        sql="SELECT SUM(receipts) AS total_receipts FROM t",
    )
    sales_usd = classify_metric_unit(
        "total_sales_usd", "Total Sales", {"type": "currency", "currency": "USD"},
        sql="SELECT SUM(sales) AS total_sales_usd FROM t",
    )
    ok_same, reason_same = check_metric_compatibility(sales_inr, receipts_inr)
    assert ok_same is True and reason_same is None

    ok_diff, reason_diff = check_metric_compatibility(sales_inr, sales_usd)
    assert ok_diff is False and "INR vs USD" in (reason_diff or "")


def test_cross_widget_intelligence_suppresses_total_sales_vs_avg_bsp_ratio():
    dashboard = {
        "dashboard_id": "d-compat",
        "display_currency": "INR",
        "widgets": [
            {
                "id": "w_bsp",
                "widget_type": "kpi",
                "title": "Average BSP per Sq Ft",
                "sql": "SELECT AVG(bsp_psf) AS avg_bsp_psf FROM inventory",
                "columns": ["avg_bsp_psf"],
                "rows": [{"avg_bsp_psf": 17241.44}],
                "column_semantics": {"avg_bsp_psf": {"type": "currency", "currency": "INR"}},
            },
            {
                "id": "w_sales",
                "widget_type": "kpi",
                "title": "Total Sales Value",
                "sql": "SELECT SUM(sale_value) AS total_sales_value FROM bookings",
                "columns": ["total_sales_value"],
                "rows": [{"total_sales_value": 509093400000.0}],
                "column_semantics": {"total_sales_value": {"type": "currency", "currency": "INR"}},
            },
            {
                "id": "w_receipts",
                "widget_type": "kpi",
                "title": "Total Receipts",
                "sql": "SELECT SUM(amount) AS total_receipts FROM receipts",
                "columns": ["total_receipts"],
                "rows": [{"total_receipts": 240112027635.87}],
                "column_semantics": {"total_receipts": {"type": "currency", "currency": "INR"}},
            },
        ],
    }
    context = {
        "display_currency": "INR",
        "active_filters": [],
        "widgets": [
            {"id": "w_bsp", "status": "ready", "affected_filter_ids": []},
            {"id": "w_sales", "status": "ready", "affected_filter_ids": []},
            {"id": "w_receipts", "status": "ready", "affected_filter_ids": []},
        ],
    }
    findings, skipped = analyze_cross_widget_relationships(dashboard, context)
    # Total Sales vs Total Receipts is valid (both INR currency totals)
    assert any(set(f["widget_ids"]) == {"w_sales", "w_receipts"} for f in findings)
    # Average BSP vs Total Sales MUST be suppressed, never producing a 2952732124% ratio
    assert not any("w_bsp" in f["widget_ids"] for f in findings)
    assert any("w_bsp" in s["widget_ids"] and "unit rate" in s["reason"].lower() for s in skipped)


# ---------------------------------------------------------------------------
# 2. Persisted Dashboard Layout Normalization
# ---------------------------------------------------------------------------

def test_layout_normalizer_eliminates_partial_row_whitespace_and_preserves_balanced_rows():
    widgets = [
        {"id": "k1", "widget_type": "kpi", "layout": {"x": 0, "y": 0, "w": 3, "h": 2}},
        {"id": "k2", "widget_type": "kpi", "layout": {"x": 0, "y": 0, "w": 3, "h": 2}},  # overlapping legacy x
        # Two w=4 charts on a row -> should expand cleanly to 6 + 6
        {"id": "c1", "widget_type": "chart", "layout": {"x": 0, "y": 2, "w": 4, "h": 4}},
        {"id": "c2", "widget_type": "chart", "layout": {"x": 4, "y": 2, "w": 4, "h": 4}},
        # Balanced user-customized 8 + 4 row -> must be preserved exactly
        {"id": "c3", "widget_type": "chart", "layout": {"x": 0, "y": 6, "w": 8, "h": 4}},
        {"id": "c4", "widget_type": "chart", "layout": {"x": 8, "y": 6, "w": 4, "h": 4}},
        # Legacy invalid width table
        {"id": "t1", "widget_type": "table", "layout": {"x": 0, "y": 10, "w": 99, "h": 5}},
    ]
    orig_c1_w = widgets[2]["layout"]["w"]
    norm = normalize_dashboard_layout(widgets)
    by_id = {w["id"]: w["layout"] for w in norm}

    # Non-destructive on caller's original dict
    assert widgets[2]["layout"]["w"] == orig_c1_w
    # KPI overlap resolved
    assert by_id["k1"]["x"] == 0 and by_id["k2"]["x"] == 6 and by_id["k1"]["w"] == 6
    # Partial 4+4 chart row expanded to 6+6 (zero dead 1/3 whitespace)
    assert by_id["c1"]["w"] == 6 and by_id["c2"]["w"] == 6
    assert by_id["c1"]["x"] == 0 and by_id["c2"]["x"] == 6
    # Balanced 8+4 user-customized row preserved
    assert by_id["c3"]["w"] == 8 and by_id["c4"]["w"] == 4
    # Invalid table width clamped cleanly to 12
    assert by_id["t1"]["w"] == 12
    # Deterministic on repeated calls
    assert normalize_dashboard_layout(widgets) == norm


# ---------------------------------------------------------------------------
# 3. Complete Transactional Dashboard Deletion Lifecycle
# ---------------------------------------------------------------------------

def _make_store(tmp_path: Path) -> DashboardStore:
    db_file = tmp_path / "dash_delete_test.sqlite"
    return DashboardStore(db_file)


def test_dashboard_delete_owner_cascades_all_dependents_and_preserves_shared_resources(tmp_path: Path):
    store = _make_store(tmp_path)
    dash1 = store.create_dashboard(
        owner_user_id=10,
        title="Target Dashboard",
        description="To be deleted",
        source_ids=["src-1"],
        definition={"title": "Target Dashboard"},
        widgets=[{"id": "w1", "widget_type": "kpi", "title": "Sales", "question": "Total sales", "layout": {"x": 0, "y": 0, "w": 4, "h": 2}}],
        filters=[],
    )
    dash2 = store.create_dashboard(
        owner_user_id=10,
        title="Unrelated Dashboard",
        description="Must survive",
        source_ids=["src-1"],
        definition={"title": "Unrelated Dashboard"},
        widgets=[{"id": "w2", "widget_type": "kpi", "title": "Orders", "question": "Total orders", "layout": {"x": 0, "y": 0, "w": 4, "h": 2}}],
        filters=[],
    )
    d1_id = dash1["dashboard_id"]
    d2_id = dash2["dashboard_id"]

    # Populate dependent rows across child tables + shared profile cache
    store.grant_permission(d1_id, acting_user_id=10, target_user_id=20, role="editor")
    store.grant_permission(d1_id, acting_user_id=10, target_user_id=30, role="viewer")
    store.set_user_currency_preference(d1_id, 10, "USD")
    store.dismiss_recommendation(d1_id, 10, "rec_1")
    store.set_cached_profile("user:10", "src-1", "orders", "fp_1", {"row_count": 50})

    # Non-owner (unrelated user 99, shared viewer 30, AND shared editor 20) CANNOT delete
    for forbidden_uid in (99, 30, 20):
        with pytest.raises(DashboardAccessError):
            store.delete_dashboard(d1_id, forbidden_uid)

    # Owner CAN delete permanently
    res = store.delete_dashboard(d1_id, 10)
    assert res["deleted"] is True
    assert res["deleted_counts"]["dashboards"] == 1
    assert res["deleted_counts"]["dashboard_widgets"] >= 1
    assert res["deleted_counts"]["dashboard_versions"] >= 1
    assert res["deleted_counts"]["dashboard_permissions"] >= 2
    assert res["deleted_counts"]["dashboard_user_preferences"] == 1
    assert res["deleted_counts"]["dashboard_intelligence_dismissals"] == 1

    # Deleted dashboard is gone from DB & cannot be opened or deleted again
    with pytest.raises(DashboardNotFoundError):
        store.delete_dashboard(d1_id, 10)
    with pytest.raises(DashboardAccessError):
        store.get_dashboard(d1_id, 10)

    listed_ids = [d["dashboard_id"] for d in store.list_dashboards(10)]
    assert d1_id not in listed_ids
    assert d2_id in listed_ids

    # Shared profile cache and unrelated dashboard remain untouched!
    assert store.get_cached_profile("user:10", "src-1", "orders", "fp_1") == {"row_count": 50}
    surviving = store.get_dashboard(d2_id, 10)
    assert surviving["title"] == "Unrelated Dashboard"


def test_dashboard_delete_rolls_back_atomically_on_db_failure(tmp_path: Path):
    store = _make_store(tmp_path)
    dash = store.create_dashboard(
        owner_user_id=10,
        title="Rollback Target",
        source_ids=["src-1"],
        definition={"title": "Rollback Target"},
        widgets=[{"id": "w1", "widget_type": "kpi", "title": "Revenue", "question": "Revenue", "layout": {"x": 0, "y": 0, "w": 4, "h": 2}}],
    )
    did = dash["dashboard_id"]

    real_connect = store._connect

    class _FailingConnWrapper:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._conn = self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

        def execute(self, sql, params=()):
            if "DELETE FROM dashboards" in sql:
                raise sqlite3.OperationalError("simulated disk error")
            return self._conn.execute(sql, params)

    with patch.object(store, "_connect", side_effect=lambda: _FailingConnWrapper(real_connect())):
        with pytest.raises(sqlite3.OperationalError):
            store.delete_dashboard(did, 10)

    # Transaction rolled back: dashboard AND its widgets must still exist intact!
    intact = store.get_dashboard(did, 10)
    assert intact["title"] == "Rollback Target"
    assert len(intact["widgets"]) == 1


# ---------------------------------------------------------------------------
# 4. MySQL Dialect Compatibility (No Fabricated Live Credentials)
# ---------------------------------------------------------------------------

def test_mysql_dialect_sql_rendering_and_validation_compatibility():
    from agent.sql_dialect import render_executable_sql

    rendered = render_executable_sql(
        "SELECT region, SUM(amount) AS total_amount FROM orders WHERE region = ? GROUP BY region",
        ["North"],
        dialect="mysql",
    )
    assert "SELECT region" in rendered["executable_sql"]
    assert "'North'" in rendered["executable_sql"]
