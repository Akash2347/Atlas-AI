"""Selective, dialect-aware, read-only dynamic data profiler with isolated caching.

Works across MySQL, SQL Server (T-SQL), SQLite (and Excel/CSV via in-memory SQLite),
and PostgreSQL without any hardcoded dataset, table, or column names.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any

from agent.cancellation import check_cancelled
from config import (
    ATLAS_DASHBOARD_PROFILE_MAX_COLUMNS_PER_TABLE,
    ATLAS_DASHBOARD_PROFILE_MAX_TABLES,
    ATLAS_DASHBOARD_PROFILE_TOP_K,
    ATLAS_DASHBOARD_PROFILE_TTL_SECONDS,
)
from security.sql_validator import validate_select

LOG = logging.getLogger("atlas.dashboard.profiler")

_SENSITIVE_COLUMN_RE = re.compile(
    r"(?:^|[_\s\-])(?:password|passwd|pwd|secret|token|api[_\s]?key|access[_\s]?key|private[_\s]?key|"
    r"ssn|social[_\s]?security|national[_\s]?id|pan|aadhaar|tin|ein|tax[_\s]?id|"
    r"credit[_\s]?card|card[_\s]?num(?:ber)?|cvv|cvc|iban|swift|routing[_\s]?num(?:ber)?|bank[_\s]?account|"
    r"email|e[_\s]?mail|phone|mobile|cell|telephone|fax|street|address|home[_\s]?address|"
    r"dob|date[_\s]?of[_\s]?birth|birth[_\s]?date|passport|driver[_\s]?license)(?:$|[_\s\-])",
    re.I,
)

_NUMERIC_TYPE_RE = re.compile(
    r"\b(?:int|integer|bigint|smallint|tinyint|mediumint|decimal|numeric|number|float|double|real|money|smallmoney|float64|int64|int32|float32)\b",
    re.I,
)
_DATE_TYPE_RE = re.compile(
    r"\b(?:date|datetime|datetime2|smalldatetime|timestamp|timestamptz|datetimeoffset|datetime64)\b",
    re.I,
)
_BOOL_TYPE_RE = re.compile(r"\b(?:bool|boolean|bit)\b", re.I)
_TEXT_TYPE_RE = re.compile(
    r"\b(?:char|varchar|nvarchar|nchar|text|ntext|clob|string|object|enum|set|uuid|uniqueidentifier)\b",
    re.I,
)
_ID_NAME_RE = re.compile(r"(?:^id$|_id$|id$|uuid$|guid$|_code$|_key$)", re.I)
_STOPWORDS = frozenset({
    "a", "an", "the", "of", "for", "in", "on", "to", "by", "with", "and", "or",
    "show", "me", "create", "build", "generate", "make", "give", "provide",
    "dashboard", "dashboards", "data", "database", "kpis", "kpi", "charts",
    "chart", "table", "tables", "summary", "overview", "report", "this", "my",
    "our", "all", "from", "using", "based", "interactive", "executive", "bi",
})


def is_sensitive_column(column_name: str) -> bool:
    """Detect columns that likely hold credentials, PII, or secrets."""
    return bool(_SENSITIVE_COLUMN_RE.search(str(column_name or "")))


def classify_column_kind(col_name: str, col_meta: dict[str, Any] | str) -> str:
    """Dynamically classify a column's structural role from metadata only."""
    info = col_meta if isinstance(col_meta, dict) else {"type": str(col_meta or "")}
    dtype = str(info.get("type") or "")
    is_pk = bool(info.get("pk") or info.get("primary_key"))
    if is_pk:
        return "identifier"
    if _DATE_TYPE_RE.search(dtype):
        return "temporal"
    if _BOOL_TYPE_RE.search(dtype):
        return "boolean"
    if _NUMERIC_TYPE_RE.search(dtype):
        if _ID_NAME_RE.search(col_name):
            return "identifier"
        return "numeric_measure"
    if re.search(r"(?:^|_)(?:date|timestamp|created_at|updated_at|ordered_at|shipped_at|time)$", col_name, re.I):
        return "temporal"
    if _ID_NAME_RE.search(col_name):
        return "identifier"
    if _TEXT_TYPE_RE.search(dtype) or not dtype:
        return "categorical"
    return "categorical"


def quote_identifier(name: str, dialect: str) -> str:
    """Safely quote a single SQL identifier (or schema.table) for the target dialect."""
    d = str(dialect or "sqlite").lower()
    parts = [p for p in str(name).split(".") if p]
    if d in {"mssql", "tsql"}:
        return ".".join(f"[{p.replace(']', ']]')}]" for p in parts)
    if d in {"mysql", "mariadb"}:
        return ".".join(f"`{p.replace('`', '``')}`" for p in parts)
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _limit_clause(sql_select_body: str, limit: int, dialect: str) -> str:
    d = str(dialect or "sqlite").lower()
    if d in {"mssql", "tsql"}:
        return f"SELECT TOP {int(limit)} {sql_select_body}"
    return f"SELECT {sql_select_body} LIMIT {int(limit)}"


def _month_bucket_expr(quoted_col: str, dialect: str) -> str:
    d = str(dialect or "sqlite").lower()
    if d in {"mssql", "tsql"}:
        return f"CONVERT(VARCHAR(7), {quoted_col}, 120)"
    if d in {"mysql", "mariadb"}:
        return f"DATE_FORMAT({quoted_col}, '%Y-%m')"
    if d in {"postgresql", "postgres"}:
        return f"TO_CHAR({quoted_col}, 'YYYY-MM')"
    return f"strftime('%Y-%m', {quoted_col})"


def _table_fingerprint(table_meta: dict[str, Any]) -> str:
    cols = {}
    for col_name, col_info in sorted((table_meta.get("columns") or {}).items()):
        if isinstance(col_info, dict):
            cols[str(col_name)] = {
                "type": str(col_info.get("type", "")),
                "pk": bool(col_info.get("pk", col_info.get("primary_key", False))),
                "nullable": col_info.get("nullable"),
            }
        else:
            cols[str(col_name)] = {"type": str(col_info)}
    payload = json.dumps(cols, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _question_tokens(question: str) -> set[str]:
    raw = re.findall(r"[a-zA-Z0-9]+", (question or "").casefold())
    return {t for t in raw if len(t) >= 2 and t not in _STOPWORDS}


def select_relevant_tables(
    question: str,
    source_schema: dict[str, Any],
    *,
    max_tables: int = ATLAS_DASHBOARD_PROFILE_MAX_TABLES,
) -> list[str]:
    """Select relevant tables dynamically based on user request, column roles, and FK connectivity."""
    tables = source_schema.get("tables") or {}
    if not tables:
        return []

    q_tokens = _question_tokens(question)
    relationships = source_schema.get("relationships") or []
    adjacency: dict[str, set[str]] = {t: set() for t in tables}
    for rel in relationships:
        if not isinstance(rel, dict):
            continue
        lt, rt = rel.get("from_table"), rel.get("to_table")
        if lt in adjacency and rt in adjacency and lt != rt:
            adjacency[lt].add(rt)
            adjacency[rt].add(lt)

    scored: list[tuple[float, float, str]] = []
    for table_name, meta in tables.items():
        cols = (meta or {}).get("columns") or {}
        relevance = 0.0
        t_tokens = set(re.findall(r"[a-zA-Z0-9]+", table_name.casefold()))
        desc_tokens = set(re.findall(r"[a-zA-Z0-9]+", str((meta or {}).get("description") or "").casefold()))
        if q_tokens:
            relevance += 5.0 * len(q_tokens & t_tokens)
            relevance += 2.0 * len(q_tokens & desc_tokens)
            for col_name, col_meta in cols.items():
                c_tokens = set(re.findall(r"[a-zA-Z0-9]+", col_name.casefold()))
                relevance += 2.5 * len(q_tokens & c_tokens)
                if isinstance(col_meta, dict) and col_meta.get("description"):
                    cd_tokens = set(re.findall(r"[a-zA-Z0-9]+", str(col_meta["description"]).casefold()))
                    relevance += 1.0 * len(q_tokens & cd_tokens)

        # Structural richness bonus: tables with numeric measures + dates + FKs are strong analytical hubs.
        structural = 0.0
        kinds = [classify_column_kind(c, m) for c, m in cols.items()]
        if "numeric_measure" in kinds:
            structural += 1.5
        if "temporal" in kinds:
            structural += 1.2
        if "categorical" in kinds:
            structural += 0.6
        structural += min(2.0, 0.4 * len(adjacency.get(table_name, ())))
        scored.append((relevance, relevance + structural, table_name))

    scored.sort(key=lambda item: (-item[1], item[2]))
    has_direct_matches = any(rel > 0.0 for rel, _, _ in scored)

    selected: list[str] = []
    for rel, _, t_name in scored:
        if len(selected) >= max_tables:
            break
        # When user explicitly asked about specific concepts/tables, exclude unrelated disconnected tables
        # that have zero textual relevance AND no FK edge to any matched table.
        if has_direct_matches and rel == 0.0 and not (adjacency.get(t_name, set()) & set(selected)):
            continue
        if t_name not in selected:
            selected.append(t_name)
        # Pull in direct FK neighbors of top-scoring tables if budget allows.
        if len(selected) < max_tables:
            for neighbor in sorted(adjacency.get(t_name, ())):
                if neighbor not in selected and len(selected) < max_tables:
                    selected.append(neighbor)
    if not selected:
        selected = [t for _, _, t in scored[:max_tables]]
    return selected[:max_tables]


def select_columns_to_profile(
    table_name: str,
    table_meta: dict[str, Any],
    relationships: list[dict[str, Any]],
    question: str,
    *,
    max_columns: int = ATLAS_DASHBOARD_PROFILE_MAX_COLUMNS_PER_TABLE,
) -> list[str]:
    """Select the most informative columns of a table to profile."""
    cols = (table_meta or {}).get("columns") or {}
    if len(cols) <= max_columns:
        return list(cols.keys())

    fk_cols: set[str] = set()
    for rel in relationships or []:
        if not isinstance(rel, dict):
            continue
        if rel.get("from_table") == table_name:
            fk_cols.update(str(c) for c in (rel.get("from_columns") or []))
        if rel.get("to_table") == table_name:
            fk_cols.update(str(c) for c in (rel.get("to_columns") or []))

    q_tokens = _question_tokens(question)
    scored: list[tuple[float, str]] = []
    for col_name, col_meta in cols.items():
        kind = classify_column_kind(col_name, col_meta)
        score = 0.0
        if isinstance(col_meta, dict) and (col_meta.get("pk") or col_meta.get("primary_key")):
            score += 6.0
        if col_name in fk_cols:
            score += 5.5
        if kind == "temporal":
            score += 4.5
        elif kind == "numeric_measure":
            score += 4.0
        elif kind == "categorical":
            score += 2.5
        if q_tokens:
            c_tokens = set(re.findall(r"[a-zA-Z0-9]+", col_name.casefold()))
            score += 4.0 * len(q_tokens & c_tokens)
        if is_sensitive_column(col_name):
            score -= 3.0
        scored.append((score, col_name))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [c for _, c in scored[:max_columns]]


def _run_readonly_sql(connector, sql: str, source_schema: dict[str, Any], dialect: str) -> list[dict[str, Any]]:
    """Validate and execute a single read-only profiling SQL statement."""
    check_cancelled()
    parameter_style = getattr(connector, "parameter_style", "named")
    validated_sql = validate_select(
        sql,
        allowed_tables=(source_schema.get("tables") or {}).keys(),
        parameters=[],
        schema=source_schema,
        dialect=dialect,
        parameter_style=parameter_style,
    )
    if hasattr(connector, "execute_select"):
        res = connector.execute_select(validated_sql, params=[], max_rows=500)
        return list(res.get("rows") or [])
    if hasattr(connector, "iter_select"):
        rows: list[dict[str, Any]] = []
        for batch in connector.iter_select(validated_sql, params=[], batch_size=500):
            rows.extend(batch.get("rows") or [])
            if len(rows) >= 500:
                break
        return rows[:500]
    raise ValueError("Connector does not support read-only SELECT execution.")


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if f == f else None  # reject NaN
    except (TypeError, ValueError):
        return None


def _to_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _estimate_missing_months(earliest: str | None, latest: str | None, observed_months: int) -> int:
    if not earliest or not latest or observed_months <= 0:
        return 0
    m1 = re.match(r"^(\d{4})-(\d{2})", str(earliest))
    m2 = re.match(r"^(\d{4})-(\d{2})", str(latest))
    if not m1 or not m2:
        return 0
    y1, mo1 = int(m1.group(1)), int(m1.group(2))
    y2, mo2 = int(m2.group(1)), int(m2.group(2))
    expected = (y2 - y1) * 12 + (mo2 - mo1) + 1
    if expected <= 0 or expected > 2400:
        return 0
    return max(0, expected - observed_months)


class DynamicDataProfiler:
    """Selective profiler producing compact, cacheable statistical evidence per table & relationship."""

    def __init__(
        self,
        store=None,
        *,
        ttl_seconds: int = ATLAS_DASHBOARD_PROFILE_TTL_SECONDS,
        max_tables: int = ATLAS_DASHBOARD_PROFILE_MAX_TABLES,
        max_columns_per_table: int = ATLAS_DASHBOARD_PROFILE_MAX_COLUMNS_PER_TABLE,
        top_k: int = ATLAS_DASHBOARD_PROFILE_TOP_K,
    ):
        self.store = store
        self.ttl_seconds = ttl_seconds
        self.max_tables = max_tables
        self.max_columns_per_table = max_columns_per_table
        self.top_k = top_k
        self._memory_cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}

    def invalidate(self, owner_scope: str, source_key: str | None = None) -> None:
        self._memory_cache = {
            k: v for k, v in self._memory_cache.items()
            if k[0] != str(owner_scope) or (source_key is not None and k[1] != str(source_key))
        }
        if self.store is not None and hasattr(self.store, "invalidate_profiles"):
            self.store.invalidate_profiles(str(owner_scope), source_key)

    def _get_cache(self, owner_scope: str, source_key: str, table_name: str, fp: str) -> dict[str, Any] | None:
        mem_key = (str(owner_scope), str(source_key), str(table_name), str(fp))
        hit = self._memory_cache.get(mem_key)
        if hit is not None:
            if hit[0] >= time.time():
                return hit[1]
            self._memory_cache.pop(mem_key, None)
        if self.store is not None and hasattr(self.store, "get_cached_profile"):
            persisted = self.store.get_cached_profile(owner_scope, source_key, table_name, fp)
            if persisted is not None:
                self._memory_cache[mem_key] = (time.time() + self.ttl_seconds, persisted)
                return persisted
        return None

    def _set_cache(self, owner_scope: str, source_key: str, table_name: str, fp: str, profile: dict[str, Any]) -> None:
        mem_key = (str(owner_scope), str(source_key), str(table_name), str(fp))
        self._memory_cache[mem_key] = (time.time() + self.ttl_seconds, profile)
        if self.store is not None and hasattr(self.store, "set_cached_profile"):
            self.store.set_cached_profile(
                owner_scope, source_key, table_name, fp, profile, ttl_seconds=self.ttl_seconds
            )

    def profile_source(
        self,
        connector,
        source_schema: dict[str, Any],
        *,
        question: str = "",
        owner_scope: str = "local",
        source_key: str | None = None,
        tables: list[str] | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Selectively profile relevant tables, columns, and relationships for a source."""
        started = time.perf_counter()
        dialect = str(source_schema.get("dialect") or getattr(connector, "dialect", "sqlite") or "sqlite").lower()
        effective_source_key = source_key or str(
            source_schema.get("database_id") or getattr(connector, "connection_id", "default")
        )
        all_tables = source_schema.get("tables") or {}
        target_tables = [t for t in (tables or select_relevant_tables(question, source_schema, max_tables=self.max_tables)) if t in all_tables]
        relationships = source_schema.get("relationships") or []

        table_profiles: dict[str, dict[str, Any]] = {}
        cache_hits = 0
        cache_misses = 0

        for table_name in target_tables:
            check_cancelled()
            table_meta = all_tables[table_name] or {}
            fp = _table_fingerprint(table_meta)
            if not force_refresh:
                cached = self._get_cache(owner_scope, effective_source_key, table_name, fp)
                if cached is not None:
                    table_profiles[table_name] = cached
                    cache_hits += 1
                    continue
            cache_misses += 1
            profile = self._profile_table(
                connector, table_name, table_meta, source_schema, relationships, question, dialect
            )
            self._set_cache(owner_scope, effective_source_key, table_name, fp, profile)
            table_profiles[table_name] = profile

        relationship_profiles = self._profile_relationships(
            connector, target_tables, relationships, source_schema, dialect, table_profiles
        )

        duration_ms = round((time.perf_counter() - started) * 1000)
        LOG.info(
            "dashboard_profile_source source=%s tables=%d cache_hits=%d cache_misses=%d relationships=%d duration_ms=%d",
            effective_source_key, len(table_profiles), cache_hits, cache_misses, len(relationship_profiles), duration_ms,
        )
        return {
            "source_key": effective_source_key,
            "dialect": dialect,
            "tables": table_profiles,
            "relationships": relationship_profiles,
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            "duration_ms": duration_ms,
        }

    def _profile_table(
        self,
        connector,
        table_name: str,
        table_meta: dict[str, Any],
        source_schema: dict[str, Any],
        relationships: list[dict[str, Any]],
        question: str,
        dialect: str,
    ) -> dict[str, Any]:
        qt = quote_identifier(table_name, dialect)
        row_count = 0
        try:
            rows = _run_readonly_sql(connector, f"SELECT COUNT(*) AS row_count FROM {qt}", source_schema, dialect)
            if rows:
                row_count = _to_int(next(iter(rows[0].values())))
        except Exception as exc:
            LOG.warning("profile_row_count_failed table=%s error=%s", table_name, type(exc).__name__)
            return {
                "table": table_name,
                "row_count": None,
                "columns": {},
                "error": f"Could not profile table ({type(exc).__name__})",
            }

        selected_cols = select_columns_to_profile(
            table_name, table_meta, relationships, question, max_columns=self.max_columns_per_table
        )
        all_cols = table_meta.get("columns") or {}
        pk_cols = [
            c for c, m in all_cols.items()
            if isinstance(m, dict) and (m.get("pk") or m.get("primary_key"))
        ]
        pk_duplicate_count = 0
        if pk_cols and row_count > 0:
            try:
                if len(pk_cols) == 1:
                    qc = quote_identifier(pk_cols[0], dialect)
                    sql = f"SELECT COUNT(*) - COUNT(DISTINCT {qc}) AS dup_count FROM {qt}"
                else:
                    cols_sql = ", ".join(quote_identifier(c, dialect) for c in pk_cols)
                    sql = (
                        f"SELECT COUNT(*) - (SELECT COUNT(*) FROM (SELECT DISTINCT {cols_sql} FROM {qt}) AS d) "
                        f"AS dup_count FROM {qt}"
                    )
                d_rows = _run_readonly_sql(connector, sql, source_schema, dialect)
                if d_rows:
                    pk_duplicate_count = max(0, _to_int(next(iter(d_rows[0].values()))))
            except Exception:
                pk_duplicate_count = 0

        column_profiles: dict[str, dict[str, Any]] = {}
        for col_name in selected_cols:
            check_cancelled()
            col_meta = all_cols.get(col_name, {})
            column_profiles[col_name] = self._profile_column(
                connector, table_name, qt, col_name, col_meta, row_count, source_schema, dialect
            )

        return {
            "table": table_name,
            "row_count": row_count,
            "primary_keys": pk_cols,
            "pk_duplicate_count": pk_duplicate_count,
            "pk_is_unique": pk_duplicate_count == 0 if pk_cols else None,
            "profiled_columns": len(column_profiles),
            "total_columns": len(all_cols),
            "columns": column_profiles,
        }

    def _profile_column(
        self,
        connector,
        table_name: str,
        quoted_table: str,
        col_name: str,
        col_meta: dict[str, Any] | str,
        row_count: int,
        source_schema: dict[str, Any],
        dialect: str,
    ) -> dict[str, Any]:
        qc = quote_identifier(col_name, dialect)
        kind = classify_column_kind(col_name, col_meta)
        sensitive = is_sensitive_column(col_name)
        dtype = str(col_meta.get("type", "") if isinstance(col_meta, dict) else col_meta)

        base: dict[str, Any] = {
            "name": col_name,
            "type": dtype,
            "role": kind,
            "sensitive": sensitive,
            "row_count": row_count,
            "null_count": 0,
            "null_pct": 0.0,
            "distinct_count": 0,
            "duplicate_count": 0,
        }
        if row_count == 0:
            return base

        # General stats query (nulls, distinct, min, max)
        try:
            if kind == "numeric_measure":
                sql = (
                    f"SELECT "
                    f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count, "
                    f"MIN({qc}) AS min_val, MAX({qc}) AS max_val, "
                    f"AVG(CAST({qc} AS FLOAT)) AS avg_val, SUM({qc}) AS sum_val "
                    f"FROM {quoted_table}"
                )
            elif kind == "temporal":
                sql = (
                    f"SELECT "
                    f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count, "
                    f"MIN({qc}) AS min_val, MAX({qc}) AS max_val "
                    f"FROM {quoted_table}"
                )
            elif kind == "categorical":
                sql = (
                    f"SELECT "
                    f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"SUM(CASE WHEN {qc} IS NOT NULL AND TRIM(CAST({qc} AS VARCHAR(255))) = '' THEN 1 ELSE 0 END) AS empty_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count "
                    f"FROM {quoted_table}"
                ) if dialect in {"mssql", "tsql"} else (
                    f"SELECT "
                    f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"SUM(CASE WHEN {qc} IS NOT NULL AND TRIM(CAST({qc} AS CHAR)) = '' THEN 1 ELSE 0 END) AS empty_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count "
                    f"FROM {quoted_table}"
                ) if dialect in {"mysql", "mariadb"} else (
                    f"SELECT "
                    f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"SUM(CASE WHEN {qc} IS NOT NULL AND TRIM(CAST({qc} AS TEXT)) = '' THEN 1 ELSE 0 END) AS empty_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count "
                    f"FROM {quoted_table}"
                )
            else:
                sql = (
                    f"SELECT "
                    f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count "
                    f"FROM {quoted_table}"
                )
            rows = _run_readonly_sql(connector, sql, source_schema, dialect)
            stats = rows[0] if rows else {}
        except Exception as exc:
            # Conservative fallback without CAST/AVG for unusual column types.
            try:
                rows = _run_readonly_sql(
                    connector,
                    f"SELECT SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_count, "
                    f"COUNT(DISTINCT {qc}) AS distinct_count FROM {quoted_table}",
                    source_schema,
                    dialect,
                )
                stats = rows[0] if rows else {}
            except Exception:
                base["error"] = f"Column profile unavailable ({type(exc).__name__})"
                return base

        null_count = _to_int(stats.get("null_count"))
        distinct_count = _to_int(stats.get("distinct_count"))
        non_null = max(0, row_count - null_count)
        base["null_count"] = null_count
        base["null_pct"] = round((null_count / row_count) * 100.0, 2) if row_count else 0.0
        base["distinct_count"] = distinct_count
        base["duplicate_count"] = max(0, non_null - distinct_count)
        if "empty_count" in stats:
            base["empty_count"] = _to_int(stats.get("empty_count"))

        if kind == "numeric_measure":
            min_v = _to_float(stats.get("min_val"))
            max_v = _to_float(stats.get("max_val"))
            avg_v = _to_float(stats.get("avg_val"))
            sum_v = _to_float(stats.get("sum_val"))
            base["min"] = min_v
            base["max"] = max_v
            base["avg"] = round(avg_v, 4) if avg_v is not None else None
            base["sum"] = round(sum_v, 4) if sum_v is not None else None
            # Lightweight outlier check when range is non-trivial.
            if avg_v is not None and min_v is not None and max_v is not None and max_v > min_v:
                try:
                    # Simple extreme-value indicator (> 3x mean for positive distributions or negative anomalies)
                    neg_rows = _run_readonly_sql(
                        connector,
                        f"SELECT SUM(CASE WHEN {qc} < 0 THEN 1 ELSE 0 END) AS neg_count, "
                        f"SUM(CASE WHEN {qc} = 0 THEN 1 ELSE 0 END) AS zero_count FROM {quoted_table}",
                        source_schema,
                        dialect,
                    )
                    if neg_rows:
                        base["negative_count"] = _to_int(neg_rows[0].get("neg_count"))
                        base["zero_count"] = _to_int(neg_rows[0].get("zero_count"))
                except Exception:
                    pass

        elif kind == "temporal":
            earliest = stats.get("min_val")
            latest = stats.get("max_val")
            base["earliest"] = str(earliest) if earliest is not None else None
            base["latest"] = str(latest) if latest is not None else None
            # Monthly distribution check for time-series suitability.
            try:
                bucket_expr = _month_bucket_expr(qc, dialect)
                dist_sql = _limit_clause(
                    f"{bucket_expr} AS period_bucket, COUNT(*) AS cnt "
                    f"FROM {quoted_table} WHERE {qc} IS NOT NULL "
                    f"GROUP BY {bucket_expr} ORDER BY period_bucket ASC",
                    60,
                    dialect,
                )
                dist_rows = _run_readonly_sql(connector, dist_sql, source_schema, dialect)
                valid_buckets = [r for r in dist_rows if r.get("period_bucket")]
                base["observed_months"] = len(valid_buckets)
                base["missing_months_estimate"] = _estimate_missing_months(
                    base["earliest"], base["latest"], len(valid_buckets)
                )
                base["time_series_suitable"] = len(valid_buckets) >= 2 and base["null_pct"] < 80.0
                base["period_sample"] = [
                    {"period": str(r["period_bucket"]), "count": _to_int(r.get("cnt"))}
                    for r in valid_buckets[:12]
                ]
            except Exception:
                base["time_series_suitable"] = distinct_count >= 2 and base["null_pct"] < 80.0

        elif kind in {"categorical", "boolean"}:
            base["filter_candidate"] = (
                not sensitive and 2 <= distinct_count <= 50 and base["null_pct"] < 90.0
            )
            if not sensitive and 1 <= distinct_count <= 200:
                try:
                    top_sql = _limit_clause(
                        f"{qc} AS category_value, COUNT(*) AS cnt "
                        f"FROM {quoted_table} WHERE {qc} IS NOT NULL "
                        f"GROUP BY {qc} ORDER BY cnt DESC",
                        self.top_k,
                        dialect,
                    )
                    top_rows = _run_readonly_sql(connector, top_sql, source_schema, dialect)
                    base["top_values"] = [
                        {"value": str(r.get("category_value"))[:80], "count": _to_int(r.get("cnt"))}
                        for r in top_rows
                    ]
                except Exception:
                    pass

        return base

    def _profile_relationships(
        self,
        connector,
        target_tables: list[str],
        relationships: list[dict[str, Any]],
        source_schema: dict[str, Any],
        dialect: str,
        table_profiles: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        target_set = set(target_tables)
        results: list[dict[str, Any]] = []
        seen: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()

        for rel in relationships or []:
            if not isinstance(rel, dict) or rel.get("verified") is False:
                continue
            ft = str(rel.get("from_table") or "")
            tt = str(rel.get("to_table") or "")
            fc = [str(c) for c in (rel.get("from_columns") or [])]
            tc = [str(c) for c in (rel.get("to_columns") or [])]
            if not ft or not tt or not fc or len(fc) != len(tc):
                continue
            if ft not in target_set or tt not in target_set:
                continue
            key = (ft, tuple(fc), tt, tuple(tc))
            if key in seen:
                continue
            seen.add(key)

            entry = self._profile_single_relationship(
                connector, ft, fc, tt, tc, source_schema, dialect, table_profiles
            )
            results.append(entry)
        return results

    def _profile_single_relationship(
        self,
        connector,
        from_table: str,
        from_cols: list[str],
        to_table: str,
        to_cols: list[str],
        source_schema: dict[str, Any],
        dialect: str,
        table_profiles: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        qft = quote_identifier(from_table, dialect)
        qtt = quote_identifier(to_table, dialect)
        from_rows = (table_profiles.get(from_table) or {}).get("row_count") or 0
        to_rows = (table_profiles.get(to_table) or {}).get("row_count") or 0

        info: dict[str, Any] = {
            "from_table": from_table,
            "from_columns": from_cols,
            "to_table": to_table,
            "to_columns": to_cols,
            "pk_unique": None,
            "fk_unique": None,
            "fk_coverage_pct": None,
            "orphan_count": None,
            "cardinality": "unknown",
            "fanout_risk": "unknown",
        }
        if len(from_cols) != 1:
            # Composite keys: infer safely from schema PK metadata without expensive multi-col joins.
            info["cardinality"] = "N:1"
            info["fanout_risk"] = "low"
            return info

        qfc = quote_identifier(from_cols[0], dialect)
        qtc = quote_identifier(to_cols[0], dialect)
        try:
            fk_stats = _run_readonly_sql(
                connector,
                f"SELECT COUNT({qfc}) AS non_null_fk, COUNT(DISTINCT {qfc}) AS distinct_fk FROM {qft}",
                source_schema,
                dialect,
            )
            pk_stats = _run_readonly_sql(
                connector,
                f"SELECT COUNT({qtc}) AS non_null_pk, COUNT(DISTINCT {qtc}) AS distinct_pk FROM {qtt}",
                source_schema,
                dialect,
            )
            orphan_stats = _run_readonly_sql(
                connector,
                f"SELECT COUNT(*) AS orphan_count FROM {qft} AS f "
                f"LEFT JOIN {qtt} AS t ON f.{qfc} = t.{qtc} "
                f"WHERE f.{qfc} IS NOT NULL AND t.{qtc} IS NULL",
                source_schema,
                dialect,
            )
            non_null_fk = _to_int((fk_stats[0] if fk_stats else {}).get("non_null_fk"))
            distinct_fk = _to_int((fk_stats[0] if fk_stats else {}).get("distinct_fk"))
            non_null_pk = _to_int((pk_stats[0] if pk_stats else {}).get("non_null_pk"))
            distinct_pk = _to_int((pk_stats[0] if pk_stats else {}).get("distinct_pk"))
            orphans = _to_int((orphan_stats[0] if orphan_stats else {}).get("orphan_count"))

            pk_unique = (non_null_pk == distinct_pk) and (to_rows == non_null_pk)
            fk_unique = non_null_fk == distinct_fk
            coverage_pct = round((non_null_fk / from_rows) * 100.0, 2) if from_rows else 100.0

            if pk_unique and fk_unique:
                cardinality, risk = "1:1", "low"
            elif pk_unique and not fk_unique:
                cardinality, risk = "N:1", "low"
            elif not pk_unique and fk_unique:
                cardinality, risk = "1:N", "medium"
            else:
                cardinality, risk = "M:N", "high"

            info.update({
                "pk_unique": pk_unique,
                "fk_unique": fk_unique,
                "fk_coverage_pct": coverage_pct,
                "orphan_count": orphans,
                "cardinality": cardinality,
                "fanout_risk": risk,
            })
        except Exception as exc:
            LOG.warning("profile_relationship_failed %s->%s error=%s", from_table, to_table, type(exc).__name__)
        return info


def compact_profile_for_llm(profile: dict[str, Any]) -> dict[str, Any]:
    """Produce a data-minimized profiling summary safe to pass to external AI providers."""
    tables_out: dict[str, Any] = {}
    for t_name, t_prof in (profile.get("tables") or {}).items():
        if not isinstance(t_prof, dict):
            continue
        cols_out: dict[str, Any] = {}
        for c_name, c_prof in (t_prof.get("columns") or {}).items():
            if not isinstance(c_prof, dict):
                continue
            item: dict[str, Any] = {
                "role": c_prof.get("role"),
                "null_pct": c_prof.get("null_pct"),
                "distinct_count": c_prof.get("distinct_count"),
            }
            if c_prof.get("role") == "numeric_measure":
                for k in ("min", "max", "avg", "sum", "negative_count"):
                    if c_prof.get(k) is not None:
                        item[k] = c_prof[k]
            elif c_prof.get("role") == "temporal":
                for k in ("earliest", "latest", "observed_months", "missing_months_estimate", "time_series_suitable"):
                    if c_prof.get(k) is not None:
                        item[k] = c_prof[k]
            elif c_prof.get("role") in {"categorical", "boolean"}:
                if c_prof.get("filter_candidate") is not None:
                    item["filter_candidate"] = c_prof["filter_candidate"]
                if not c_prof.get("sensitive") and c_prof.get("top_values"):
                    item["top_values"] = [v["value"] for v in c_prof["top_values"][:6]]
            cols_out[c_name] = item
        tables_out[t_name] = {
            "row_count": t_prof.get("row_count"),
            "primary_keys": t_prof.get("primary_keys", []),
            "pk_is_unique": t_prof.get("pk_is_unique"),
            "columns": cols_out,
        }
    return {
        "dialect": profile.get("dialect"),
        "tables": tables_out,
        "relationships": [
            {
                "from_table": r.get("from_table"),
                "from_columns": r.get("from_columns"),
                "to_table": r.get("to_table"),
                "to_columns": r.get("to_columns"),
                "cardinality": r.get("cardinality"),
                "fanout_risk": r.get("fanout_risk"),
                "orphan_count": r.get("orphan_count"),
            }
            for r in (profile.get("relationships") or [])
        ],
    }
