"""Deterministic, non-destructive persisted dashboard layout normalizer.

Runs at hydration/presentation time without destructively rewriting saved DB
versions. Fixes overlapping coordinates, invalid grid widths from older
dashboard versions, and trailing whitespace on partial chart rows (e.g., two
4-column charts sitting in a 12-column row) while preserving valid user-chosen
proportions wherever practical.
"""
from __future__ import annotations

from typing import Any

_VALID_CHART_WIDTHS = (4, 6, 8, 12)
_VALID_TABLE_WIDTHS = (6, 8, 12)


def _clamp_width(raw_w: Any, allowed: tuple[int, ...], default: int) -> int:
    try:
        w = int(raw_w)
    except (TypeError, ValueError):
        return default
    if w in allowed:
        return w
    if w < allowed[0]:
        return allowed[0]
    if w > 12:
        return 12
    # Snap to nearest allowed width deterministically
    return min(allowed, key=lambda cand: (abs(cand - w), -cand))


def _expand_row_widths(row_widths: list[int]) -> list[int]:
    """Expand a partial 12-column row cleanly to avoid trailing whitespace."""
    total = sum(row_widths)
    if total >= 12 or not row_widths:
        return row_widths
    n = len(row_widths)
    if n == 1:
        return [12]
    if n == 2:
        # Preserve equal vs asymmetric user intent (e.g. 4+4 -> 6+6; 4+6 -> 4+8)
        if row_widths[0] == row_widths[1]:
            return [6, 6]
        return [4, 8] if row_widths[0] < row_widths[1] else [8, 4]
    # 3+ items on one row summing <12 -> distribute evenly
    base = 12 // n
    rem = 12 - base * n
    return [base + (1 if idx < rem else 0) for idx in range(n)]


def normalize_dashboard_layout(widgets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return widget dicts with normalized non-overlapping 12-col layout positions.

    Does NOT reorder the caller's list or mutate persisted storage; returns
    shallow copies with clean `layout` dicts suitable for rendering.
    """
    if not widgets:
        return []

    out = [dict(w) for w in widgets]
    kpi_indices = [i for i, w in enumerate(out) if str(w.get("widget_type") or "") == "kpi"]
    chart_indices = [i for i, w in enumerate(out) if str(w.get("widget_type") or "chart") == "chart"]
    table_indices = [i for i, w in enumerate(out) if str(w.get("widget_type") or "") == "table"]

    cursor_y = 0

    # 1. KPI strip (row-packed across 12 cols)
    if kpi_indices:
        n_kpi = len(kpi_indices)
        kpi_w = 12 if n_kpi == 1 else (6 if n_kpi == 2 else (4 if n_kpi == 3 else 3))
        cursor_x = 0
        for idx in kpi_indices:
            if cursor_x + kpi_w > 12:
                cursor_x = 0
                cursor_y += 2
            out[idx]["layout"] = {"x": cursor_x, "y": cursor_y, "w": kpi_w, "h": 2}
            cursor_x += kpi_w
        cursor_y += 2

    # 2. Chart grid (pack into 12-col rows, then expand partial rows to eliminate dead whitespace)
    if chart_indices:
        rows: list[list[tuple[int, int, int]]] = []
        current_row: list[tuple[int, int, int]] = []
        row_sum = 0
        for idx in chart_indices:
            raw_layout = out[idx].get("layout") if isinstance(out[idx].get("layout"), dict) else {}
            w = _clamp_width(raw_layout.get("w"), _VALID_CHART_WIDTHS, 6)
            h_raw = raw_layout.get("h")
            h = int(h_raw) if isinstance(h_raw, int) and 3 <= h_raw <= 8 else 4
            if current_row and row_sum + w > 12:
                rows.append(current_row)
                current_row = []
                row_sum = 0
            current_row.append((idx, w, h))
            row_sum += w
        if current_row:
            rows.append(current_row)

        for row in rows:
            expanded = _expand_row_widths([item[1] for item in row])
            row_h = max(item[2] for item in row)
            cursor_x = 0
            for (idx, _orig_w, _h), norm_w in zip(row, expanded):
                out[idx]["layout"] = {"x": cursor_x, "y": cursor_y, "w": norm_w, "h": row_h}
                cursor_x += norm_w
            cursor_y += row_h

    # 3. Details tables (full width unless two 6-col tables pair cleanly)
    if table_indices:
        rows_t: list[list[tuple[int, int, int]]] = []
        cur_t: list[tuple[int, int, int]] = []
        sum_t = 0
        for idx in table_indices:
            raw_layout = out[idx].get("layout") if isinstance(out[idx].get("layout"), dict) else {}
            w = _clamp_width(raw_layout.get("w"), _VALID_TABLE_WIDTHS, 12)
            h_raw = raw_layout.get("h")
            h = int(h_raw) if isinstance(h_raw, int) and 4 <= h_raw <= 10 else 5
            if cur_t and sum_t + w > 12:
                rows_t.append(cur_t)
                cur_t = []
                sum_t = 0
            cur_t.append((idx, w, h))
            sum_t += w
        if cur_t:
            rows_t.append(cur_t)

        for row in rows_t:
            expanded = _expand_row_widths([item[1] for item in row])
            row_h = max(item[2] for item in row)
            cursor_x = 0
            for (idx, _orig_w, _h), norm_w in zip(row, expanded):
                out[idx]["layout"] = {"x": cursor_x, "y": cursor_y, "w": norm_w, "h": row_h}
                cursor_x += norm_w
            cursor_y += row_h

    return out
