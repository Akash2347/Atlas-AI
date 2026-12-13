"""Safe, bounded, read-only targeted data inspection for dashboard planning.

Invoked only when schema metadata and selective profiling are insufficient to
resolve candidate measures, temporal columns, join overlap, or grain validity.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from agent.cancellation import check_cancelled
from agent.dashboard.profiler import (
    _limit_clause,
    _month_bucket_expr,
    _question_tokens,
    _run_readonly_sql,
    is_sensitive_column,
    quote_identifier,
)
from config import ATLAS_DASHBOARD_INSPECTION_ROW_LIMIT

LOG = logging.getLogger("atlas.dashboard.inspector")

_EMAIL_VALUE_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_DIGIT_RE = re.compile(r"\b(?:\d[ -]?){9,19}\b")


def redact_sensitive_value(value: Any, column_name: str = "") -> Any:
    """Redact PII or credential-like content before any inspection payload leaves execution."""
    if is_sensitive_column(column_name):
        return "[REDACTED]"
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if _EMAIL_VALUE_RE.search(text):
        text = _EMAIL_VALUE_RE.sub("[REDACTED_EMAIL]", text)
    if _LONG_DIGIT_RE.search(text):
        text = _LONG_DIGIT_RE.sub("[REDACTED_ID]", text)
    return text[:120]


def redact_rows(rows: list[dict[str, Any]], *, max_rows: int = ATLAS_DASHBOARD_INSPECTION_ROW_LIMIT) -> list[dict[str, Any]]:
    """Strip sensitive columns and redact PII strings from bounded inspection rows."""
    cleaned: list[dict[str, Any]] = []
    for row in (rows or [])[:max_rows]:
        if not isinstance(row, dict):
            continue
        item = {}
        for k, v in row.items():
            if is_sensitive_column(str(k)):
                continue
            item[str(k)] = redact_sensitive_value(v, str(k))
        cleaned.append(item)
    return cleaned


class TargetedDataInspector:
    """Runs minimal, aggregate-first read-only SQL probes when profiling leaves ambiguity."""

    def __init__(self, *, row_limit: int = ATLAS_DASHBOARD_INSPECTION_ROW_LIMIT):
        self.row_limit = max(1, min(50, int(row_limit)))

    def inspect_if_needed(
        self,
        connector,
        source_schema: dict[str, Any],
        profile: dict[str, Any],
        question: str,
    ) -> dict[str, Any]:
        """Inspect only unresolved questions (e.g., date grain, candidate measures, join fanout).

        Returns a compact inspection report and optional `clarification` if business
        meaning cannot be established safely without user input.
        """
        dialect = str(source_schema.get("dialect") or getattr(connector, "dialect", "sqlite") or "sqlite").lower()
        tables_prof = profile.get("tables") or {}
        q_tokens = _question_tokens(question)

        probes_executed: list[dict[str, Any]] = []
        candidate_measures: list[dict[str, Any]] = []
        candidate_dates: list[dict[str, Any]] = []
        warnings: list[str] = []

        for t_name, t_prof in tables_prof.items():
            if not isinstance(t_prof, dict) or not (t_prof.get("row_count") or 0):
                continue
            for c_name, c_prof in (t_prof.get("columns") or {}).items():
                if not isinstance(c_prof, dict) or c_prof.get("sensitive"):
                    continue
                role = c_prof.get("role")
                c_tokens = set(re.findall(r"[a-zA-Z0-9]+", f"{t_name}_{c_name}".casefold()))
                overlap = len(q_tokens & c_tokens) if q_tokens else 0
                if role == "numeric_measure":
                    candidate_measures.append({
                        "table": t_name,
                        "column": c_name,
                        "overlap": overlap,
                        "null_pct": c_prof.get("null_pct", 0.0),
                        "distinct_count": c_prof.get("distinct_count", 0),
                        "min": c_prof.get("min"),
                        "max": c_prof.get("max"),
                        "sum": c_prof.get("sum"),
                    })
                elif role == "temporal":
                    candidate_dates.append({
                        "table": t_name,
                        "column": c_name,
                        "overlap": overlap,
                        "null_pct": c_prof.get("null_pct", 0.0),
                        "earliest": c_prof.get("earliest"),
                        "latest": c_prof.get("latest"),
                        "time_series_suitable": bool(c_prof.get("time_series_suitable")),
                        "observed_months": c_prof.get("observed_months", 0),
                    })

        # 1. If user mentions a temporal grain (monthly/weekly/daily/trend/over time) and we have
        #    a candidate temporal + numeric column on the same table, verify monthly aggregation works.
        wants_time_series = bool(re.search(r"\b(?:monthly|weekly|daily|quarterly|yearly|annual|trend|over\s+time|timeline|history)\b", question, re.I))
        if wants_time_series and candidate_dates and candidate_measures:
            candidate_dates.sort(key=lambda d: (-d["overlap"], not d["time_series_suitable"], d["null_pct"]))
            best_date = candidate_dates[0]
            same_table_measures = [m for m in candidate_measures if m["table"] == best_date["table"]]
            if same_table_measures:
                same_table_measures.sort(key=lambda m: (-m["overlap"], m["null_pct"]))
                best_measure = same_table_measures[0]
                probe = self._probe_monthly_rollup(
                    connector, source_schema, dialect, best_date["table"], best_date["column"], best_measure["column"]
                )
                if probe:
                    probes_executed.append(probe)

        # 2. Check high-risk M:N or non-unique relationships via a bounded join multiplier probe.
        for rel in (profile.get("relationships") or []):
            if not isinstance(rel, dict):
                continue
            if rel.get("fanout_risk") in {"high", "medium"} and len(rel.get("from_columns") or []) == 1:
                probe = self._probe_join_fanout(connector, source_schema, dialect, rel)
                if probe:
                    probes_executed.append(probe)
                    if (probe.get("multiplier") or 1.0) > 1.05:
                        warnings.append(
                            f"Joining {rel['from_table']} to {rel['to_table']} multiplies parent rows by "
                            f"~{probe['multiplier']}x; pre-aggregate child measures in CTEs before joining."
                        )

        # 3. Ambiguity check: if user asks for a very specific metric/domain term that has ZERO
        #    structural/semantic matches and the schema has no numeric or countable columns at all.
        clarification = None
        non_empty_tables = [t for t, p in tables_prof.items() if isinstance(p, dict) and (p.get("row_count") or 0) > 0]
        if not non_empty_tables:
            clarification = {
                "needed": True,
                "reason": "no_data_rows",
                "question": "The selected data source has no populated rows to build a dashboard. Please verify the connected source or select another database/file.",
                "candidates": [],
            }
        elif not candidate_measures and len(tables_prof) > 0:
            # Count-only dashboards are still valid (e.g., ticket status counts), so only warn rather than block.
            warnings.append("No numeric measure columns were detected; dashboard will rely on counts and categorical distributions.")

        LOG.info(
            "dashboard_targeted_inspection probes=%d warnings=%d clarification=%s",
            len(probes_executed), len(warnings), bool(clarification),
        )
        return {
            "probes": probes_executed,
            "candidate_measures": sorted(candidate_measures, key=lambda m: (-m["overlap"], m["null_pct"]))[:10],
            "candidate_dates": sorted(candidate_dates, key=lambda d: (-d["overlap"], d["null_pct"]))[:6],
            "warnings": warnings,
            "clarification": clarification,
        }

    def _probe_monthly_rollup(
        self,
        connector,
        source_schema: dict[str, Any],
        dialect: str,
        table: str,
        date_col: str,
        measure_col: str,
    ) -> dict[str, Any] | None:
        check_cancelled()
        qt = quote_identifier(table, dialect)
        qd = quote_identifier(date_col, dialect)
        qm = quote_identifier(measure_col, dialect)
        bucket = _month_bucket_expr(qd, dialect)
        sql = _limit_clause(
            f"{bucket} AS period_month, COUNT(*) AS row_cnt, SUM({qm}) AS total_val "
            f"FROM {qt} WHERE {qd} IS NOT NULL GROUP BY {bucket} ORDER BY period_month DESC",
            min(self.row_limit, 12),
            dialect,
        )
        try:
            rows = _run_readonly_sql(connector, sql, source_schema, dialect)
            return {
                "kind": "monthly_rollup_check",
                "table": table,
                "date_column": date_col,
                "measure_column": measure_col,
                "periods_sampled": len(rows),
                "sample": redact_rows(rows, max_rows=min(self.row_limit, 12)),
            }
        except Exception as exc:
            LOG.warning("monthly_rollup_probe_failed table=%s error=%s", table, type(exc).__name__)
            return None

    def _probe_join_fanout(
        self,
        connector,
        source_schema: dict[str, Any],
        dialect: str,
        rel: dict[str, Any],
    ) -> dict[str, Any] | None:
        check_cancelled()
        ft, tt = rel["from_table"], rel["to_table"]
        fc, tc = rel["from_columns"][0], rel["to_columns"][0]
        qft, qtt = quote_identifier(ft, dialect), quote_identifier(tt, dialect)
        qfc, qtc = quote_identifier(fc, dialect), quote_identifier(tc, dialect)
        sql = (
            f"SELECT COUNT(*) AS joined_rows, COUNT(DISTINCT t.{qtc}) AS distinct_parent_keys "
            f"FROM {qft} AS f INNER JOIN {qtt} AS t ON f.{qfc} = t.{qtc}"
        )
        try:
            rows = _run_readonly_sql(connector, sql, source_schema, dialect)
            if not rows:
                return None
            joined = int(rows[0].get("joined_rows") or 0)
            distinct_p = int(rows[0].get("distinct_parent_keys") or 0)
            multiplier = round(joined / distinct_p, 2) if distinct_p > 0 else 1.0
            return {
                "kind": "join_fanout_check",
                "from_table": ft,
                "to_table": tt,
                "joined_rows": joined,
                "distinct_parent_keys": distinct_p,
                "multiplier": multiplier,
            }
        except Exception as exc:
            LOG.warning("join_fanout_probe_failed %s->%s error=%s", ft, tt, type(exc).__name__)
            return None
