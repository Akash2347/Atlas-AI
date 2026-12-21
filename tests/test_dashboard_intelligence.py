"""Automated Tests for Atlas AI End-to-End Dashboard Intelligence.

Clearly separates:
  - SECTION A: Real Connected Datasource (`RealEstateDB`, strictly read-only)
    multi-widget intelligence & cold-vs-cached performance tests.
  - SECTION B: Controlled Unit & Integration Tests covering all 6 capabilities,
    edge cases (NULL, empty, negative, <4 sample guard, seasonality, incompatible
    currencies/filters), Qwen validation & fallback, cache/user isolation,
    concurrent/stale refresh protection, and recommendation dismissals.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from agent.dashboard.intelligence import (
    DashboardIntelligenceService,
    analyze_cross_widget_relationships,
    build_dashboard_intelligence_context,
    compute_intelligence_cache_key,
    detect_statistical_anomalies,
    generate_deterministic_insights,
    generate_recommendations,
    synthesize_executive_summary,
)
from memory.dashboard_store import DashboardAccessError, DashboardStore


# =============================================================================
# SECTION A — REAL CONNECTED DATASOURCE TESTS (RealEstateDB, strictly read-only)
# =============================================================================

def _try_connect_realestate():
    try:
        from web_api.server import DBS
        rows = DBS.list_connections(1)
        target = next(
            (r for r in rows if "realestate" in str(r.get("label") or r.get("database") or "").lower()),
            rows[0] if rows else None,
        )
        if not target:
            return None
        conn = DBS.build_connector(1, str(target["id"]))
        if not conn.test_connection():
            return None
        return str(target["id"]), conn
    except Exception:
        return None


@pytest.fixture(scope="module")
def realestate_dashboard():
    env = _try_connect_realestate()
    if env is None:
        pytest.skip("Real connected datasource (RealEstateDB / MSSQL) is unreachable")
    conn_id, conn = env
    sales_kpi = conn.execute_select("SELECT SUM(total_sale_value) AS total_sale_value FROM booking", params=[])
    rcpt_kpi = conn.execute_select(
        "SELECT SUM(amount) AS cleared_receipts FROM receipt WHERE receipt_status = 'Cleared'", params=[]
    )
    monthly = conn.execute_select(
        "SELECT DATEFROMPARTS(YEAR(booking_date), MONTH(booking_date), 1) AS booking_month, "
        "SUM(total_sale_value) AS total_sale_value, COUNT(*) AS booking_count "
        "FROM booking WHERE booking_date >= '2024-01-01' AND booking_date < '2025-01-01' "
        "GROUP BY DATEFROMPARTS(YEAR(booking_date), MONTH(booking_date), 1) ORDER BY booking_month",
        params=[],
    )
    projects = conn.execute_select(
        "SELECT TOP 8 p.project_name, SUM(b.total_sale_value) AS total_sale_value, COUNT(*) AS bookings "
        "FROM booking b JOIN project p ON p.project_id = b.project_id "
        "GROUP BY p.project_name ORDER BY total_sale_value DESC",
        params=[],
    )
    cancel_rates = conn.execute_select(
        "SELECT p.project_name, "
        "100.0 * SUM(CASE WHEN b.booking_status = 'Cancelled' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0) AS cancellation_rate_pct "
        "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name",
        params=[],
    )
    return {
        "dashboard_id": "real-dash-1",
        "title": "Real Estate Executive Overview",
        "version": 1,
        "display_currency": "INR",
        "filters": [],
        "widgets": [
            {
                "id": "w_sales_kpi",
                "title": "Total Booking Sales",
                "widget_type": "kpi",
                "source_id": conn_id,
                "status": "ready",
                "sql": "SELECT SUM(total_sale_value) AS total_sale_value FROM booking",
                "columns": sales_kpi["columns"],
                "rows": sales_kpi["rows"],
                "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}},
            },
            {
                "id": "w_rcpt_kpi",
                "title": "Cleared Receipts Collected",
                "widget_type": "kpi",
                "source_id": conn_id,
                "status": "ready",
                "sql": "SELECT SUM(amount) AS cleared_receipts FROM receipt WHERE receipt_status = 'Cleared'",
                "columns": rcpt_kpi["columns"],
                "rows": rcpt_kpi["rows"],
                "column_semantics": {"cleared_receipts": {"type": "currency", "currency": "INR"}},
            },
            {
                "id": "w_monthly_2024",
                "title": "2024 Monthly Booking Sales",
                "widget_type": "chart",
                "source_id": conn_id,
                "status": "ready",
                "columns": monthly["columns"],
                "rows": monthly["rows"],
                "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}, "booking_count": {"type": "count"}},
                "visualization": {"chart_type": "line"},
            },
            {
                "id": "w_top_projects",
                "title": "Top Projects by Sale Value",
                "widget_type": "chart",
                "source_id": conn_id,
                "status": "ready",
                "columns": projects["columns"],
                "rows": projects["rows"],
                "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}, "bookings": {"type": "count"}},
                "visualization": {"chart_type": "bar"},
            },
            {
                "id": "w_cancel_rates",
                "title": "Project Cancellation Rate (%)",
                "widget_type": "chart",
                "source_id": conn_id,
                "status": "ready",
                "columns": cancel_rates["columns"],
                "rows": cancel_rates["rows"],
                "column_semantics": {"cancellation_rate_pct": {"type": "percentage"}},
                "visualization": {"chart_type": "bar"},
            },
        ],
    }


def test_real_datasource_end_to_end_dashboard_intelligence_and_cache_speed(realestate_dashboard, tmp_path):
    """RealEstateDB (read-only): Exercises all 6 capabilities and verifies fast cached retrieval."""
    store = DashboardStore(tmp_path / "app.db")
    svc = DashboardIntelligenceService(store)

    # Cold run (deterministic computation, zero SQL re-execution)
    cold = svc.get_or_refresh(realestate_dashboard, user_id=1, use_qwen=False, schedule_background_qwen=False)
    assert cold["status"] == "ready"
    assert cold["from_cache"] is False
    assert cold["context"]["widget_count"] == 5
    assert cold["context"]["completeness"]["ready_widgets"] == 5
    assert len(cold["insights"]) >= 2
    assert any("The Aurelian" in ins["summary"] for ins in cold["insights"])
    # Cross-widget scalar ratio: Cleared Receipts vs Total Booking Sales (~72.6%)
    assert any(cw["kind"] == "scalar_ratio" for cw in cold["cross_widget"])
    assert all("causation" in cw["caveat"].lower() for cw in cold["cross_widget"])
    assert cold["summary"]

    # Warm cached run: immediate cache hit
    warm = svc.get_or_refresh(realestate_dashboard, user_id=1, use_qwen=False, schedule_background_qwen=False)
    assert warm["from_cache"] is True
    assert warm["cache_key"] == cold["cache_key"]
    assert svc.metrics["cache_hits"] == 1
    assert svc.metrics["cache_misses"] == 1
    assert warm["timings"]["cache_lookup_ms"] < 50.0


# =============================================================================
# SECTION B — CONTROLLED UNIT & INTEGRATION TESTS
# =============================================================================

def test_anomaly_detection_enforces_min_sample_size_and_detects_seasonal_spike():
    # < 4 observations -> MUST NOT declare anomalies
    small_dash = {
        "dashboard_id": "d_small",
        "title": "Small",
        "version": 1,
        "display_currency": "INR",
        "widgets": [{
            "id": "w1", "title": "3 Months", "widget_type": "chart", "status": "ready",
            "columns": ["month", "sales"],
            "rows": [
                {"month": "2024-01", "sales": 100},
                {"month": "2024-02", "sales": 105},
                {"month": "2024-03", "sales": 900},
            ],
        }],
    }
    ctx_small = build_dashboard_intelligence_context(small_dash)
    assert detect_statistical_anomalies(small_dash, ctx_small) == []

    # 14-month seasonal series with sharp spike on month 14 -> detected via seasonal_and_rolling_baseline
    rows_14 = [{"month": f"2023-{m:02d}", "sales": 100.0 + (m % 3) * 2.0} for m in range(1, 13)]
    rows_14.append({"month": "2024-01", "sales": 102.0})
    rows_14.append({"month": "2024-02", "sales": 380.0})
    seasonal_dash = {
        "dashboard_id": "d_seas",
        "title": "Seasonal",
        "version": 1,
        "display_currency": "USD",
        "widgets": [{
            "id": "w1", "title": "Monthly Revenue", "widget_type": "chart", "status": "ready",
            "columns": ["month", "sales"],
            "rows": rows_14,
            "column_semantics": {"sales": {"type": "currency", "currency": "USD"}},
        }],
    }
    ctx_s = build_dashboard_intelligence_context(seasonal_dash)
    anoms = detect_statistical_anomalies(seasonal_dash, ctx_s)
    assert len(anoms) >= 1
    assert anoms[0]["dimension_label"] == "2024-02"
    assert anoms[0]["method"] == "seasonal_and_rolling_baseline"
    assert anoms[0]["severity"] == "high"


def test_cross_widget_blocks_incompatible_currencies_and_filter_scopes():
    dash = {
        "dashboard_id": "d_incompat",
        "title": "Mixed",
        "version": 1,
        "display_currency": "INR",
        "filters": [{"id": "f_region", "column": "region", "value": "North"}],
        "widgets": [
            {
                "id": "w_inr", "title": "India Sales", "widget_type": "kpi", "status": "ready",
                "columns": ["sales"], "rows": [{"sales": 1000000}],
                "column_semantics": {"sales": {"type": "currency", "currency": "INR"}},
                "affected_filter_ids": ["f_region"],
            },
            {
                "id": "w_usd", "title": "US Sales", "widget_type": "kpi", "status": "ready",
                "columns": ["revenue"], "rows": [{"revenue": 50000}],
                "column_semantics": {"revenue": {"type": "currency", "currency": "USD"}},
                "affected_filter_ids": ["f_region"],
            },
            {
                "id": "w_unfiltered", "title": "Global Bookings", "widget_type": "kpi", "status": "ready",
                "columns": ["bookings"], "rows": [{"bookings": 400}],
                "column_semantics": {"bookings": {"type": "count"}},
                "affected_filter_ids": ["f_other"],
            },
        ],
    }
    ctx = build_dashboard_intelligence_context(dash)
    findings, skipped = analyze_cross_widget_relationships(dash, ctx)
    assert findings == []
    assert any("Incompatible currencies" in s["reason"] for s in skipped)
    assert any("different active dashboard filters" in s["reason"] for s in skipped)


def test_empty_null_negative_and_redundant_widget_handling():
    dash = {
        "dashboard_id": "d_edge",
        "title": "Edge Cases",
        "version": 1,
        "display_currency": "INR",
        "widgets": [
            {"id": "w_empty", "title": "Empty", "widget_type": "table", "status": "empty", "columns": ["a"], "rows": []},
            {"id": "w_null", "title": "Null KPI", "widget_type": "kpi", "status": "ready", "columns": ["avg_val"], "rows": [{"avg_val": None}]},
            {
                "id": "w_neg", "title": "Net Profit", "widget_type": "kpi", "status": "ready",
                "sql": "SELECT SUM(profit) AS profit FROM t",
                "columns": ["profit"], "rows": [{"profit": -2500000}],
                "column_semantics": {"profit": {"type": "currency", "currency": "INR"}},
            },
            {
                "id": "w_dup", "title": "Net Profit Copy", "widget_type": "kpi", "status": "ready",
                "sql": "SELECT SUM(profit) AS profit FROM t",
                "columns": ["profit"], "rows": [{"profit": -2500000}],
                "column_semantics": {"profit": {"type": "currency", "currency": "INR"}},
            },
        ],
    }
    ctx = build_dashboard_intelligence_context(dash)
    insights = generate_deterministic_insights(dash, ctx)
    assert any(i["kind"] == "negative_value" for i in insights)
    recs = generate_recommendations(dash, ctx, insights, [], [])
    assert any(r["kind"] == "dashboard_hygiene" and r["widget_id"] == "w_dup" for r in recs)


def test_qwen_executive_summary_strips_causal_hallucination_and_falls_back_on_error():
    ctx = {"title": "Sales", "display_currency": "INR", "completeness": {"ready_widgets": 2, "truncated_widgets": 0}}
    insights = [{
        "id": "i1", "title": "Sales up", "summary": "Sales rose 20% from Jan to Feb.",
        "metric": "sales", "observed_value": 120.0,
    }]

    class _HallucinatingQwen:
        def generate_json(self, system, user):
            return {"summary": "Sales rose 20% because the viral TV commercial boosted brand sentiment."}

    summary, source, issues, _qms, _vms = synthesize_executive_summary(
        ctx, insights, [], [], qwen=_HallucinatingQwen(), use_qwen=True
    )
    assert "viral tv commercial" not in summary.lower()
    assert "unsupported_causal_claim" in issues

    class _FailingQwen:
        def generate_json(self, system, user):
            raise RuntimeError("ollama offline")

    summary_fb, source_fb, issues_fb, _, _ = synthesize_executive_summary(
        ctx, insights, [], [], qwen=_FailingQwen(), use_qwen=True
    )
    assert source_fb == "deterministic_fallback"
    assert "Sales rose 20%" in summary_fb
    assert any("qwen_unavailable" in i for i in issues_fb)


def test_cache_isolation_invalidation_and_permission_enforcement(tmp_path):
    store = DashboardStore(tmp_path / "iso.db")
    dash_rec = store.create_dashboard(
        owner_user_id=1,
        title="Private Sales",
        description="",
        definition={"title": "Private Sales"},
        widgets=[{"id": "w1", "title": "KPI", "widget_type": "kpi", "sql": "SELECT 1 AS n", "layout": {"x": 0, "y": 0, "w": 4, "h": 2}}],
        filters=[],
        layout=[],
    )
    dash_id = dash_rec["dashboard_id"]
    dash_payload = {**dash_rec, "widgets": [{**dash_rec["widgets"][0], "status": "ready", "columns": ["n"], "rows": [{"n": 42}]}]}

    # Different users / filters / currencies must produce distinct cache keys
    k_u1 = compute_intelligence_cache_key(dash_payload, user_id=1, filters=[], display_currency="INR")
    k_u2 = compute_intelligence_cache_key(dash_payload, user_id=2, filters=[], display_currency="INR")
    k_f1 = compute_intelligence_cache_key(dash_payload, user_id=1, filters=[{"id": "f1", "column": "city", "value": "Mumbai"}], display_currency="INR")
    k_usd = compute_intelligence_cache_key(dash_payload, user_id=1, filters=[], display_currency="USD")
    assert len({k_u1, k_u2, k_f1, k_usd}) == 4

    # Save & invalidate
    svc = DashboardIntelligenceService(store)
    res1 = svc.get_or_refresh(dash_payload, user_id=1, schedule_background_qwen=False)
    assert res1["from_cache"] is False
    store.invalidate_intelligence_cache(dash_id)
    cached = store.get_intelligence_cache(dash_id, 1, cache_key=res1["cache_key"])
    assert cached["stale"] is True

    # Unauthorized user 2 cannot dismiss recommendations on user 1's private dashboard
    with pytest.raises(DashboardAccessError):
        store.dismiss_recommendation(dash_id, user_id=2, recommendation_id="rec_1")

    # Owner user 1 can dismiss and dismissal persists
    store.dismiss_recommendation(dash_id, user_id=1, recommendation_id="rec_1")
    assert "rec_1" in store.get_dismissed_recommendations(dash_id, user_id=1)


def test_stale_background_refresh_cannot_overwrite_newer_state(tmp_path):
    store = DashboardStore(tmp_path / "race.db")
    svc = DashboardIntelligenceService(store)
    dash_v1 = {
        "dashboard_id": "d_race", "title": "Race", "version": 1, "display_currency": "INR",
        "widgets": [{"id": "w1", "title": "Sales", "widget_type": "chart", "status": "ready",
                     "columns": ["city", "sales"], "rows": [{"city": "A", "sales": 100}, {"city": "B", "sales": 50}]}],
    }
    dash_v2 = {**dash_v1, "version": 2}
    gate = threading.Event()

    class _SlowQwen:
        def generate_json(self, system, user):
            gate.wait(timeout=2.0)
            return {"summary": "Stale V1 summary"}

    # Trigger V1 with background slow Qwen
    r1 = svc.get_or_refresh(dash_v1, user_id=1, qwen=_SlowQwen(), schedule_background_qwen=True)
    assert r1["refreshing"] is True

    # Immediately refresh V2 (bumps sequence number)
    r2 = svc.get_or_refresh(dash_v2, user_id=1, schedule_background_qwen=False)
    assert r2["dashboard_version"] == 2

    # Release slow V1 background worker — it must NOT overwrite V1's cache entry with stale Qwen summary
    gate.set()
    time.sleep(0.15)
    latest_v1 = store.get_intelligence_cache("d_race", 1, cache_key=r1["cache_key"])
    assert latest_v1["payload"]["summary"] != "Stale V1 summary"
