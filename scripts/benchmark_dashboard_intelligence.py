"""Benchmark Dashboard Intelligence cold vs cached latency on live RealEstateDB (read-only)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.dashboard.intelligence import DashboardIntelligenceService
from memory.dashboard_store import DashboardStore
from web_api.server import DBS


def main() -> None:
    rows = DBS.list_connections(1)
    target = next(r for r in rows if "realestate" in str(r.get("label") or r.get("database") or "").lower())
    conn = DBS.build_connector(1, str(target["id"]))
    cid = str(target["id"])
    try:
        sales_kpi = conn.execute_select("SELECT SUM(total_sale_value) AS total_sale_value FROM booking", params=[])
        rcpt_kpi = conn.execute_select("SELECT SUM(amount) AS cleared_receipts FROM receipt WHERE receipt_status = 'Cleared'", params=[])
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
    finally:
        conn.close()

    dash = {
        "dashboard_id": "bench-real-1",
        "title": "Real Estate Executive Overview",
        "version": 1,
        "display_currency": "INR",
        "filters": [],
        "widgets": [
            {"id": "w_sales", "title": "Total Booking Sales", "widget_type": "kpi", "source_id": cid, "status": "ready", "columns": sales_kpi["columns"], "rows": sales_kpi["rows"], "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}}},
            {"id": "w_rcpt", "title": "Cleared Receipts Collected", "widget_type": "kpi", "source_id": cid, "status": "ready", "columns": rcpt_kpi["columns"], "rows": rcpt_kpi["rows"], "column_semantics": {"cleared_receipts": {"type": "currency", "currency": "INR"}}},
            {"id": "w_mo", "title": "2024 Monthly Booking Sales", "widget_type": "chart", "source_id": cid, "status": "ready", "columns": monthly["columns"], "rows": monthly["rows"], "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}}, "visualization": {"chart_type": "line"}},
            {"id": "w_proj", "title": "Top Projects by Sale Value", "widget_type": "chart", "source_id": cid, "status": "ready", "columns": projects["columns"], "rows": projects["rows"], "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}}, "visualization": {"chart_type": "bar"}},
            {"id": "w_canc", "title": "Project Cancellation Rate (%)", "widget_type": "chart", "source_id": cid, "status": "ready", "columns": cancel_rates["columns"], "rows": cancel_rates["rows"], "column_semantics": {"cancellation_rate_pct": {"type": "percentage"}}, "visualization": {"chart_type": "bar"}},
        ],
    }

    with tempfile.TemporaryDirectory() as td:
        store = DashboardStore(Path(td) / "bench.db")
        svc = DashboardIntelligenceService(store)
        t0 = time.perf_counter()
        cold = svc.get_or_refresh(dash, user_id=1, schedule_background_qwen=False)
        cold_wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        t1 = time.perf_counter()
        warm = svc.get_or_refresh(dash, user_id=1, schedule_background_qwen=False)
        warm_wall_ms = round((time.perf_counter() - t1) * 1000.0, 2)

        bench = {
            "datasource": "RealEstateDB",
            "widgets": 5,
            "cold_wall_ms": cold_wall_ms,
            "warm_cache_hit_wall_ms": warm_wall_ms,
            "speedup_x": round(cold_wall_ms / max(warm_wall_ms, 0.01), 2),
            "cold_timings": cold["timings"],
            "warm_timings": warm["timings"],
            "insights_count": len(cold["insights"]),
            "anomalies_count": len(cold["anomalies"]),
            "cross_widget_count": len(cold["cross_widget"]),
            "recommendations_count": len(cold["recommendations"]),
            "summary": cold["summary"],
            "metrics": svc.metrics,
        }
        out = ROOT / "benchmarks/dashboard_intelligence_benchmark.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(bench, indent=2, default=str), encoding="utf-8")
        print(json.dumps(bench, indent=2, default=str))


if __name__ == "__main__":
    main()
