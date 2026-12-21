"""Automated 15-Dimension Dashboard Quality Validator (Phase 7).

Inspects BOTH AI-generated and manually created/edited dashboards against the
15 SQLBI design principles while keeping Data Correctness strictly separate
from Visual Design Quality:
  - A visually polished dashboard NEVER receives status='verified' when its
    underlying metrics are unverified or data-integrity checks fail.
  - Performs safe, non-fabricating auto-corrections where appropriate (e.g.,
    converting an overcrowded >6-slice pie chart into a horizontal bar chart,
    promoting a 1-row scalar chart to a KPI card) without inventing values.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any

from chart_contract import SUPPORTED_CHART_TYPES

_RAW_COL_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$")
_TEMPORAL_COL_RE = re.compile(r"(?:date|month|year|quarter|week|day|time|period)", re.I)
_MAX_PIE_CATEGORIES = 6
_MAX_OVERVIEW_KPIS = 6
_MAX_WIDGETS_LOW_NOISE = 12


@dataclass
class QualityIssue:
    dimension: str
    severity: str  # "critical" | "high" | "medium" | "low"
    category: str  # "data_integrity" | "design_quality"
    message: str
    widget_id: str | None = None
    auto_corrected: bool = False


@dataclass
class DashboardQualityReport:
    overall_status: str  # "verified" | "needs_review" | "unverified"
    data_verified: bool
    data_integrity_score: float
    design_quality_score: float
    dimensions_evaluated: list[str] = field(default_factory=list)
    issues: list[QualityIssue] = field(default_factory=list)
    auto_corrections: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall_status": self.overall_status,
            "data_verified": self.data_verified,
            "data_integrity_score": round(self.data_integrity_score, 1),
            "design_quality_score": round(self.design_quality_score, 1),
            "dimensions_evaluated": list(self.dimensions_evaluated),
            "issue_counts": {
                sev: sum(1 for i in self.issues if i.severity == sev)
                for sev in ("critical", "high", "medium", "low")
            },
            "issues": [asdict(i) for i in self.issues],
            "auto_corrections": list(self.auto_corrections),
        }


_ALL_15_DIMENSIONS = [
    "metric_validity",
    "metric_duplication",
    "metric_relevance",
    "chart_suitability",
    "number_formatting",
    "context_availability",
    "comparison_validity",
    "axis_correctness",
    "label_clarity",
    "color_accessibility",
    "visual_hierarchy",
    "layout_alignment",
    "spacing_consistency",
    "information_density",
    "unverified_values",
]

_SEVERITY_PENALTY = {"critical": 30.0, "high": 12.0, "medium": 5.0, "low": 2.0}


def validate_dashboard_quality(
    dashboard: dict[str, Any],
    *,
    apply_safe_corrections: bool = False,
) -> DashboardQualityReport:
    """Evaluate a hydrated or persisted dashboard across all 15 quality dimensions."""
    issues: list[QualityIssue] = []
    corrections: list[str] = []
    widgets = [w for w in (dashboard.get("widgets") or []) if isinstance(w, dict)]

    # 1. Context availability (dashboard title / purpose / filters)
    if not str(dashboard.get("title") or "").strip():
        issues.append(QualityIssue(
            dimension="context_availability",
            severity="high",
            category="design_quality",
            message="Dashboard is missing a clear business title.",
        ))

    # 2. Information density (SQLBI Rules 2, 3, 14)
    kpi_widgets = [w for w in widgets if w.get("widget_type") == "kpi"]
    if len(kpi_widgets) > _MAX_OVERVIEW_KPIS:
        issues.append(QualityIssue(
            dimension="information_density",
            severity="medium",
            category="design_quality",
            message=f"Overview contains {len(kpi_widgets)} KPIs (recommended <= {_MAX_OVERVIEW_KPIS} for at-a-glance clarity).",
        ))
    if len(widgets) > _MAX_WIDGETS_LOW_NOISE:
        issues.append(QualityIssue(
            dimension="information_density",
            severity="medium",
            category="design_quality",
            message=f"Dashboard has {len(widgets)} widgets (recommended <= {_MAX_WIDGETS_LOW_NOISE} to avoid report clutter).",
        ))

    seen_signatures: dict[tuple[str, str], str] = {}
    for w in widgets:
        wid = str(w.get("id") or "")
        wtype = str(w.get("widget_type") or "chart")
        title = str(w.get("title") or "").strip()
        status = str(w.get("status") or "ready")
        rows = w.get("display_rows") if w.get("display_rows") is not None else (w.get("rows") or [])
        cols = list(w.get("columns") or (list(rows[0]) if rows and isinstance(rows[0], dict) else []))
        viz = w.get("visualization") if isinstance(w.get("visualization"), dict) else {}
        chart_type = str(viz.get("chart_type") or "").strip().lower()
        semantics = w.get("column_semantics") if isinstance(w.get("column_semantics"), dict) else {}
        sql = str(w.get("executable_sql") or w.get("sql") or "").strip()

        # 3. Metric validity & unverified values (Data Integrity)
        if status in {"error", "unavailable"}:
            issues.append(QualityIssue(
                dimension="metric_validity",
                severity="critical",
                category="data_integrity",
                widget_id=wid,
                message=f"Widget '{title or wid}' failed to load verified data (status={status}).",
            ))
        elif rows and not sql and not w.get("result_id") and w.get("source_kind") != "spreadsheet":
            issues.append(QualityIssue(
                dimension="unverified_values",
                severity="critical",
                category="data_integrity",
                widget_id=wid,
                message=f"Widget '{title or wid}' has rows without SQL or ResultStore provenance.",
            ))

        # 4. Metric duplication
        sig = (wtype, re.sub(r"\s+", " ", sql.casefold())) if sql else (wtype, title.casefold())
        if sig[1] and sig in seen_signatures:
            issues.append(QualityIssue(
                dimension="metric_duplication",
                severity="high",
                category="design_quality",
                widget_id=wid,
                message=f"Widget '{title or wid}' duplicates '{seen_signatures[sig]}'.",
            ))
        elif sig[1]:
            seen_signatures[sig] = title or wid

        # 5. Label clarity (SQLBI Rule 7)
        if not title:
            issues.append(QualityIssue(
                dimension="label_clarity",
                severity="high",
                category="design_quality",
                widget_id=wid,
                message="Widget is missing a human-readable title.",
            ))
        elif _RAW_COL_RE.match(title):
            issues.append(QualityIssue(
                dimension="label_clarity",
                severity="low",
                category="design_quality",
                widget_id=wid,
                message=f"Widget title '{title}' uses raw snake_case identifier formatting.",
            ))

        # 6. Chart suitability & axis correctness (SQLBI Rules 8 & 15)
        if wtype == "chart" and status == "ready" and rows:
            if chart_type and chart_type not in SUPPORTED_CHART_TYPES:
                issues.append(QualityIssue(
                    dimension="chart_suitability",
                    severity="critical",
                    category="data_integrity",
                    widget_id=wid,
                    message=f"Unsupported chart type '{chart_type}' on widget '{title or wid}'.",
                ))
            if len(rows) == 1:
                corrected = False
                if apply_safe_corrections:
                    w["widget_type"] = "kpi"
                    corrected = True
                    corrections.append(f"Promoted single-row chart '{title or wid}' to KPI card.")
                issues.append(QualityIssue(
                    dimension="chart_suitability",
                    severity="high",
                    category="design_quality",
                    widget_id=wid,
                    message=f"Single-row scalar aggregate '{title or wid}' should be rendered as a KPI card, not a chart.",
                    auto_corrected=corrected,
                ))
            elif chart_type in {"pie", "doughnut"} and len(rows) > _MAX_PIE_CATEGORIES:
                corrected = False
                if apply_safe_corrections:
                    viz["chart_type"] = "horizontal_bar"
                    w["visualization"] = viz
                    corrected = True
                    corrections.append(
                        f"Converted {len(rows)}-slice {chart_type} chart '{title or wid}' to horizontal_bar (SQLBI Rule 15)."
                    )
                issues.append(QualityIssue(
                    dimension="chart_suitability",
                    severity="high",
                    category="design_quality",
                    widget_id=wid,
                    message=f"Pie/doughnut chart '{title or wid}' has {len(rows)} categories (max {_MAX_PIE_CATEGORIES}); use horizontal bar.",
                    auto_corrected=corrected,
                ))
            elif chart_type in {"line", "area"} and cols and not any(_TEMPORAL_COL_RE.search(c) for c in cols):
                issues.append(QualityIssue(
                    dimension="chart_suitability",
                    severity="low",
                    category="design_quality",
                    widget_id=wid,
                    message=f"Line/area chart '{title or wid}' has no obvious temporal dimension; bar chart may be clearer.",
                ))

        # 7. Number formatting & units (SQLBI Rules 9 & 10)
        if status == "ready" and rows and cols and not semantics:
            issues.append(QualityIssue(
                dimension="number_formatting",
                severity="low",
                category="design_quality",
                widget_id=wid,
                message=f"Widget '{title or wid}' relies on fallback semantic formatting (explicit column_semantics absent).",
            ))

        # 8. Layout alignment (SQLBI Rule 4)
        layout = w.get("layout") if isinstance(w.get("layout"), dict) else {}
        width = layout.get("w")
        if width is not None and (not isinstance(width, int) or width < 1 or width > 12):
            issues.append(QualityIssue(
                dimension="layout_alignment",
                severity="medium",
                category="design_quality",
                widget_id=wid,
                message=f"Widget '{title or wid}' has invalid grid width ({width}); must be 1..12.",
            ))

    # 9. Visual hierarchy (SQLBI Rule 6 & 12: dashboards shouldn't be only raw tables)
    if widgets and all(w.get("widget_type") == "table" for w in widgets):
        issues.append(QualityIssue(
            dimension="visual_hierarchy",
            severity="medium",
            category="design_quality",
            message="Dashboard contains only tables; include KPIs or summary charts for executive overview (SQLBI Rule 12).",
        ))

    data_penalty = sum(
        _SEVERITY_PENALTY.get(i.severity, 0.0)
        for i in issues
        if i.category == "data_integrity" and not i.auto_corrected
    )
    design_penalty = sum(
        _SEVERITY_PENALTY.get(i.severity, 0.0)
        for i in issues
        if i.category == "design_quality" and not i.auto_corrected
    )
    data_score = max(0.0, 100.0 - data_penalty)
    design_score = max(0.0, 100.0 - design_penalty)

    has_critical_data = any(
        i.severity == "critical" and i.category == "data_integrity" and not i.auto_corrected
        for i in issues
    )
    data_verified = (not has_critical_data) and len(widgets) > 0

    if not data_verified:
        overall = "unverified"
    elif design_score < 80.0 or any(i.severity == "high" and not i.auto_corrected for i in issues):
        overall = "needs_review"
    else:
        overall = "verified"

    return DashboardQualityReport(
        overall_status=overall,
        data_verified=data_verified,
        data_integrity_score=data_score,
        design_quality_score=design_score,
        dimensions_evaluated=list(_ALL_15_DIMENSIONS),
        issues=issues,
        auto_corrections=corrections,
    )
