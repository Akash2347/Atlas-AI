"""The chart contract shared by the API validator and the React renderer.

Keep this list deliberately limited to charts the current frontend can render.
"""
from __future__ import annotations

from numbers import Real
from typing import Any

SUPPORTED_CHART_TYPES = frozenset({
    "bar", "horizontal_bar", "grouped_bar", "stacked_bar",
    "line", "multi_line", "area", "stacked_area", "pie", "doughnut",
    "scatter",
})

def _numeric(row: dict, field: str) -> bool:
    value = row.get(field)
    return isinstance(value, Real) and not isinstance(value, bool)

def _fallback(rows: list[dict], columns: list[str]) -> str | None:
    numeric = [c for c in columns if any(_numeric(r, c) for r in rows)]
    dimensions = [c for c in columns if c not in numeric]
    if not rows or not numeric:
        return None
    if len(numeric) >= 2 and not dimensions:
        return "scatter"
    return "bar" if dimensions else "line"

def validate_chart(spec: Any, rows: list[dict], columns: list[str]) -> tuple[dict | None, str | None]:
    if not isinstance(spec, dict) or not spec.get("recommended"):
        return {"recommended": False}, None
    rows = [r for r in rows if isinstance(r, dict)]
    columns = list(columns or (list(rows[0]) if rows else []))
    chart_type = str(spec.get("chart_type", "")).strip().lower()
    numeric = [c for c in columns if any(_numeric(r, c) for r in rows)]
    category = spec.get("category_field") or spec.get("x_axis")
    value = spec.get("value_field") or spec.get("y_axis")
    series = spec.get("series") or ([value] if value else [])
    valid = chart_type in SUPPORTED_CHART_TYPES and rows
    if category and category not in columns or value and value not in columns:
        valid = False
    if chart_type in {"scatter", "bubble"} and len(numeric) < (3 if chart_type == "bubble" else 2):
        valid = False
    if chart_type in {"pie", "doughnut", "bar", "horizontal_bar", "grouped_bar", "stacked_bar", "stacked_bar_100", "line", "multi_line", "area", "stacked_area", "radar", "histogram", "funnel"} and not value:
        valid = False
    if value and not any(_numeric(r, value) for r in rows):
        valid = False
    if not isinstance(series, list) or any(s not in columns or not any(_numeric(r, s) for r in rows) for s in series):
        valid = False
    if not valid:
        fallback = _fallback(rows, columns)
        if not fallback:
            return {"recommended": False}, "The returned data has no compatible chart dimensions."
        category = category if category in columns else next((c for c in columns if c not in numeric), "")
        value = value if value in numeric else numeric[0]
        series = [value]
        chart_type = fallback
    return {
        "recommended": True, "chart_type": chart_type,
        "title": str(spec.get("title") or "Query results")[:180],
        "description": str(spec.get("description") or "")[:500],
        "x_axis": category or None, "y_axis": value or None,
        "category_field": category or None, "value_field": value or None,
        "series": series, "stacked": bool(spec.get("stacked")),
        "reason": str(spec.get("recommendation_reason") or spec.get("reason") or "The returned data is suitable for this chart")[:500],
    }, None
