"""Dynamic, schema-driven BI dashboard planner and specification validator.

Runs ONLY when explicit dashboard creation or modification intent is detected.
Contains zero hardcoded dataset/table/column/metric assumptions or fixed widget counts.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from agent.dashboard.profiler import compact_profile_for_llm, is_sensitive_column
from chart_contract import SUPPORTED_CHART_TYPES
from config import ATLAS_DASHBOARD_MAX_WIDGETS

LOG = logging.getLogger("atlas.dashboard.planner")


class WidgetLayoutSpec(BaseModel):
    x: int = 0
    y: int = 0
    w: int = 6
    h: int = 4


class DashboardFilterSpec(BaseModel):
    id: str
    label: str
    table: str
    column: str
    filter_type: Literal["date_range", "category"] = "category"
    options: list[str] = Field(default_factory=list)
    value: Any = None


class DashboardWidgetPlan(BaseModel):
    id: str
    widget_type: Literal["kpi", "chart", "table"] = "chart"
    title: str
    description: str = ""
    question: str
    preferred_chart_type: str | None = None
    tables_used: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    measures: list[str] = Field(default_factory=list)
    date_column: str | None = None
    aggregation_grain: str | None = None
    supports_comparison: bool = False
    drilldown_dimension: str | None = None
    layer: Literal["overview", "analysis", "details"] | None = None
    priority: int = 2
    layout: WidgetLayoutSpec = Field(default_factory=WidgetLayoutSpec)


class DashboardPlanSpec(BaseModel):
    title: str
    description: str = ""
    purpose: str = ""
    audience: str = ""
    source_id: str
    filters: list[DashboardFilterSpec] = Field(default_factory=list)
    widgets: list[DashboardWidgetPlan] = Field(default_factory=list)


def build_minimized_schema_for_dashboard(
    source_schema: dict[str, Any],
    relevant_tables: list[str],
) -> dict[str, Any]:
    """Build a minimized schema subset containing ONLY relevant tables, columns, and verified relationships."""
    all_tables = source_schema.get("tables") or {}
    keep = set(relevant_tables) if relevant_tables else set(all_tables.keys())
    minimized_tables: dict[str, Any] = {}
    for t_name in keep:
        if t_name not in all_tables:
            continue
        t_meta = all_tables[t_name] or {}
        cols_out: dict[str, Any] = {}
        for c_name, c_meta in (t_meta.get("columns") or {}).items():
            if isinstance(c_meta, dict):
                col_entry = {
                    "type": str(c_meta.get("type", "")),
                    "pk": bool(c_meta.get("pk", c_meta.get("primary_key", False))),
                    "nullable": c_meta.get("nullable", True),
                }
                if c_meta.get("description"):
                    col_entry["description"] = str(c_meta["description"])[:160]
                cols_out[str(c_name)] = col_entry
            else:
                cols_out[str(c_name)] = {"type": str(c_meta or "")}
        table_entry: dict[str, Any] = {"columns": cols_out}
        if t_meta.get("description"):
            table_entry["description"] = str(t_meta["description"])[:200]
        minimized_tables[t_name] = table_entry

    rels_out = [
        rel for rel in (source_schema.get("relationships") or [])
        if isinstance(rel, dict)
        and rel.get("verified") is not False
        and rel.get("from_table") in minimized_tables
        and rel.get("to_table") in minimized_tables
    ]
    return {
        "dialect": source_schema.get("dialect", "sqlite"),
        "database_name": source_schema.get("database_name"),
        "label": source_schema.get("label"),
        "tables": minimized_tables,
        "relationships": rels_out,
    }


def _humanize_identifier(name: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    text = re.sub(r"[_\-]+", " ", text).strip()
    return text.title() if text else str(name)


def _normalize_layout(widgets: list[DashboardWidgetPlan]) -> list[DashboardWidgetPlan]:
    """Assign clean, non-overlapping 12-column grid positions while honoring valid widths."""
    kpis = [w for w in widgets if w.widget_type == "kpi"]
    others = [w for w in widgets if w.widget_type != "kpi"]
    ordered = kpis + others

    cursor_x = 0
    cursor_y = 0
    row_height = 0
    kpi_width = 12 if len(kpis) == 1 else (6 if len(kpis) == 2 else (4 if len(kpis) == 3 else 3))

    for w in ordered:
        if w.widget_type == "kpi":
            width = kpi_width
            height = 2
        elif w.widget_type == "table":
            width = w.layout.w if w.layout.w in {6, 8, 12} else 12
            height = 5
        else:
            width = w.layout.w if w.layout.w in {4, 6, 8, 12} else 6
            height = 4
        if cursor_x + width > 12:
            cursor_x = 0
            cursor_y += row_height
            row_height = 0
        w.layout = WidgetLayoutSpec(x=cursor_x, y=cursor_y, w=width, h=height)
        cursor_x += width
        row_height = max(row_height, height)
        if cursor_x >= 12:
            cursor_x = 0
            cursor_y += row_height
            row_height = 0
    return ordered


def validate_dashboard_spec(
    raw_spec: dict[str, Any],
    source_id: str,
    source_schema: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> DashboardPlanSpec:
    """Validate and sanitize a proposed dashboard specification against physical schema."""
    if not isinstance(raw_spec, dict):
        raise ValueError("Dashboard specification must be a JSON object.")

    tables = source_schema.get("tables") or {}
    table_lookup = {str(t).casefold(): str(t) for t in tables}

    def resolve_table(t_name: str | None) -> str | None:
        if not t_name:
            return None
        return table_lookup.get(str(t_name).casefold())

    def column_exists(t_name: str, col_name: str) -> str | None:
        cols = (tables.get(t_name) or {}).get("columns") or {}
        for actual in cols:
            if str(actual).casefold() == str(col_name).casefold():
                return str(actual)
        return None

    # Validate filters against actual non-sensitive columns.
    valid_filters: list[DashboardFilterSpec] = []
    seen_filter_cols: set[tuple[str, str]] = set()
    for idx, f in enumerate(raw_spec.get("filters") or []):
        if not isinstance(f, dict):
            continue
        t_resolved = resolve_table(f.get("table"))
        if not t_resolved:
            continue
        c_resolved = column_exists(t_resolved, str(f.get("column") or ""))
        if not c_resolved or is_sensitive_column(c_resolved):
            continue
        key = (t_resolved, c_resolved)
        if key in seen_filter_cols:
            continue
        seen_filter_cols.add(key)
        f_type = "date_range" if str(f.get("filter_type") or "").lower() in {"date", "date_range", "temporal"} else "category"
        options: list[str] = []
        if profile and f_type == "category":
            c_prof = (((profile.get("tables") or {}).get(t_resolved) or {}).get("columns") or {}).get(c_resolved) or {}
            options = [str(v["value"]) for v in (c_prof.get("top_values") or [])[:12] if isinstance(v, dict) and v.get("value") is not None]
        if not options and isinstance(f.get("options"), list):
            options = [str(o)[:80] for o in f["options"][:12] if o is not None]
        valid_filters.append(
            DashboardFilterSpec(
                id=str(f.get("id") or f"filter_{idx + 1}")[:48],
                label=str(f.get("label") or _humanize_identifier(c_resolved))[:80],
                table=t_resolved,
                column=c_resolved,
                filter_type=f_type,
                options=options,
            )
        )
        if len(valid_filters) >= 5:
            break

    # Validate widgets dynamically (no fixed count enforced; capped by ATLAS_DASHBOARD_MAX_WIDGETS).
    valid_widgets: list[DashboardWidgetPlan] = []
    seen_ids: set[str] = set()
    for idx, w in enumerate(raw_spec.get("widgets") or []):
        if not isinstance(w, dict):
            continue
        question = str(w.get("question") or "").strip()
        if not question:
            continue
        w_type = str(w.get("widget_type") or "chart").strip().lower()
        if w_type not in {"kpi", "chart", "table"}:
            w_type = "chart"
        chart_type = str(w.get("preferred_chart_type") or w.get("chart_type") or "").strip().lower() or None
        if chart_type == "donut":
            chart_type = "doughnut"
        if chart_type and chart_type not in SUPPORTED_CHART_TYPES:
            chart_type = None

        tables_used = []
        for t in (w.get("tables_used") or []):
            rt = resolve_table(str(t))
            if rt and rt not in tables_used:
                tables_used.append(rt)

        wid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(w.get("id") or f"widget_{idx + 1}"))[:48] or f"widget_{idx + 1}"
        if wid in seen_ids:
            wid = f"{wid}_{idx + 1}"
        seen_ids.add(wid)

        raw_layout = w.get("layout") if isinstance(w.get("layout"), dict) else {}
        layout = WidgetLayoutSpec(
            x=int(raw_layout.get("x", 0) or 0),
            y=int(raw_layout.get("y", 0) or 0),
            w=int(raw_layout.get("w", 3 if w_type == "kpi" else (12 if w_type == "table" else 6)) or 6),
            h=int(raw_layout.get("h", 2 if w_type == "kpi" else (5 if w_type == "table" else 4)) or 4),
        )
        raw_layer = str(w.get("layer") or "").strip().lower()
        layer = raw_layer if raw_layer in {"overview", "analysis", "details"} else (
            "overview" if w_type == "kpi" else ("details" if w_type == "table" else "analysis")
        )
        priority = int(w.get("priority") or (1 if w_type == "kpi" and idx == 0 else 2))
        priority = max(1, min(3, priority))
        valid_widgets.append(
            DashboardWidgetPlan(
                id=wid,
                widget_type=w_type,
                title=str(w.get("title") or f"Widget {idx + 1}")[:120],
                description=str(w.get("description") or "")[:300],
                question=question[:500],
                preferred_chart_type=chart_type if w_type == "chart" else None,
                tables_used=tables_used,
                dimensions=[str(d) for d in (w.get("dimensions") or []) if str(d).strip()][:6],
                measures=[str(m) for m in (w.get("measures") or []) if str(m).strip()][:6],
                date_column=str(w["date_column"]) if w.get("date_column") else None,
                aggregation_grain=str(w["aggregation_grain"]) if w.get("aggregation_grain") else None,
                supports_comparison=bool(w.get("supports_comparison", False)),
                drilldown_dimension=str(w["drilldown_dimension"]) if w.get("drilldown_dimension") else None,
                layer=layer,
                priority=priority,
                layout=layout,
            )
        )
        if len(valid_widgets) >= ATLAS_DASHBOARD_MAX_WIDGETS:
            break

    if not valid_widgets:
        raise ValueError("Dashboard plan produced no valid widgets backed by the connected schema.")

    normalized_widgets = _normalize_layout(valid_widgets)
    return DashboardPlanSpec(
        title=str(raw_spec.get("title") or "Analytics Dashboard")[:120],
        description=str(raw_spec.get("description") or "")[:400],
        purpose=str(raw_spec.get("purpose") or raw_spec.get("description") or "")[:240],
        audience=str(raw_spec.get("audience") or "")[:80],
        source_id=str(source_id),
        filters=valid_filters,
        widgets=normalized_widgets,
    )


def build_fallback_plan_from_profile(
    question: str,
    source_id: str,
    source_schema: dict[str, Any],
    profile: dict[str, Any],
) -> DashboardPlanSpec:
    """Schema- and profile-driven dynamic fallback plan when LLM planner output is unavailable.

    Contains zero hardcoded table/column/metric names; adapts strictly to the
    discovered numeric, temporal, and categorical columns in the profiled tables.
    """
    tables_prof = profile.get("tables") or {}
    populated = [
        (t_name, t_prof)
        for t_name, t_prof in tables_prof.items()
        if isinstance(t_prof, dict) and (t_prof.get("row_count") or 0) > 0
    ]
    if not populated:
        raise ValueError("No populated tables available to build a dashboard.")

    # Pick the richest fact-like table (numeric measures + temporal columns + rows).
    def richness(item):
        _, tp = item
        cols = (tp.get("columns") or {}).values()
        n_num = sum(1 for c in cols if isinstance(c, dict) and c.get("role") == "numeric_measure")
        n_tmp = sum(1 for c in cols if isinstance(c, dict) and c.get("role") == "temporal" and c.get("time_series_suitable"))
        n_cat = sum(1 for c in cols if isinstance(c, dict) and c.get("role") == "categorical" and not c.get("sensitive"))
        return (n_num > 0, n_tmp > 0, n_num + n_cat, tp.get("row_count") or 0)

    populated.sort(key=richness, reverse=True)
    primary_table, primary_prof = populated[0]
    cols = primary_prof.get("columns") or {}

    measures = [
        c for c, m in cols.items()
        if isinstance(m, dict) and m.get("role") == "numeric_measure" and not m.get("sensitive")
    ]
    dates = [
        c for c, m in cols.items()
        if isinstance(m, dict) and m.get("role") == "temporal" and m.get("time_series_suitable")
    ]
    categories = [
        c for c, m in cols.items()
        if isinstance(m, dict)
        and m.get("role") in {"categorical", "boolean"}
        and not m.get("sensitive")
        and 2 <= int(m.get("distinct_count") or 0) <= 30
    ]

    widgets: list[dict[str, Any]] = []
    filters: list[dict[str, Any]] = []

    # KPI widgets: total record count + up to 2 primary discovered numeric measures.
    widgets.append({
        "id": "kpi_total_records",
        "widget_type": "kpi",
        "title": f"Total {_humanize_identifier(primary_table)}",
        "question": f"What is the total count of records in {primary_table}?",
        "tables_used": [primary_table],
        "measures": ["count"],
    })
    for m_col in measures[:2]:
        widgets.append({
            "id": f"kpi_sum_{m_col}",
            "widget_type": "kpi",
            "title": f"Total {_humanize_identifier(m_col)}",
            "question": f"What is the total sum of {m_col} in {primary_table}?",
            "tables_used": [primary_table],
            "measures": [m_col],
        })

    # Temporal trend chart if a suitable date column exists.
    if dates:
        d_col = dates[0]
        filters.append({
            "id": f"filter_date_{d_col}",
            "label": _humanize_identifier(d_col),
            "table": primary_table,
            "column": d_col,
            "filter_type": "date_range",
        })
        if measures:
            widgets.append({
                "id": f"trend_{measures[0]}_by_{d_col}",
                "widget_type": "chart",
                "title": f"{_humanize_identifier(measures[0])} Over Time",
                "question": f"Show total {measures[0]} grouped by month using {d_col} in {primary_table}, ordered chronologically.",
                "preferred_chart_type": "line",
                "tables_used": [primary_table],
                "dimensions": [d_col],
                "measures": [measures[0]],
                "date_column": d_col,
                "aggregation_grain": "month",
            })
        else:
            widgets.append({
                "id": f"trend_count_by_{d_col}",
                "widget_type": "chart",
                "title": f"{_humanize_identifier(primary_table)} Volume Over Time",
                "question": f"Show count of records in {primary_table} grouped by month using {d_col}, ordered chronologically.",
                "preferred_chart_type": "line",
                "tables_used": [primary_table],
                "dimensions": [d_col],
                "date_column": d_col,
                "aggregation_grain": "month",
            })

    # Categorical breakdown charts.
    for idx, c_col in enumerate(categories[:2]):
        filters.append({
            "id": f"filter_cat_{c_col}",
            "label": _humanize_identifier(c_col),
            "table": primary_table,
            "column": c_col,
            "filter_type": "category",
        })
        m_col = measures[idx % len(measures)] if measures else None
        if m_col:
            widgets.append({
                "id": f"breakdown_{m_col}_by_{c_col}",
                "widget_type": "chart",
                "title": f"{_humanize_identifier(m_col)} by {_humanize_identifier(c_col)}",
                "question": f"Show top 10 {_humanize_identifier(c_col)} by total {m_col} from {primary_table}, ordered descending.",
                "preferred_chart_type": "bar" if idx == 0 else "doughnut",
                "tables_used": [primary_table],
                "dimensions": [c_col],
                "measures": [m_col],
                "drilldown_dimension": c_col,
            })
        else:
            widgets.append({
                "id": f"breakdown_count_by_{c_col}",
                "widget_type": "chart",
                "title": f"Distribution by {_humanize_identifier(c_col)}",
                "question": f"Show count of records grouped by {c_col} in {primary_table}, ordered descending.",
                "preferred_chart_type": "bar",
                "tables_used": [primary_table],
                "dimensions": [c_col],
                "drilldown_dimension": c_col,
            })

    # Summary table widget.
    if categories and measures:
        widgets.append({
            "id": f"summary_table_{categories[0]}",
            "widget_type": "table",
            "title": f"{_humanize_identifier(categories[0])} Performance Summary",
            "question": (
                f"Show a summary table grouped by {categories[0]} from {primary_table} with record count "
                f"and total {measures[0]} (and average {measures[0]}), ordered by total {measures[0]} descending."
            ),
            "tables_used": [primary_table],
            "dimensions": [categories[0]],
            "measures": [measures[0]],
            "drilldown_dimension": categories[0],
        })

    label = source_schema.get("label") or source_schema.get("database_name") or _humanize_identifier(primary_table)
    return validate_dashboard_spec(
        {
            "title": f"{label} Dashboard",
            "description": f"Dynamically generated dashboard based on discovered tables and metrics for: {question[:140]}",
            "filters": filters,
            "widgets": widgets,
        },
        source_id,
        source_schema,
        profile,
    )


class DashboardPlanner:
    """Plans dynamic BI dashboards using minimized schema + profiling evidence."""

    def __init__(self, provider=None):
        self.provider = provider

    def plan_create(
        self,
        question: str,
        source_id: str,
        source_schema: dict[str, Any],
        profile: dict[str, Any],
        inspection: dict[str, Any] | None = None,
    ) -> DashboardPlanSpec:
        """Produce a validated dynamic DashboardPlanSpec adapted to the user's request & live data."""
        relevant_tables = list((profile.get("tables") or {}).keys())
        minimized_schema = build_minimized_schema_for_dashboard(source_schema, relevant_tables)
        compact_prof = compact_profile_for_llm(profile)

        if self.provider is None:
            return build_fallback_plan_from_profile(question, source_id, source_schema, profile)

        system = (
            "You are a BI Dashboard Planner. Design a dynamic, schema-grounded dashboard for the user's request. "
            "Use ONLY tables, columns, and verified relationships present in `schema` and `profile`. "
            "Never invent columns, formulas, metrics, or joins not supported by the data. "
            "Adapt the number and types of widgets naturally to what the data supports (typically 3 to 8 widgets, "
            "never exceeding the max_widgets limit). ALWAYS use widget_type='kpi' for single scalar totals/counts/averages "
            "(never put a single scalar aggregate into a chart). Use charts (bar, horizontal_bar, grouped_bar, stacked_bar, "
            "line, multi_line, area, stacked_area, pie, doughnut, scatter) ONLY for multi-row dimensional or time-series breakdowns, "
            "and a summary table when helpful. "
            "Every widget `question` must be a clear, self-contained analytical question suitable for SQL generation "
            "with database-side aggregation (no raw customer dumps). "
            "Avoid join fanout: never combine measures from two unrelated 1:N child tables in one flat query. "
            "Return JSON strictly matching: "
            "{title, description, filters: [{id, label, table, column, filter_type('date_range'|'category')}], "
            "widgets: [{id, widget_type('kpi'|'chart'|'table'), title, description, question, "
            "preferred_chart_type, tables_used, dimensions, measures, date_column, aggregation_grain, "
            "supports_comparison, drilldown_dimension, layout:{w, h}}]}. "
            "NEVER perform currency conversion, divide/multiply by hardcoded exchange rates, or append target currency codes "
            "(like EUR, USD, GBP) into SQL aliases or widget titles; always query raw amounts in their native source currency "
            "because Atlas handles dynamic currency conversion in the presentation layer. Return no markdown."
        )
        payload = {
            "request": question,
            "source_id": source_id,
            "max_widgets": ATLAS_DASHBOARD_MAX_WIDGETS,
            "supported_chart_types": sorted(SUPPORTED_CHART_TYPES),
            "schema": minimized_schema,
            "profile": compact_prof,
            "inspection_warnings": (inspection or {}).get("warnings", []),
            "candidate_measures": (inspection or {}).get("candidate_measures", [])[:8],
            "candidate_dates": (inspection or {}).get("candidate_dates", [])[:5],
        }
        try:
            raw = self.provider.generate_json(system, json.dumps(payload, default=str, ensure_ascii=False))
            return validate_dashboard_spec(raw, source_id, source_schema, profile)
        except Exception as exc:
            LOG.warning("dashboard_planner_fallback reason=%s", type(exc).__name__)
            return build_fallback_plan_from_profile(question, source_id, source_schema, profile)

    def plan_single_widget(
        self,
        request_text: str,
        source_id: str,
        source_schema: dict[str, Any],
        profile: dict[str, Any],
        *,
        preferred_chart_type: str | None = None,
        existing_widget_ids: set[str] | None = None,
    ) -> DashboardWidgetPlan:
        """Plan one new widget to add to an existing dashboard."""
        existing = existing_widget_ids or set()
        wid_base = re.sub(r"[^a-zA-Z0-9]+", "_", request_text.lower()).strip("_")[:28] or "custom_widget"
        wid = f"w_{wid_base}"
        suffix = 2
        while wid in existing:
            wid = f"w_{wid_base}_{suffix}"
            suffix += 1

        lower = request_text.casefold()
        if re.search(r"\b(?:kpi|card|metric|total|count|average|headline)\b", lower) and not preferred_chart_type and not re.search(r"\b(?:chart|graph|plot|trend|breakdown|table)\b", lower):
            w_type: Literal["kpi", "chart", "table"] = "kpi"
        elif re.search(r"\btable\b", lower) and not preferred_chart_type:
            w_type = "table"
        else:
            w_type = "chart"

        title = re.sub(r"^(?:please\s+|can\s+you\s+|also\s+)?(?:add|include|insert|append)\s+(?:a|an)?\s*", "", request_text.strip(), flags=re.I)
        title = re.sub(r"\s+(?:to|on|in)\s+(?:the\s+|this\s+|my\s+)?dashboard.*$", "", title, flags=re.I).strip(" .?!")
        title = (title[:1].upper() + title[1:]) if title else "New Widget"

        if self.provider is not None:
            relevant_tables = list((profile.get("tables") or {}).keys())
            minimized_schema = build_minimized_schema_for_dashboard(source_schema, relevant_tables)
            system = (
                "Plan one BI dashboard widget for the user's follow-up request using only the provided schema and profile. "
                "Return JSON: {widget_type('kpi'|'chart'|'table'), title, description, question, "
                "preferred_chart_type, tables_used, dimensions, measures, date_column, aggregation_grain, "
                "supports_comparison, drilldown_dimension}. Never embed currency conversions or hardcoded FX rates in SQL. Return no markdown."
            )
            try:
                raw = self.provider.generate_json(
                    system,
                    json.dumps({
                        "request": request_text,
                        "preferred_chart_type": preferred_chart_type,
                        "schema": minimized_schema,
                        "profile": compact_profile_for_llm(profile),
                    }, default=str, ensure_ascii=False),
                )
                if isinstance(raw, dict) and str(raw.get("question") or "").strip():
                    spec = validate_dashboard_spec(
                        {"title": "tmp", "widgets": [{**raw, "id": wid}]},
                        source_id,
                        source_schema,
                        profile,
                    )
                    return spec.widgets[0]
            except Exception as exc:
                LOG.warning("plan_single_widget_fallback reason=%s", type(exc).__name__)

        return DashboardWidgetPlan(
            id=wid,
            widget_type=w_type,
            title=title[:120],
            question=request_text.strip()[:500],
            preferred_chart_type=preferred_chart_type if preferred_chart_type in SUPPORTED_CHART_TYPES else None,
            layout=WidgetLayoutSpec(x=0, y=0, w=3 if w_type == "kpi" else (12 if w_type == "table" else 6), h=2 if w_type == "kpi" else 4),
        )
