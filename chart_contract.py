"""The chart contract shared by the API validator and the React renderer.

Keep this list deliberately limited to charts the current frontend can render.
"""
from __future__ import annotations

import re
from numbers import Real
from typing import Any

SUPPORTED_CHART_TYPES = frozenset({
    "bar", "horizontal_bar", "grouped_bar", "stacked_bar", "stacked_bar_100",
    "line", "multi_line", "area", "stacked_area", "pie", "doughnut",
    "scatter", "histogram",
})

_MULTI_SERIES_TYPES = frozenset({"grouped_bar", "stacked_bar", "stacked_bar_100", "multi_line", "stacked_area"})
_TEMPORAL_COL_RE = re.compile(r"(?:date|month|year|quarter|week|day|time|period)", re.I)
_TEMPORAL_VAL_RE = re.compile(r"^\d{4}[-/]\d{2}(?:[-/]\d{2})?(?:[T\s].*)?$")

def _numeric(row: dict, field: str) -> bool:
    value = row.get(field)
    return isinstance(value, Real) and not isinstance(value, bool)

def _looks_temporal(rows: list[dict], field: str) -> bool:
    if _TEMPORAL_COL_RE.search(str(field)):
        return True
    sample = [str(r.get(field)).strip() for r in rows[:5] if r.get(field) is not None]
    return bool(sample) and all(_TEMPORAL_VAL_RE.match(v) for v in sample)

def _fallback(rows: list[dict], columns: list[str]) -> str | None:
    if len(rows) < 2:
        return None
    numeric = [c for c in columns if any(_numeric(r, c) for r in rows)]
    dimensions = [c for c in columns if c not in numeric]
    if not numeric:
        return None
    if len(numeric) >= 2 and not dimensions:
        return "scatter"
    if dimensions:
        if len(rows) >= 3 and _looks_temporal(rows, dimensions[0]):
            return "line"
        max_label_len = max((len(str(r.get(dimensions[0]) or "")) for r in rows[:20]), default=0)
        return "horizontal_bar" if (len(rows) > 5 or max_label_len > 14) else "bar"
    return "line"

def validate_chart(spec: Any, rows: list[dict], columns: list[str]) -> tuple[dict | None, str | None]:
    if not isinstance(spec, dict) or not spec.get("recommended"):
        return {"recommended": False}, None
    rows = [r for r in rows if isinstance(r, dict)]
    if len(rows) < 2:
        return {"recommended": False}, None
    columns = list(columns or (list(rows[0]) if rows else []))
    chart_type = str(spec.get("chart_type", "")).strip().lower()
    numeric = [c for c in columns if any(_numeric(r, c) for r in rows)]
    category = spec.get("category_field") or spec.get("x_axis")
    value = spec.get("value_field") or spec.get("y_axis")
    raw_series = spec.get("series")
    if isinstance(raw_series, list) and raw_series:
        series = list(raw_series)
        if not value and chart_type in _MULTI_SERIES_TYPES and isinstance(series[0], str):
            value = series[0]
    else:
        series = [value] if value else []
    valid = chart_type in SUPPORTED_CHART_TYPES and len(rows) >= 2
    if category and category not in columns or value and value not in columns:
        valid = False
    if chart_type in {"scatter", "bubble"} and len(numeric) < (3 if chart_type == "bubble" else 2):
        valid = False
    if chart_type in {"pie", "doughnut", "bar", "horizontal_bar", "grouped_bar", "stacked_bar", "stacked_bar_100", "line", "multi_line", "area", "stacked_area", "radar", "histogram", "funnel"} and not value:
        valid = False
    if value and not any(_numeric(r, value) for r in rows):
        valid = False
    if not isinstance(series, list) or not series or any(s not in columns or not any(_numeric(r, s) for r in rows) for s in series):
        valid = False
    if valid and chart_type in {"pie", "doughnut"}:
        # Pie/donut charts cannot represent negative values or >6 slices cleanly (SQLBI Rule 15).
        has_negative = any(_numeric(r, value) and float(r[value]) < 0 for r in rows)
        if has_negative or len(rows) > 6:
            valid = False
    if not valid:
        fallback = _fallback(rows, columns)
        if not fallback:
            return {"recommended": False}, "The returned data has no compatible chart dimensions."
        category = category if category in columns else next((c for c in columns if c not in numeric), "")
        value = value if value in numeric else numeric[0]
        series = [s for s in series if isinstance(s, str) and s in numeric] or [value]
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
