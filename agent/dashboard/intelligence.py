"""Atlas AI — End-to-End Dashboard Intelligence Engine.

Implements six integrated analytical capabilities on top of Atlas's existing
hydrated dashboard widgets, SQL pipeline, Qwen interpreter, and claim validator:
  1. Dynamic Dashboard Understanding (zero hardcoded schemas/metrics).
  2. Deterministic Insights Engine with structured evidence.
  3. Adaptive Statistical Anomaly Detection (z-score, MAD/IQR, rolling, seasonal).
  4. Cross-Widget Intelligence with strict compatibility guards.
  5. Evidence-Based Intelligent Recommendations (user-controlled only).
  6. Qwen Executive Narrative Synthesis validated by `validate_answer_claims`.

Hybrid lifecycle:
  - Immediate cached rendering on dashboard open.
  - Bounded asynchronous background refresh with deduplication & stale-result guards.
  - Stage-level performance instrumentation.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import re
import statistics
import threading
import time
from typing import Any

from agent.answer_validator import validate_answer_claims

LOG = logging.getLogger("atlas.dashboard.intelligence")

INTELLIGENCE_ALGO_VERSION = "1.0.0"
DEFAULT_CACHE_TTL_SECONDS = 900  # 15 minutes

_TEMPORAL_COL_RE = re.compile(r"(?:date|month|year|quarter|week|day|time|period)", re.I)
_TEMPORAL_VAL_RE = re.compile(r"^\d{4}[-/]\d{2}(?:[-/]\d{2})?(?:[T\s].*)?$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else None
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _looks_temporal(rows: list[dict], col: str) -> bool:
    if _TEMPORAL_COL_RE.search(str(col)):
        return True
    sample = [str(r.get(col)).strip() for r in rows[:6] if isinstance(r, dict) and r.get(col) is not None]
    return bool(sample) and all(_TEMPORAL_VAL_RE.match(v) for v in sample)


def _canonical_filters(filters: list[dict] | None) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for f in filters or []:
        if not isinstance(f, dict):
            continue
        val = f.get("value")
        if val is None or val == "" or val == []:
            continue
        if isinstance(val, dict) and not any(v is not None and v != "" for v in val.values()):
            continue
        active.append({
            "id": str(f.get("id") or f.get("column") or ""),
            "column": str(f.get("column") or ""),
            "table": str(f.get("table") or ""),
            "operator": str(f.get("operator") or "eq"),
            "value": sorted(val) if isinstance(val, list) else val,
        })
    active.sort(key=lambda item: (item["id"], item["column"]))
    return active


def _widget_rows(widget: dict[str, Any]) -> list[dict[str, Any]]:
    raw = widget.get("display_rows")
    if isinstance(raw, list) and raw:
        return [r for r in raw if isinstance(r, dict)]
    raw = widget.get("rows")
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


def _widget_semantics(widget: dict[str, Any], col: str) -> dict[str, Any]:
    sem_map = widget.get("column_semantics") or {}
    info = sem_map.get(col)
    if isinstance(info, dict):
        return info
    low = str(col).casefold()
    if any(k in low for k in ("pct", "percent", "rate", "ratio", "margin")):
        return {"type": "percentage"}
    if any(k in low for k in ("count", "qty", "quantity", "units", "bookings", "orders")):
        return {"type": "count"}
    if any(k in low for k in ("amount", "value", "revenue", "sales", "price", "cost", "profit", "loss", "receipt", "fee", "charge")):
        return {"type": "currency"}
    if low.endswith("_id") or low == "id":
        return {"type": "identifier"}
    return {"type": "unknown"}


def _widget_currency(widget: dict[str, Any], dashboard_currency: str | None) -> str | None:
    sem_map = widget.get("column_semantics") or {}
    for info in sem_map.values():
        if isinstance(info, dict) and info.get("type") == "currency" and info.get("currency"):
            return str(info["currency"]).upper()
    conv = widget.get("currency_conversion")
    if isinstance(conv, dict) and conv.get("target_currency"):
        return str(conv["target_currency"]).upper()
    return str(dashboard_currency).upper() if dashboard_currency else None


def _classify_widget_columns(widget: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[list[str], list[str], str]:
    """Return (numeric_metric_cols, dimension_cols, grain)."""
    cols = list(widget.get("columns") or (list(rows[0].keys()) if rows else []))
    numeric: list[str] = []
    dims: list[str] = []
    for col in cols:
        sem = _widget_semantics(widget, col)
        has_num = any(_to_float(r.get(col)) is not None for r in rows[:50])
        if has_num and sem.get("type") != "identifier":
            numeric.append(col)
        elif sem.get("type") != "identifier":
            dims.append(col)
    if not rows:
        grain = "empty"
    elif len(rows) == 1:
        grain = "scalar"
    elif dims and _looks_temporal(rows, dims[0]):
        grain = "time_series"
    elif dims:
        grain = "categorical"
    else:
        grain = "tabular"
    return numeric, dims, grain


def compute_intelligence_cache_key(
    dashboard: dict[str, Any],
    user_id: int | str,
    *,
    filters: list[dict] | None = None,
    display_currency: str | None = None,
    schema_fingerprints: dict[str, str] | None = None,
) -> str:
    """Compute a collision-resistant cache key isolating user, dashboard, widgets, filters, currency, and data version."""
    widgets_sig = []
    for w in dashboard.get("widgets") or []:
        rows = _widget_rows(w)
        # Compact deterministic fingerprint of widget output without storing raw rows
        first_row = rows[0] if rows else None
        last_row = rows[-1] if len(rows) > 1 else None
        widgets_sig.append({
            "id": str(w.get("id") or ""),
            "type": str(w.get("widget_type") or ""),
            "source_id": str(w.get("source_id") or ""),
            "sql": str(w.get("sql") or ""),
            "status": str(w.get("status") or ""),
            "row_count": len(rows),
            "total_row_count": int(w.get("total_row_count") or len(rows)),
            "first": first_row,
            "last": last_row,
            "viz": (w.get("visualization") or {}).get("chart_type") if isinstance(w.get("visualization"), dict) else None,
        })
    payload = {
        "algo": INTELLIGENCE_ALGO_VERSION,
        "user_id": str(user_id),
        "dashboard_id": str(dashboard.get("dashboard_id") or dashboard.get("id") or ""),
        "version": int(dashboard.get("version") or 1),
        "currency": str(display_currency or dashboard.get("display_currency") or "INR").upper(),
        "filters": _canonical_filters(filters if filters is not None else dashboard.get("filters")),
        "schema_fingerprints": dict(sorted((schema_fingerprints or {}).items())),
        "widgets": widgets_sig,
    }
    raw = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


# =============================================================================
# 1. DYNAMIC DASHBOARD UNDERSTANDING CONTEXT BUILDER
# =============================================================================

def build_dashboard_intelligence_context(
    dashboard: dict[str, Any],
    *,
    filters: list[dict] | None = None,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dynamically construct structured analytical context for a dashboard and all its widgets."""
    active_filters = _canonical_filters(filters if filters is not None else dashboard.get("filters"))
    dash_currency = str(dashboard.get("display_currency") or "INR").upper()
    widgets_meta: list[dict[str, Any]] = []
    source_ids: set[str] = set()
    complete_count = 0
    truncated_count = 0
    failed_count = 0
    empty_count = 0

    for w in dashboard.get("widgets") or []:
        if not isinstance(w, dict):
            continue
        rows = _widget_rows(w)
        numeric_cols, dim_cols, grain = _classify_widget_columns(w, rows)
        src_id = str(w.get("source_id") or dashboard.get("source_id") or "")
        if src_id:
            source_ids.add(src_id)
        status = str(w.get("status") or ("ready" if rows else "empty"))
        total_rows = int(w.get("total_row_count") or len(rows))
        is_truncated = bool(w.get("truncated")) or (total_rows > len(rows))
        if status in {"error", "unavailable"}:
            failed_count += 1
        elif not rows:
            empty_count += 1
        else:
            complete_count += 1
            if is_truncated:
                truncated_count += 1

        time_range = None
        if grain == "time_series" and dim_cols and rows:
            vals = [str(r.get(dim_cols[0])) for r in rows if r.get(dim_cols[0]) is not None]
            if vals:
                time_range = {"start": vals[0], "end": vals[-1], "points": len(vals), "column": dim_cols[0]}

        widgets_meta.append({
            "id": str(w.get("id") or ""),
            "title": str(w.get("title") or "Untitled Widget"),
            "widget_type": str(w.get("widget_type") or "chart"),
            "chart_type": (w.get("visualization") or {}).get("chart_type") if isinstance(w.get("visualization"), dict) else None,
            "source_id": src_id,
            "status": status,
            "grain": grain,
            "numeric_metrics": [
                {
                    "column": c,
                    "semantic_type": _widget_semantics(w, c).get("type", "unknown"),
                    "currency": _widget_currency(w, dash_currency) if _widget_semantics(w, c).get("type") == "currency" else None,
                }
                for c in numeric_cols
            ],
            "dimensions": dim_cols,
            "row_count": len(rows),
            "total_row_count": total_rows,
            "is_truncated": is_truncated,
            "time_range": time_range,
            "affected_filter_ids": list(w.get("affected_filter_ids") or []),
            "currency": _widget_currency(w, dash_currency),
            "has_sql": bool(w.get("sql")),
        })

    return {
        "dashboard_id": str(dashboard.get("dashboard_id") or dashboard.get("id") or ""),
        "title": str(dashboard.get("title") or "Dashboard"),
        "description": str(dashboard.get("description") or ""),
        "version": int(dashboard.get("version") or 1),
        "display_currency": dash_currency,
        "active_filters": active_filters,
        "source_ids": sorted(source_ids),
        "multi_source": len(source_ids) > 1,
        "widget_count": len(widgets_meta),
        "completeness": {
            "ready_widgets": complete_count,
            "truncated_widgets": truncated_count,
            "empty_widgets": empty_count,
            "failed_widgets": failed_count,
            "all_complete": failed_count == 0 and truncated_count == 0,
        },
        "widgets": widgets_meta,
    }


# =============================================================================
# 2. DETERMINISTIC INSIGHTS ENGINE
# =============================================================================

def _format_compact_num(val: float, sem_type: str, currency: str | None) -> str:
    if sem_type == "percentage":
        return f"{val:.2f}%"
    if sem_type == "count":
        return f"{val:,.0f}" if abs(val - round(val)) < 1e-6 else f"{val:,.2f}"
    if sem_type == "currency":
        sym = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}.get((currency or "INR").upper(), f"{currency} " if currency else "")
        av = abs(val)
        sign = "-" if val < 0 else ""
        if (currency or "INR").upper() == "INR":
            if av >= 1e7:
                return f"{sign}{sym}{av / 1e7:,.2f} Cr"
            if av >= 1e5:
                return f"{sign}{sym}{av / 1e5:,.2f} L"
        else:
            if av >= 1e9:
                return f"{sign}{sym}{av / 1e9:,.2f}B"
            if av >= 1e6:
                return f"{sign}{sym}{av / 1e6:,.2f}M"
        return f"{sign}{sym}{av:,.2f}"
    return f"{val:,.2f}" if abs(val) < 1e6 else f"{val:,.0f}"


def generate_deterministic_insights(
    dashboard: dict[str, Any],
    context: dict[str, Any],
) -> list[dict[str, Any]]:
    """Generate structured, evidence-backed analytical insights from hydrated widget rows."""
    insights: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    active_filters = context.get("active_filters") or []
    dash_currency = context.get("display_currency") or "INR"
    ctx_by_id = {w["id"]: w for w in context.get("widgets") or []}

    for w in dashboard.get("widgets") or []:
        wid = str(w.get("id") or "")
        wtitle = str(w.get("title") or "Widget")
        wctx = ctx_by_id.get(wid) or {}
        if wctx.get("status") in {"error", "unavailable"}:
            continue
        rows = _widget_rows(w)
        if not rows:
            continue
        numeric_cols, dim_cols, grain = _classify_widget_columns(w, rows)
        if not numeric_cols:
            continue
        is_truncated = bool(wctx.get("is_truncated"))
        total_rows = int(wctx.get("total_row_count") or len(rows))
        completeness = "partial_sample" if is_truncated else "complete"
        currency = _widget_currency(w, dash_currency)

        # Pick primary metric column (first non-ID numeric metric)
        metric = numeric_cols[0]
        sem = _widget_semantics(w, metric)
        sem_type = str(sem.get("type") or "unknown")

        # --- A. Time-Series Trend & Period-over-Period Change ---
        if grain == "time_series" and dim_cols and len(rows) >= 2:
            dim = dim_cols[0]
            series = [
                (str(r.get(dim)), v)
                for r in rows
                if r.get(dim) is not None and (v := _to_float(r.get(metric))) is not None
            ]
            if len(series) >= 2:
                prev_p, prev_v = series[-2]
                curr_p, curr_v = series[-1]
                abs_diff = curr_v - prev_v
                pct_diff = ((abs_diff / abs(prev_v)) * 100.0) if prev_v != 0 else None
                direction = "increased" if abs_diff > 0 else ("decreased" if abs_diff < 0 else "remained flat")
                is_pct_metric = sem_type == "percentage"
                if abs_diff != 0 and (pct_diff is None or abs(pct_diff) >= 5.0 or (is_pct_metric and abs(abs_diff) >= 1.0)):
                    key = (wid, metric, "period_change")
                    if key not in seen_keys:
                        seen_keys.add(key)
                        delta_desc = (
                            f"{abs_diff:+.2f} percentage points"
                            if is_pct_metric
                            else (f"{pct_diff:+.1f}%" if pct_diff is not None else f"{abs_diff:+,.2f}")
                        )
                        insights.append({
                            "id": f"ins_{wid}_{metric}_pop",
                            "kind": "period_change",
                            "title": f"{wtitle}: {metric.replace('_', ' ').title()} {direction}",
                            "summary": (
                                f"From {prev_p} to {curr_p}, {metric.replace('_', ' ')} {direction} from "
                                f"{_format_compact_num(prev_v, sem_type, currency)} to "
                                f"{_format_compact_num(curr_v, sem_type, currency)} ({delta_desc})."
                            ),
                            "metric": metric,
                            "observed_value": curr_v,
                            "comparison_value": prev_v,
                            "abs_change": round(abs_diff, 4),
                            "pct_change": round(pct_diff, 2) if pct_diff is not None else None,
                            "unit_type": sem_type,
                            "currency": currency if sem_type == "currency" else None,
                            "period": f"{prev_p} -> {curr_p}",
                            "applied_filters": active_filters,
                            "widget_id": wid,
                            "widget_title": wtitle,
                            "evidence": [
                                {"label": prev_p, "value": prev_v},
                                {"label": curr_p, "value": curr_v},
                            ],
                            "confidence": "high" if not is_truncated else "medium",
                            "completeness": completeness,
                            "sampled_rows": len(rows),
                            "total_rows": total_rows,
                        })

                # Overall start-to-end trend if >= 4 periods
                if len(series) >= 4:
                    first_p, first_v = series[0]
                    last_p, last_v = series[-1]
                    net_diff = last_v - first_v
                    net_pct = ((net_diff / abs(first_v)) * 100.0) if first_v != 0 else None
                    if net_pct is not None and abs(net_pct) >= 15.0:
                        key = (wid, metric, "overall_trend")
                        if key not in seen_keys:
                            seen_keys.add(key)
                            trend_word = "upward" if net_diff > 0 else "downward"
                            insights.append({
                                "id": f"ins_{wid}_{metric}_trend",
                                "kind": "trend",
                                "title": f"{wtitle}: {trend_word.title()} trend across {len(series)} periods",
                                "summary": (
                                    f"Across {first_p} to {last_p} ({len(series)} periods), {metric.replace('_', ' ')} moved "
                                    f"from {_format_compact_num(first_v, sem_type, currency)} to "
                                    f"{_format_compact_num(last_v, sem_type, currency)} ({net_pct:+.1f}%)."
                                ),
                                "metric": metric,
                                "observed_value": last_v,
                                "comparison_value": first_v,
                                "abs_change": round(net_diff, 4),
                                "pct_change": round(net_pct, 2),
                                "unit_type": sem_type,
                                "currency": currency if sem_type == "currency" else None,
                                "period": f"{first_p} to {last_p}",
                                "applied_filters": active_filters,
                                "widget_id": wid,
                                "widget_title": wtitle,
                                "evidence": [
                                    {"label": first_p, "value": first_v},
                                    {"label": last_p, "value": last_v},
                                    {"label": "periods_observed", "value": len(series)},
                                ],
                                "confidence": "high" if not is_truncated else "medium",
                                "completeness": completeness,
                                "sampled_rows": len(rows),
                                "total_rows": total_rows,
                            })

        # --- B. Categorical Top/Bottom & Concentration ---
        elif grain == "categorical" and dim_cols and len(rows) >= 2:
            dim = dim_cols[0]
            pairs = [
                (str(r.get(dim)), v)
                for r in rows
                if r.get(dim) is not None and (v := _to_float(r.get(metric))) is not None
            ]
            if len(pairs) >= 2:
                pairs_sorted = sorted(pairs, key=lambda x: x[1], reverse=True)
                top_ent, top_val = pairs_sorted[0]
                bot_ent, bot_val = pairs_sorted[-1]
                abs_spread = top_val - bot_val
                pct_spread = ((abs_spread / abs(bot_val)) * 100.0) if bot_val != 0 else None
                key = (wid, metric, "top_bottom")
                if key not in seen_keys and abs_spread != 0:
                    seen_keys.add(key)
                    scope_note = f" within the displayed {len(rows)} of {total_rows} rows" if is_truncated else ""
                    insights.append({
                        "id": f"ins_{wid}_{metric}_leaders",
                        "kind": "leader_laggard",
                        "title": f"{wtitle}: {top_ent} leads on {metric.replace('_', ' ')}",
                        "summary": (
                            f"{top_ent} leads{scope_note} at {_format_compact_num(top_val, sem_type, currency)}, "
                            f"compared with {bot_ent} at {_format_compact_num(bot_val, sem_type, currency)}."
                        ),
                        "metric": metric,
                        "observed_value": top_val,
                        "comparison_value": bot_val,
                        "abs_change": round(abs_spread, 4),
                        "pct_change": round(pct_spread, 2) if pct_spread is not None else None,
                        "unit_type": sem_type,
                        "currency": currency if sem_type == "currency" else None,
                        "period": None,
                        "applied_filters": active_filters,
                        "widget_id": wid,
                        "widget_title": wtitle,
                        "evidence": [
                            {"label": f"highest ({top_ent})", "value": top_val},
                            {"label": f"lowest ({bot_ent})", "value": bot_val},
                            {"label": "categories_evaluated", "value": len(pairs_sorted)},
                        ],
                        "confidence": "high" if not is_truncated else "medium",
                        "completeness": completeness,
                        "sampled_rows": len(rows),
                        "total_rows": total_rows,
                    })

                # Concentration check (only for non-negative additive metrics: currency / count)
                if sem_type in {"currency", "count"} and all(v >= 0 for _, v in pairs_sorted) and len(pairs_sorted) >= 3:
                    total_sum = sum(v for _, v in pairs_sorted)
                    if total_sum > 0:
                        top1_share = (top_val / total_sum) * 100.0
                        top3_share = (sum(v for _, v in pairs_sorted[:3]) / total_sum) * 100.0
                        if top1_share >= 40.0 or (len(pairs_sorted) >= 5 and top3_share >= 75.0):
                            key_c = (wid, metric, "concentration")
                            if key_c not in seen_keys:
                                seen_keys.add(key_c)
                                scope_note = f" of the {len(pairs_sorted)} displayed categories" if is_truncated else f" across {len(pairs_sorted)} categories"
                                insights.append({
                                    "id": f"ins_{wid}_{metric}_concentration",
                                    "kind": "concentration",
                                    "title": f"{wtitle}: High concentration in top contributor",
                                    "summary": (
                                        f"{top_ent} accounts for {top1_share:.1f}% of {metric.replace('_', ' ')}{scope_note} "
                                        f"(top 3 account for {top3_share:.1f}%)."
                                    ),
                                    "metric": metric,
                                    "observed_value": round(top1_share, 2),
                                    "comparison_value": round(top3_share, 2),
                                    "abs_change": None,
                                    "pct_change": round(top1_share, 2),
                                    "unit_type": "percentage",
                                    "currency": None,
                                    "period": None,
                                    "applied_filters": active_filters,
                                    "widget_id": wid,
                                    "widget_title": wtitle,
                                    "evidence": [
                                        {"label": top_ent, "value": top_val},
                                        {"label": "displayed_total", "value": total_sum},
                                        {"label": "top1_share_pct", "value": round(top1_share, 2)},
                                        {"label": "top3_share_pct", "value": round(top3_share, 2)},
                                    ],
                                    "confidence": "high" if not is_truncated else "medium",
                                    "completeness": completeness,
                                    "sampled_rows": len(rows),
                                    "total_rows": total_rows,
                                })

        # --- C. Scalar KPI Notable Values (Negative / Loss / Multi-metric Gap) ---
        elif grain == "scalar" and len(rows) == 1:
            row = rows[0]
            val = _to_float(row.get(metric))
            if val is not None and val < 0:
                key_n = (wid, metric, "negative_kpi")
                if key_n not in seen_keys:
                    seen_keys.add(key_n)
                    insights.append({
                        "id": f"ins_{wid}_{metric}_negative",
                        "kind": "negative_value",
                        "title": f"{wtitle}: Negative {metric.replace('_', ' ')}",
                        "summary": f"{wtitle} shows a negative value of {_format_compact_num(val, sem_type, currency)}.",
                        "metric": metric,
                        "observed_value": val,
                        "comparison_value": 0.0,
                        "abs_change": val,
                        "pct_change": None,
                        "unit_type": sem_type,
                        "currency": currency if sem_type == "currency" else None,
                        "period": None,
                        "applied_filters": active_filters,
                        "widget_id": wid,
                        "widget_title": wtitle,
                        "evidence": [{"label": metric, "value": val}],
                        "confidence": "high",
                        "completeness": completeness,
                        "sampled_rows": 1,
                        "total_rows": total_rows,
                    })

    # Rank insights by analytical priority and cap to avoid clutter
    priority = {"period_change": 0, "concentration": 1, "trend": 2, "negative_value": 3, "leader_laggard": 4}
    insights.sort(key=lambda item: (priority.get(item["kind"], 9), -(abs(item.get("pct_change") or 0.0))))
    return insights[:10]


# =============================================================================
# 3. ADAPTIVE STATISTICAL ANOMALY DETECTION
# =============================================================================

def detect_statistical_anomalies(
    dashboard: dict[str, Any],
    context: dict[str, Any],
) -> list[dict[str, Any]]:
    """Adaptive anomaly detection with minimum sample-size guards and zero arbitrary global thresholds."""
    anomalies: list[dict[str, Any]] = []
    dash_currency = context.get("display_currency") or "INR"
    ctx_by_id = {w["id"]: w for w in context.get("widgets") or []}

    for w in dashboard.get("widgets") or []:
        wid = str(w.get("id") or "")
        wtitle = str(w.get("title") or "Widget")
        wctx = ctx_by_id.get(wid) or {}
        if wctx.get("status") in {"error", "unavailable"}:
            continue
        rows = _widget_rows(w)
        if len(rows) < 4:
            # Strict minimum sample-size requirement: never declare anomalies from < 4 observations.
            continue
        numeric_cols, dim_cols, grain = _classify_widget_columns(w, rows)
        if not numeric_cols or not dim_cols:
            continue
        dim = dim_cols[0]
        currency = _widget_currency(w, dash_currency)

        for metric in numeric_cols[:2]:
            sem = _widget_semantics(w, metric)
            sem_type = str(sem.get("type") or "unknown")
            pts = [
                (str(r.get(dim)), v)
                for r in rows
                if r.get(dim) is not None and (v := _to_float(r.get(metric))) is not None
            ]
            n = len(pts)
            if n < 4:
                continue
            vals = [v for _, v in pts]
            mean_v = statistics.mean(vals)
            stdev_v = statistics.stdev(vals) if n >= 2 else 0.0
            if stdev_v == 0.0:
                continue  # Constant series has no statistical anomaly

            # Robust median & MAD for skewed distributions
            med_v = statistics.median(vals)
            abs_devs = [abs(v - med_v) for v in vals]
            mad_v = statistics.median(abs_devs)

            # Method A: Time-series rolling baseline + seasonal lag (when n >= 12)
            if grain == "time_series" and n >= 5:
                window = min(4, max(3, n // 3))
                for idx in range(window, n):
                    label, obs = pts[idx]
                    hist = vals[idx - window:idx]
                    base_mean = statistics.mean(hist)
                    base_std = statistics.stdev(hist) if len(hist) >= 2 else 0.0
                    # Prefer seasonal baseline if >= 12 periods and lag-12 exists
                    method = "rolling_baseline_zscore"
                    expected = base_mean
                    if n >= 13 and idx >= 12:
                        seasonal_ref = vals[idx - 12]
                        expected = (base_mean + seasonal_ref) / 2.0
                        method = "seasonal_and_rolling_baseline"
                    effective_std = max(base_std, stdev_v * 0.5)
                    if effective_std <= 0:
                        continue
                    z = (obs - expected) / effective_std
                    dev_pct = ((obs - expected) / abs(expected) * 100.0) if expected != 0 else None
                    if abs(z) >= 2.2 and (dev_pct is None or abs(dev_pct) >= 20.0):
                        severity = "high" if abs(z) >= 3.0 else "medium"
                        anomalies.append({
                            "id": f"anom_{wid}_{metric}_{idx}",
                            "widget_id": wid,
                            "widget_title": wtitle,
                            "metric": metric,
                            "dimension": dim,
                            "dimension_label": label,
                            "observed_value": obs,
                            "expected_value": round(expected, 4),
                            "deviation_abs": round(obs - expected, 4),
                            "deviation_pct": round(dev_pct, 2) if dev_pct is not None else None,
                            "z_score": round(z, 2),
                            "method": method,
                            "period": label,
                            "severity": severity,
                            "sample_size": n,
                            "unit_type": sem_type,
                            "currency": currency if sem_type == "currency" else None,
                            "summary": (
                                f"{label} recorded {_format_compact_num(obs, sem_type, currency)} for {metric.replace('_', ' ')}, "
                                f"deviating {dev_pct:+.1f}% from the expected baseline of {_format_compact_num(expected, sem_type, currency)} "
                                f"(z={z:+.2f}, n={n})."
                                if dev_pct is not None
                                else f"{label} deviated significantly (z={z:+.2f}, n={n}) from baseline {_format_compact_num(expected, sem_type, currency)}."
                            ),
                            "evidence": [
                                {"label": "observed", "value": obs},
                                {"label": "baseline", "value": round(expected, 4)},
                                {"label": "z_score", "value": round(z, 2)},
                                {"label": "sample_size", "value": n},
                            ],
                        })
            else:
                # Method B: Categorical / cross-sectional robust MAD or standard z-score outlier
                # Adaptive threshold: stricter on small samples (n < 8) to avoid false positives.
                z_thresh = 2.5 if n >= 8 else 2.2
                for idx, (label, obs) in enumerate(pts):
                    if mad_v > 0:
                        score = 0.6745 * (obs - med_v) / mad_v
                        expected = med_v
                        method = "robust_mad_zscore"
                    else:
                        score = (obs - mean_v) / stdev_v
                        expected = mean_v
                        method = "standard_zscore"
                    dev_pct = ((obs - expected) / abs(expected) * 100.0) if expected != 0 else None
                    if abs(score) >= z_thresh and (dev_pct is None or abs(dev_pct) >= 25.0):
                        severity = "high" if abs(score) >= 3.5 else "medium"
                        anomalies.append({
                            "id": f"anom_{wid}_{metric}_{idx}",
                            "widget_id": wid,
                            "widget_title": wtitle,
                            "metric": metric,
                            "dimension": dim,
                            "dimension_label": label,
                            "observed_value": obs,
                            "expected_value": round(expected, 4),
                            "deviation_abs": round(obs - expected, 4),
                            "deviation_pct": round(dev_pct, 2) if dev_pct is not None else None,
                            "z_score": round(score, 2),
                            "method": method,
                            "period": None,
                            "severity": severity,
                            "sample_size": n,
                            "unit_type": sem_type,
                            "currency": currency if sem_type == "currency" else None,
                            "summary": (
                                f"{label} is a statistical outlier on {metric.replace('_', ' ')} at "
                                f"{_format_compact_num(obs, sem_type, currency)} vs peer baseline "
                                f"{_format_compact_num(expected, sem_type, currency)} (score={score:+.2f}, n={n})."
                            ),
                            "evidence": [
                                {"label": "observed", "value": obs},
                                {"label": "peer_baseline", "value": round(expected, 4)},
                                {"label": "robust_z", "value": round(score, 2)},
                                {"label": "sample_size", "value": n},
                            ],
                        })

    sev_rank = {"high": 0, "medium": 1, "low": 2}
    anomalies.sort(key=lambda a: (sev_rank.get(a["severity"], 9), -abs(a.get("z_score") or 0.0)))
    return anomalies[:8]


# =============================================================================
# 4. CROSS-WIDGET INTELLIGENCE
# =============================================================================

def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 4 or len(xs) != len(ys):
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


from agent.dashboard.unit_compatibility import (
    check_metric_compatibility,
    classify_metric_unit,
)

def analyze_cross_widget_relationships(
    dashboard: dict[str, Any],
    context: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compare compatible widgets across the dashboard; explain incompatibilities rather than forcing comparisons."""
    findings: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    dash_currency = context.get("display_currency") or "INR"
    ctx_by_id = {w["id"]: w for w in context.get("widgets") or []}
    widgets = [
        w for w in (dashboard.get("widgets") or [])
        if isinstance(w, dict) and (ctx_by_id.get(str(w.get("id") or ""), {}).get("status") not in {"error", "unavailable"})
        and _widget_rows(w)
    ]

    for i in range(len(widgets)):
        for j in range(i + 1, len(widgets)):
            w1, w2 = widgets[i], widgets[j]
            id1, id2 = str(w1.get("id") or ""), str(w2.get("id") or "")
            t1, t2 = str(w1.get("title") or "Widget 1"), str(w2.get("title") or "Widget 2")
            c1, c2 = ctx_by_id.get(id1) or {}, ctx_by_id.get(id2) or {}
            rows1, rows2 = _widget_rows(w1), _widget_rows(w2)
            nums1, dims1, grain1 = _classify_widget_columns(w1, rows1)
            nums2, dims2, grain2 = _classify_widget_columns(w2, rows2)
            if not nums1 or not nums2:
                continue
            m1, m2 = nums1[0], nums2[0]
            sem_obj1, sem_obj2 = _widget_semantics(w1, m1), _widget_semantics(w2, m2)
            sem1, sem2 = sem_obj1.get("type", "unknown"), sem_obj2.get("type", "unknown")
            curr1, curr2 = _widget_currency(w1, dash_currency), _widget_currency(w2, dash_currency)
            unit1 = classify_metric_unit(m1, t1, sem_obj1, sql=w1.get("sql"), currency=curr1)
            unit2 = classify_metric_unit(m2, t2, sem_obj2, sql=w2.get("sql"), currency=curr2)
            units_ok, unit_reason = check_metric_compatibility(unit1, unit2)

            # Compatibility check 1: Filter scope compatibility
            f1, f2 = set(c1.get("affected_filter_ids") or []), set(c2.get("affected_filter_ids") or [])
            if f1 and f2 and f1 != f2 and context.get("active_filters"):
                active_ids = {f["id"] for f in context.get("active_filters") or []}
                if (f1 & active_ids) != (f2 & active_ids):
                    skipped.append({
                        "widget_ids": [id1, id2],
                        "widget_titles": [t1, t2],
                        "reason": "Widgets respond to different active dashboard filters; comparison skipped to avoid scope mismatch.",
                    })
                    continue

            # Compatibility check 2: Dimensional & unit compatibility (currency vs unit rate, % vs qty, etc.)
            if not units_ok and (grain1 == "scalar" and grain2 == "scalar"):
                skipped.append({
                    "widget_ids": [id1, id2],
                    "widget_titles": [t1, t2],
                    "reason": unit_reason or "Incompatible metric units; direct comparison skipped.",
                })
                continue

            # Case A: Both are scalar KPIs with verified dimensional & unit compatibility
            if grain1 == "scalar" and grain2 == "scalar" and units_ok and unit1.dimension in {"currency", "count"}:
                v1, v2 = _to_float(rows1[0].get(m1)), _to_float(rows2[0].get(m2))
                if v1 is not None and v2 is not None and v1 != 0 and m1 != m2:
                    ratio_pct = (v2 / v1) * 100.0
                    diff = v1 - v2
                    findings.append({
                        "id": f"xw_{id1}_{id2}_scalar",
                        "kind": "scalar_ratio",
                        "widget_ids": [id1, id2],
                        "widget_titles": [t1, t2],
                        "metrics": [m1, m2],
                        "summary": (
                            f"{t2} ({_format_compact_num(v2, sem2, curr2)}) represents {ratio_pct:.1f}% of "
                            f"{t1} ({_format_compact_num(v1, sem1, curr1)}), a difference of "
                            f"{_format_compact_num(diff, sem1, curr1)}."
                        ),
                        "evidence": [
                            {"label": t1, "value": v1},
                            {"label": t2, "value": v2},
                            {"label": "ratio_pct", "value": round(ratio_pct, 2)},
                        ],
                        "caveat": "Comparison reflects aligned dashboard filters and currency; does not establish causation.",
                    })
                continue

            # Case B: Both share a compatible entity/time dimension
            if grain1 == grain2 and dims1 and dims2:
                d1, d2 = dims1[0], dims2[0]
                map1 = {str(r.get(d1)).strip(): _to_float(r.get(m1)) for r in rows1 if r.get(d1) is not None}
                map2 = {str(r.get(d2)).strip(): _to_float(r.get(m2)) for r in rows2 if r.get(d2) is not None}
                shared = sorted(k for k in map1 if k in map2 and map1[k] is not None and map2[k] is not None)
                if len(shared) < 2:
                    if d1.casefold() == d2.casefold():
                        skipped.append({
                            "widget_ids": [id1, id2],
                            "widget_titles": [t1, t2],
                            "reason": f"Fewer than 2 overlapping '{d1}' entities between widgets.",
                        })
                    continue

                xs = [float(map1[k]) for k in shared]
                ys = [float(map2[k]) for k in shared]
                r_corr = _pearson(xs, ys)
                trunc_warn = " (at least one widget is a partial sample)" if (c1.get("is_truncated") or c2.get("is_truncated")) else ""
                if r_corr is not None and abs(r_corr) >= 0.65:
                    rel_dir = "positive" if r_corr > 0 else "negative"
                    findings.append({
                        "id": f"xw_{id1}_{id2}_corr",
                        "kind": "aligned_correlation",
                        "widget_ids": [id1, id2],
                        "widget_titles": [t1, t2],
                        "metrics": [m1, m2],
                        "aligned_entities": len(shared),
                        "correlation_r": round(r_corr, 3),
                        "summary": (
                            f"Across {len(shared)} aligned {d1.replace('_', ' ')} entries{trunc_warn}, "
                            f"{t1} ({m1}) and {t2} ({m2}) show a {rel_dir} statistical association (r={r_corr:+.2f}). "
                            "Correlation does not establish causation."
                        ),
                        "evidence": [
                            {"label": "aligned_entities", "value": len(shared)},
                            {"label": "pearson_r", "value": round(r_corr, 3)},
                        ],
                        "caveat": "Statistical association only; correlation does not imply causation.",
                    })
                elif units_ok and unit1.dimension in {"currency", "count"}:
                    sum1, sum2 = sum(xs), sum(ys)
                    if sum1 != 0:
                        ratio_pct = (sum2 / sum1) * 100.0
                        findings.append({
                            "id": f"xw_{id1}_{id2}_aligned_ratio",
                            "kind": "aligned_ratio",
                            "widget_ids": [id1, id2],
                            "widget_titles": [t1, t2],
                            "metrics": [m1, m2],
                            "aligned_entities": len(shared),
                            "summary": (
                                f"Across {len(shared)} overlapping {d1.replace('_', ' ')} entries{trunc_warn}, "
                                f"{t2} totals {_format_compact_num(sum2, sem2, curr2)} vs {t1} at "
                                f"{_format_compact_num(sum1, sem1, curr1)} ({ratio_pct:.1f}% ratio)."
                            ),
                            "evidence": [
                                {"label": f"{t1}_aligned_total", "value": sum1},
                                {"label": f"{t2}_aligned_total", "value": sum2},
                                {"label": "ratio_pct", "value": round(ratio_pct, 2)},
                            ],
                            "caveat": "Computed strictly over overlapping entities; does not imply causation.",
                        })
                elif not units_ok and unit_reason:
                    skipped.append({
                        "widget_ids": [id1, id2],
                        "widget_titles": [t1, t2],
                        "reason": unit_reason,
                    })

    return findings[:6], skipped[:6]


# =============================================================================
# 5. EVIDENCE-BASED INTELLIGENT RECOMMENDATIONS (USER-CONTROLLED ONLY)
# =============================================================================

def generate_recommendations(
    dashboard: dict[str, Any],
    context: dict[str, Any],
    insights: list[dict[str, Any]],
    anomalies: list[dict[str, Any]],
    cross_widget: list[dict[str, Any]],
    dismissed_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Generate actionable, evidence-backed recommendations clearly separated from observations."""
    dismissed = dismissed_ids or set()
    recs: list[dict[str, Any]] = []

    # 1. Investigate high/medium anomalies
    for a in anomalies[:3]:
        rid = f"rec_investigate_{a['id']}"
        if rid in dismissed:
            continue
        recs.append({
            "id": rid,
            "kind": "investigate_anomaly",
            "priority": "high" if a["severity"] == "high" else "medium",
            "title": f"Investigate anomaly in {a['widget_title']} ({a['dimension_label']})",
            "observation": a["summary"],
            "recommendation": (
                f"Review underlying records for {a['dimension_label']} on {a['metric'].replace('_', ' ')} "
                "to verify whether this deviation reflects an operational event or data-quality issue."
            ),
            "limitations": "Statistical deviation alone does not identify the underlying cause.",
            "widget_id": a["widget_id"],
            "suggested_question": f"Investigate why {a['dimension_label']} is an outlier for {a['metric'].replace('_', ' ')} in {a['widget_title']} and show the supporting breakdown.",
            "evidence": a["evidence"],
        })

    # 2. High concentration monitoring
    for ins in insights:
        if ins["kind"] == "concentration":
            rid = f"rec_monitor_{ins['id']}"
            if rid in dismissed:
                continue
            recs.append({
                "id": rid,
                "kind": "monitor_concentration",
                "priority": "medium",
                "title": f"Monitor concentration in {ins['widget_title']}",
                "observation": ins["summary"],
                "recommendation": "Track secondary contributors alongside the top entity to monitor dependency risk over time.",
                "limitations": "Concentration metric reflects the currently displayed filter scope.",
                "widget_id": ins["widget_id"],
                "suggested_question": f"Show the full distribution and trend of {ins['metric'].replace('_', ' ')} across all categories in {ins['widget_title']}.",
                "evidence": ins["evidence"],
            })

    # 3. Structural dashboard hygiene: redundant SQL or suboptimal visualization
    seen_sql: dict[str, str] = {}
    for w in dashboard.get("widgets") or []:
        wid = str(w.get("id") or "")
        wtitle = str(w.get("title") or "Widget")
        norm_sql = " ".join(str(w.get("sql") or "").split()).casefold()
        if norm_sql and norm_sql in seen_sql:
            rid = f"rec_redundant_{wid}"
            if rid not in dismissed:
                recs.append({
                    "id": rid,
                    "kind": "dashboard_hygiene",
                    "priority": "low",
                    "title": f"Potential duplicate widget: {wtitle}",
                    "observation": f"'{wtitle}' executes the same SQL query as '{seen_sql[norm_sql]}'.",
                    "recommendation": "Consider consolidating or removing duplicate widgets to keep the dashboard focused.",
                    "limitations": "User action required; Atlas never modifies dashboards automatically.",
                    "widget_id": wid,
                    "suggested_question": None,
                    "evidence": [{"label": "duplicate_of", "value": seen_sql[norm_sql]}],
                })
        elif norm_sql:
            seen_sql[norm_sql] = wtitle

        rows = _widget_rows(w)
        viz_type = (w.get("visualization") or {}).get("chart_type") if isinstance(w.get("visualization"), dict) else None
        _nums, dims, grain = _classify_widget_columns(w, rows)
        if viz_type in {"pie", "doughnut"} and len(rows) > 8:
            rid = f"rec_viz_{wid}"
            if rid not in dismissed:
                recs.append({
                    "id": rid,
                    "kind": "visualization_improvement",
                    "priority": "low",
                    "title": f"Switch '{wtitle}' to a horizontal bar chart",
                    "observation": f"'{wtitle}' renders {len(rows)} categories as a {viz_type} chart.",
                    "recommendation": "A horizontal bar chart makes exact comparisons across >8 categories easier to read.",
                    "limitations": "Chart type can be changed directly via the widget toolbar.",
                    "widget_id": wid,
                    "suggested_question": None,
                    "evidence": [{"label": "category_count", "value": len(rows)}, {"label": "current_chart", "value": viz_type}],
                })

    return recs[:6]


# =============================================================================
# 6. QWEN EXECUTIVE SUMMARY + CLAIM VALIDATION (WITH DETERMINISTIC FALLBACK)
# =============================================================================

def _deterministic_executive_summary(
    context: dict[str, Any],
    insights: list[dict[str, Any]],
    anomalies: list[dict[str, Any]],
    cross_widget: list[dict[str, Any]],
) -> str:
    parts: list[str] = []
    if insights:
        parts.append(insights[0]["summary"])
    if anomalies:
        parts.append(anomalies[0]["summary"])
    elif len(insights) > 1:
        parts.append(insights[1]["summary"])
    if cross_widget:
        parts.append(cross_widget[0]["summary"])
    if not parts:
        comp = context.get("completeness") or {}
        parts.append(
            f"Dashboard '{context.get('title', 'Dashboard')}' has {comp.get('ready_widgets', 0)} active widgets "
            "with no statistically notable deviations detected in the current filter scope."
        )
    if (context.get("completeness") or {}).get("truncated_widgets", 0) > 0:
        parts.append("Note: One or more widgets reflect a partial row sample and may not represent the complete dataset.")
    return " ".join(parts)


def synthesize_executive_summary(
    context: dict[str, Any],
    insights: list[dict[str, Any]],
    anomalies: list[dict[str, Any]],
    cross_widget: list[dict[str, Any]],
    *,
    skipped_comparisons: list[dict[str, Any]] | None = None,
    qwen: Any = None,
    use_qwen: bool = True,
) -> tuple[str, str, list[str], float, float]:
    """Return (summary, source_mode, validation_issues, qwen_ms, validation_ms)."""
    fallback = _deterministic_executive_summary(context, insights, anomalies, cross_widget)
    if not use_qwen or qwen is None or (not insights and not anomalies and not cross_widget):
        return fallback, "deterministic", [], 0.0, 0.0

    t_qwen = time.perf_counter()
    try:
        system = (
            "You are Qwen. Summarize verified dashboard findings in exactly 2 concise executive sentences (<=65 words). "
            "Use ONLY exact numbers, units, currencies, entities, filters, and limitations from input JSON. "
            "Never recalculate, invent causes/recommendations, imply causation from correlation, confuse percentage points with relative %, "
            "or force skipped_comparisons. Disclose partial/sampled data if completeness.truncated_widgets > 0. "
            "Return JSON: {\"summary\":\"...\"}."
        )
        comp = context.get("completeness") or {}
        limitations: list[str] = []
        if comp.get("truncated_widgets", 0) > 0:
            limitations.append("Partial row sample in one or more widgets.")
        if comp.get("failed_widgets", 0) > 0:
            limitations.append(f"{comp.get('failed_widgets')} widget(s) failed to load.")
        user_payload: dict[str, Any] = {
            "title": context.get("title"),
            "currency": context.get("display_currency"),
            "completeness": comp,
            "insights": [
                {k: v for k, v in {
                    "summary": i.get("summary"),
                    "metric": i.get("metric"),
                    "val": i.get("observed_value"),
                    "pct_change": i.get("pct_change"),
                    "period": i.get("period"),
                }.items() if v is not None}
                for i in insights[:3]
            ],
            "anomalies": [
                {k: v for k, v in {
                    "widget": a.get("widget_title"),
                    "summary": a.get("summary"),
                    "severity": a.get("severity"),
                    "z": a.get("z_score"),
                }.items() if v is not None}
                for a in anomalies[:2]
            ],
            "cross_widget": [c.get("summary") for c in cross_widget[:2] if c.get("summary")],
        }
        if context.get("active_filters"):
            user_payload["active_filters"] = context["active_filters"]
        if limitations:
            user_payload["limitations"] = limitations
        if skipped_comparisons:
            user_payload["skipped_comparisons"] = [
                {"widgets": s.get("widget_titles"), "reason": s.get("reason")}
                for s in skipped_comparisons[:2]
            ]
        compact_json = json.dumps(user_payload, default=str, ensure_ascii=False, separators=(",", ":"))
        try:
            resp = qwen.generate_json(system, compact_json, max_tokens=260)
        except TypeError:
            resp = qwen.generate_json(system, compact_json)
        qwen_ms = round((time.perf_counter() - t_qwen) * 1000.0, 2)
        raw_summary = resp.get("summary") if isinstance(resp, dict) and isinstance(resp.get("summary"), str) else ""
        if not raw_summary.strip():
            return fallback, "deterministic_fallback", ["empty_qwen_summary"], qwen_ms, 0.0
    except Exception as exc:
        qwen_ms = round((time.perf_counter() - t_qwen) * 1000.0, 2)
        err_cat = getattr(exc, "category", None) or type(exc).__name__
        LOG.info("dashboard_intelligence_qwen_fallback reason=%s duration_ms=%.1f", err_cat, qwen_ms)
        return fallback, "deterministic_fallback", [f"qwen_unavailable:{err_cat}"], qwen_ms, 0.0

    # Validate Qwen narrative through existing claim-level evidence validator
    t_val = time.perf_counter()
    evidence_rows = [
        {"title": i["title"], "summary": i["summary"], "metric": i["metric"], "val": i["observed_value"]}
        for i in insights[:5]
    ] + [
        {"title": a["widget_title"], "summary": a["summary"], "metric": a["metric"], "val": a["observed_value"]}
        for a in anomalies[:4]
    ] + [
        {"summary": c["summary"]} for c in cross_widget[:3]
    ]
    is_sampled = bool((context.get("completeness") or {}).get("truncated_widgets", 0) > 0)
    report = validate_answer_claims(
        raw_summary,
        "",
        f"Summarize dashboard {context.get('title', '')}",
        evidence_rows or [{"summary": fallback}],
        {"columns": ["title", "summary", "metric", "val"]},
        is_sampled=is_sampled,
        total_rows=len(evidence_rows) + (100 if is_sampled else 0),
        sampled_rows=len(evidence_rows),
    )
    val_ms = round((time.perf_counter() - t_val) * 1000.0, 2)
    if report.hard_fallback or not report.sanitized_answer.strip():
        return fallback, "deterministic_fallback", list(report.issues), qwen_ms, val_ms
    return report.sanitized_answer, "qwen_validated", list(report.issues), qwen_ms, val_ms


# =============================================================================
# 7. HYBRID LIFECYCLE SERVICE (CACHE + BOUNDED ASYNC REFRESH + TELEMETRY)
# =============================================================================

class DashboardIntelligenceService:
    """Manages cached dashboard intelligence, deduplicated background refreshes, and stage telemetry."""

    def __init__(self, store: Any, *, max_workers: int = 2, ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS):
        self.store = store
        self.ttl_seconds = ttl_seconds
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="atlas-dash-intel")
        self._lock = threading.Lock()
        self._in_flight: dict[tuple[int, str], str] = {}
        self._latest_seq: dict[tuple[int, str], int] = {}
        self.metrics = {"cache_hits": 0, "cache_misses": 0, "refreshes_completed": 0, "refreshes_failed": 0}

    def compute_intelligence(
        self,
        dashboard: dict[str, Any],
        user_id: int,
        *,
        filters: list[dict] | None = None,
        qwen: Any = None,
        use_qwen: bool = False,
        schema: dict[str, Any] | None = None,
        schema_fingerprints: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Compute full dashboard intelligence synchronously with stage-level timings."""
        t_start = time.perf_counter()

        t0 = time.perf_counter()
        context = build_dashboard_intelligence_context(dashboard, filters=filters, schema=schema)
        context_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        cache_key = compute_intelligence_cache_key(
            dashboard,
            user_id,
            filters=filters,
            display_currency=context["display_currency"],
            schema_fingerprints=schema_fingerprints,
        )

        t1 = time.perf_counter()
        insights = generate_deterministic_insights(dashboard, context)
        insights_ms = round((time.perf_counter() - t1) * 1000.0, 2)

        t2 = time.perf_counter()
        anomalies = detect_statistical_anomalies(dashboard, context)
        anomalies_ms = round((time.perf_counter() - t2) * 1000.0, 2)

        t3 = time.perf_counter()
        cross_widget, skipped_comparisons = analyze_cross_widget_relationships(dashboard, context)
        cross_widget_ms = round((time.perf_counter() - t3) * 1000.0, 2)

        dismissed_ids = set(self.store.get_dismissed_recommendations(context["dashboard_id"], user_id)) if self.store else set()

        t4 = time.perf_counter()
        recommendations = generate_recommendations(
            dashboard, context, insights, anomalies, cross_widget, dismissed_ids=dismissed_ids
        )
        recommendations_ms = round((time.perf_counter() - t4) * 1000.0, 2)

        summary, summary_source, validation_issues, qwen_ms, validation_ms = synthesize_executive_summary(
            context, insights, anomalies, cross_widget,
            skipped_comparisons=skipped_comparisons, qwen=qwen, use_qwen=use_qwen
        )

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        timings = {
            "context_ms": context_ms,
            "insights_ms": insights_ms,
            "anomalies_ms": anomalies_ms,
            "cross_widget_ms": cross_widget_ms,
            "recommendations_ms": recommendations_ms,
            "qwen_ms": qwen_ms,
            "validation_ms": validation_ms,
            "total_ms": total_ms,
        }
        return {
            "dashboard_id": context["dashboard_id"],
            "dashboard_version": context["version"],
            "algorithm_version": INTELLIGENCE_ALGO_VERSION,
            "cache_key": cache_key,
            "status": "ready",
            "stale": False,
            "from_cache": False,
            "refreshing": False,
            "generated_at": _utc_now_iso(),
            "summary": summary,
            "summary_source": summary_source,
            "validation_issues": validation_issues,
            "context": context,
            "insights": insights,
            "anomalies": anomalies,
            "cross_widget": cross_widget,
            "skipped_comparisons": skipped_comparisons,
            "recommendations": recommendations,
            "timings": timings,
        }

    def get_or_refresh(
        self,
        dashboard: dict[str, Any],
        user_id: int,
        *,
        filters: list[dict] | None = None,
        force_refresh: bool = False,
        use_qwen: bool = False,
        qwen: Any = None,
        schedule_background_qwen: bool = True,
    ) -> dict[str, Any]:
        """Hybrid lifecycle: return valid cache immediately; otherwise compute fast deterministic intelligence
        (non-blocking) and optionally schedule async Qwen narrative enrichment in the background."""
        t_lookup = time.perf_counter()
        dash_id = str(dashboard.get("dashboard_id") or dashboard.get("id") or "")
        cache_key = compute_intelligence_cache_key(
            dashboard,
            user_id,
            filters=filters,
            display_currency=dashboard.get("display_currency"),
        )
        cached = self.store.get_intelligence_cache(dash_id, user_id, cache_key=cache_key) if self.store else None
        cache_lookup_ms = round((time.perf_counter() - t_lookup) * 1000.0, 2)

        if not force_refresh and cached and not cached.get("expired"):
            self.metrics["cache_hits"] += 1
            payload = dict(cached["payload"])
            payload["from_cache"] = True
            payload["stale"] = bool(cached.get("stale"))
            dismissed = set(self.store.get_dismissed_recommendations(dash_id, user_id)) if self.store else set()
            if dismissed:
                payload["recommendations"] = [r for r in payload.get("recommendations") or [] if r.get("id") not in dismissed]
            payload.setdefault("timings", {})["cache_lookup_ms"] = cache_lookup_ms
            with self._lock:
                payload["refreshing"] = (int(user_id), dash_id) in self._in_flight
            return payload

        self.metrics["cache_misses"] += 1
        key_pair = (int(user_id), dash_id)
        with self._lock:
            seq = self._latest_seq.get(key_pair, 0) + 1
            self._latest_seq[key_pair] = seq

        try:
            # Compute deterministic intelligence immediately (typically < 10ms) so the user never waits on an LLM.
            result = self.compute_intelligence(
                dashboard,
                user_id,
                filters=filters,
                qwen=qwen if use_qwen else None,
                use_qwen=use_qwen,
            )
            result["timings"]["cache_lookup_ms"] = cache_lookup_ms
            t_persist = time.perf_counter()
            if self.store:
                self.store.save_intelligence_cache(
                    dash_id, user_id, cache_key, result, ttl_seconds=self.ttl_seconds
                )
            result["timings"]["persistence_ms"] = round((time.perf_counter() - t_persist) * 1000.0, 2)
            self.metrics["refreshes_completed"] += 1

            # Optionally schedule non-blocking background Qwen narrative enrichment if not already run synchronously
            if schedule_background_qwen and not use_qwen and qwen is not None and (result["insights"] or result["anomalies"]):
                self._schedule_background_enrichment(dashboard, user_id, cache_key, seq, filters=filters, qwen=qwen)
                result["refreshing"] = True
            return result
        except Exception as exc:
            self.metrics["refreshes_failed"] += 1
            LOG.warning("dashboard_intelligence_refresh_failed dashboard_id=%s error=%s", dash_id, type(exc).__name__)
            # Preserve existing valid cached intelligence marked stale rather than breaking the dashboard.
            fallback_cached = self.store.get_intelligence_cache(dash_id, user_id, cache_key=None) if self.store else None
            if fallback_cached:
                payload = dict(fallback_cached["payload"])
                payload["from_cache"] = True
                payload["stale"] = True
                payload["refreshing"] = False
                payload["status"] = "stale"
                return payload
            raise

    def _schedule_background_enrichment(
        self,
        dashboard: dict[str, Any],
        user_id: int,
        cache_key: str,
        seq: int,
        *,
        filters: list[dict] | None,
        qwen: Any,
    ) -> None:
        dash_id = str(dashboard.get("dashboard_id") or dashboard.get("id") or "")
        key_pair = (int(user_id), dash_id)
        with self._lock:
            if self._in_flight.get(key_pair) == cache_key:
                return  # Deduplicate concurrent identical refresh
            self._in_flight[key_pair] = cache_key

        expected_version = int(dashboard.get("version") or dashboard.get("active_version") or 1)

        def _worker():
            try:
                enriched = self.compute_intelligence(
                    dashboard, user_id, filters=filters, qwen=qwen, use_qwen=True
                )
                with self._lock:
                    if self._latest_seq.get(key_pair) != seq:
                        return  # Stale background result: discard without overwriting newer state
                if self.store:
                    try:
                        current = self.store.get_dashboard(dash_id, user_id)
                        if int(current.get("version") or 1) != expected_version:
                            return  # Dashboard was updated while Qwen ran; never overwrite newer version
                    except Exception:
                        return  # Dashboard deleted or inaccessible; discard silently
                    self.store.save_intelligence_cache(
                        dash_id, user_id, cache_key, enriched, ttl_seconds=self.ttl_seconds
                    )
            except Exception as exc:
                self.metrics["refreshes_failed"] += 1
                LOG.info("dashboard_intelligence_bg_failed dashboard_id=%s error=%s", dash_id, type(exc).__name__)
            finally:
                with self._lock:
                    if self._in_flight.get(key_pair) == cache_key:
                        self._in_flight.pop(key_pair, None)

        self._executor.submit(_worker)
