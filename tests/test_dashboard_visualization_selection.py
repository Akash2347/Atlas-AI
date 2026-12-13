"""Tests for dynamic result-driven visualization selection and multi-select filter SQL injection."""
from __future__ import annotations

from agent.dashboard.orchestrator import _inject_filters_into_sql
from agent.gemini_qwen_pipeline import AtlasPipeline


def test_scalar_aggregate_always_becomes_kpi_never_single_bar_chart():
    # Even if planner erroneously requested widget_type='chart' and preferred_chart_type='bar'
    w_type, viz = AtlasPipeline._resolve_widget_presentation(
        [{"total_sales_value": 63541367.58612}],
        ["total_sales_value"],
        widget_type="chart",
        preferred_chart_type="bar",
    )
    assert w_type == "kpi"
    assert viz["recommended"] is False


def test_scalar_with_comparison_becomes_kpi():
    w_type, viz = AtlasPipeline._resolve_widget_presentation(
        [{"total_bookings": 8012, "previous_bookings": 7400}],
        ["total_bookings", "previous_bookings"],
        widget_type="chart",
    )
    assert w_type == "kpi"
    assert viz["recommended"] is False


def test_time_series_selects_line_and_multi_measure_selects_multi_line():
    ts_rows = [
        {"order_month": "2026-01", "total_revenue": 120000},
        {"order_month": "2026-02", "total_revenue": 150000},
        {"order_month": "2026-03", "total_revenue": 180000},
    ]
    w_type, viz = AtlasPipeline._resolve_widget_presentation(ts_rows, ["order_month", "total_revenue"], widget_type="chart")
    assert w_type == "chart"
    assert viz["chart_type"] == "line"
    assert viz["x_axis"] == "order_month"
    assert viz["y_axis"] == "total_revenue"

    multi_ts = [
        {"period": "2026-01", "gross_amount": 120000, "net_amount": 95000},
        {"period": "2026-02", "gross_amount": 150000, "net_amount": 115000},
    ]
    w_type2, viz2 = AtlasPipeline._resolve_widget_presentation(multi_ts, ["period", "gross_amount", "net_amount"], widget_type="chart")
    assert w_type2 == "chart"
    assert viz2["chart_type"] == "multi_line"
    assert viz2["series"] == ["gross_amount", "net_amount"]


def test_categorical_comparison_negative_values_and_long_labels():
    # Negative values must NOT use pie/doughnut; fall back to bar
    neg_rows = [
        {"division": "Alpha", "net_margin": 42000},
        {"division": "Beta", "net_margin": -15000},
        {"division": "Gamma", "net_margin": 21000},
    ]
    w_type, viz = AtlasPipeline._resolve_widget_presentation(
        neg_rows, ["division", "net_margin"], widget_type="chart", preferred_chart_type="pie"
    )
    assert w_type == "chart"
    assert viz["chart_type"] == "bar"
    assert viz["category_field"] == "division"
    assert viz["category_field"] != viz["value_field"]

    # Very long category labels auto-select horizontal_bar
    long_rows = [
        {"program_name": "Enterprise Cloud Modernization Initiative North", "spend": 500000},
        {"program_name": "Regional Supply Chain Telemetry Upgrade Program", "spend": 380000},
        {"program_name": "Customer Retention Analytics Platform Expansion", "spend": 290000},
    ]
    w_type_l, viz_l = AtlasPipeline._resolve_widget_presentation(long_rows, ["program_name", "spend"], widget_type="chart")
    assert w_type_l == "chart"
    assert viz_l["chart_type"] == "horizontal_bar"


def test_multi_measure_categorical_and_detailed_table_and_empty_and_nulls():
    mm_rows = [
        {"region": "North", "billed": 400, "collected": 350},
        {"region": "South", "billed": 300, "collected": 280},
    ]
    w_mm, viz_mm = AtlasPipeline._resolve_widget_presentation(mm_rows, ["region", "billed", "collected"], widget_type="chart")
    assert w_mm == "chart"
    assert viz_mm["chart_type"] == "grouped_bar"
    assert viz_mm["series"] == ["billed", "collected"]

    # Wide detailed record set -> table
    wide_rows = [
        {"a": "x", "b": "y", "c": "z", "d": "w", "e": "u", "amount": 10},
        {"a": "x2", "b": "y2", "c": "z2", "d": "w2", "e": "u2", "amount": 20},
    ]
    w_tbl, viz_tbl = AtlasPipeline._resolve_widget_presentation(
        wide_rows, ["a", "b", "c", "d", "e", "amount"], widget_type="chart"
    )
    assert w_tbl == "table"
    assert viz_tbl["recommended"] is False

    # Empty result stays safe
    w_empty, viz_empty = AtlasPipeline._resolve_widget_presentation([], ["a", "b"], widget_type="chart")
    assert viz_empty["recommended"] is False

    # All-null measures fall back to table
    null_rows = [{"cat": "A", "val": None}, {"cat": "B", "val": None}]
    w_null, viz_null = AtlasPipeline._resolve_widget_presentation(null_rows, ["cat", "val"], widget_type="chart")
    assert w_null == "table"


def test_multi_select_and_date_range_filter_sql_parameterization():
    schema = {
        "tables": {
            "orders": {
                "columns": {
                    "region": {"type": "TEXT"},
                    "order_date": {"type": "DATE"},
                    "amount": {"type": "REAL"},
                }
            }
        }
    }
    sql = "SELECT region, SUM(amount) AS total_amount FROM orders GROUP BY region"
    filters = [
        {"table": "orders", "column": "region", "filter_type": "category", "value": ["North", "West"]},
        {"table": "orders", "column": "order_date", "filter_type": "date_range", "value": {"from": "2026-01-01", "to": "2026-06-30"}},
    ]
    injected = _inject_filters_into_sql(sql, [], filters, schema, "sqlite")
    assert injected is not None
    new_sql, params = injected
    assert "IN (:p0, :p1)" in new_sql
    assert ":p2" in new_sql and ":p3" in new_sql
    assert params == ["North", "West", "2026-01-01", "2026-06-30"]
