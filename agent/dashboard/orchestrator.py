"""End-to-end BI Dashboard orchestrator reusing Atlas's existing SQL, verification, and ResultStore pipeline."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import re
import time
from typing import Any, Callable

from agent.cancellation import check_cancelled
from agent.dashboard.inspector import TargetedDataInspector
from agent.dashboard.intent import DashboardIntentResult
from agent.dashboard.planner import (
    DashboardPlanSpec,
    DashboardPlanner,
    DashboardWidgetPlan,
    build_minimized_schema_for_dashboard,
)
from agent.dashboard.profiler import (
    DynamicDataProfiler,
    _question_tokens,
    compact_profile_for_llm,
    is_sensitive_column,
    quote_identifier,
    select_relevant_tables,
)
from agent.runtime.result_store import ResultStore, ResultUnavailable
from agent.schemas import ChatResponse
from chart_contract import SUPPORTED_CHART_TYPES, validate_chart
from config import (
    ATLAS_DASHBOARD_INTERPRETATION_MAX_ROWS,
    ATLAS_DASHBOARD_MAX_CONCURRENCY,
    ATLAS_DASHBOARD_MAX_WIDGETS,
)
from memory.dashboard_store import DashboardAccessError, DashboardStore
from web_api.formatters import column_semantics as infer_col_semantics, resolve_widget_column_semantics

LOG = logging.getLogger("atlas.dashboard.orchestrator")
PERF_LOG = logging.getLogger("atlas.performance")


def _select_source_for_dashboard(
    question: str,
    schema: dict[str, Any],
    preferred_source_id: str | None = None,
) -> tuple[str, dict[str, Any], str]:
    """Dynamically pick the best connected SQL or spreadsheet source for a dashboard request.

    Returns (source_id, source_schema_dict, kind['sql'|'excel']).
    """
    sql_dbs = (schema.get("sql") or {}).get("databases") or {}
    excel_sources = schema.get("excel") or {}

    if preferred_source_id:
        if preferred_source_id in sql_dbs:
            return preferred_source_id, sql_dbs[preferred_source_id], "sql"
        if preferred_source_id in excel_sources:
            src = excel_sources[preferred_source_id]
            return preferred_source_id, _excel_as_sql_schema(preferred_source_id, src), "excel"

    candidates: list[tuple[float, str, dict[str, Any], str]] = []
    q_tokens = _question_tokens(question)

    for db_id, db_meta in sql_dbs.items():
        if not isinstance(db_meta, dict) or not (db_meta.get("tables") or {}):
            continue
        score = 1.0  # slight preference for structured multi-table SQL if tied
        label_tokens = set(re.findall(r"[a-zA-Z0-9]+", f"{db_meta.get('label', '')} {db_meta.get('database_name', '')}".casefold()))
        score += 5.0 * len(q_tokens & label_tokens)
        for t_name, t_meta in (db_meta.get("tables") or {}).items():
            t_tokens = set(re.findall(r"[a-zA-Z0-9]+", str(t_name).casefold()))
            score += 3.0 * len(q_tokens & t_tokens)
            for c_name in (t_meta.get("columns") or {}):
                c_tokens = set(re.findall(r"[a-zA-Z0-9]+", str(c_name).casefold()))
                score += 1.5 * len(q_tokens & c_tokens)
        score += min(3.0, 0.3 * len(db_meta.get("tables") or {}))
        candidates.append((score, str(db_id), db_meta, "sql"))

    for sheet_id, sheet_meta in excel_sources.items():
        if not isinstance(sheet_meta, dict) or not (sheet_meta.get("columns") or {}):
            continue
        score = 0.5
        s_tokens = set(re.findall(r"[a-zA-Z0-9]+", str(sheet_id).casefold()))
        score += 5.0 * len(q_tokens & s_tokens)
        for c_name in (sheet_meta.get("columns") or {}):
            c_tokens = set(re.findall(r"[a-zA-Z0-9]+", str(c_name).casefold()))
            score += 1.5 * len(q_tokens & c_tokens)
        candidates.append((score, str(sheet_id), _excel_as_sql_schema(str(sheet_id), sheet_meta), "excel"))

    if not candidates:
        raise ValueError("No connected database or uploaded spreadsheet is available for dashboard generation.")

    candidates.sort(key=lambda item: (-item[0], item[1]))
    _, best_id, best_schema, best_kind = candidates[0]
    return best_id, best_schema, best_kind


def _excel_as_sql_schema(source_id: str, sheet_meta: dict[str, Any]) -> dict[str, Any]:
    cols = {}
    for c_name, c_info in (sheet_meta.get("columns") or {}).items():
        if isinstance(c_info, dict):
            cols[str(c_name)] = dict(c_info)
        else:
            cols[str(c_name)] = {"type": str(c_info or "TEXT"), "nullable": True, "pk": False}
    return {
        "database_id": source_id,
        "database_name": source_id,
        "label": source_id,
        "dialect": "sqlite",
        "parameter_style": "named",
        "tables": {source_id: {"columns": cols, "name": source_id}},
        "relationships": [],
    }


def _scope_sql_generation_schema(
    full_schema: dict[str, Any],
    source_id: str,
    source_schema: dict[str, Any],
    kind: str,
    tables_to_keep: list[str] | None = None,
) -> dict[str, Any]:
    """Minimize the schema payload sent to the SQL provider to ONLY the target source and relevant tables."""
    minimized = build_minimized_schema_for_dashboard(source_schema, tables_to_keep or [])
    if kind == "sql":
        return {
            "sql": {
                "databases": {
                    source_id: {
                        **minimized,
                        "database_id": source_id,
                        "parameter_style": source_schema.get("parameter_style", "named"),
                    }
                }
            },
            "excel": {},
        }
    excel_cols = (minimized.get("tables") or {}).get(source_id, {}).get("columns") or {}
    return {
        "sql": {"databases": {}},
        "excel": {
            source_id: {
                "source": source_id,
                "columns": excel_cols,
            }
        },
    }


def _match_widget_by_text(widgets: list[dict[str, Any]], text: str) -> dict[str, Any] | None:
    """Dynamically find which existing widget a user's follow-up refers to."""
    if not widgets:
        return None
    q_tokens = _question_tokens(text)
    lower = text.casefold()
    wants_kpi = bool(re.search(r"\b(?:kpi|card|metric)\b", lower))
    wants_table = bool(re.search(r"\btable\b", lower))
    wants_chart = bool(re.search(r"\b(?:chart|graph|plot|trend|line|bar|pie|donut)\b", lower))

    best: tuple[float, int, dict[str, Any]] | None = None
    for idx, w in enumerate(widgets):
        score = 0.0
        w_text = f"{w.get('title', '')} {w.get('question', '')} {w.get('id', '')}".casefold()
        w_tokens = set(re.findall(r"[a-zA-Z0-9]+", w_text))
        score += 4.0 * len(q_tokens & w_tokens)
        wt = w.get("widget_type")
        if wants_kpi and wt == "kpi":
            score += 2.0
        elif wants_table and wt == "table":
            score += 2.0
        elif wants_chart and wt == "chart":
            score += 1.5
        if best is None or score > best[0]:
            best = (score, idx, w)
    if best and best[0] > 0:
        return best[2]
    # Fallback by widget type if demonstrative ("this KPI", "this chart")
    if wants_kpi:
        return next((w for w in widgets if w.get("widget_type") == "kpi"), widgets[0])
    if wants_table:
        return next((w for w in widgets if w.get("widget_type") == "table"), widgets[-1])
    if wants_chart:
        return next((w for w in widgets if w.get("widget_type") == "chart"), widgets[0])
    return widgets[0]


def _format_filter_instructions(filters: list[dict[str, Any]]) -> list[str]:
    """Convert active user-selected filters into clear parameterized filter constraints."""
    clauses: list[str] = []
    for f in filters or []:
        if not isinstance(f, dict):
            continue
        val = f.get("value")
        if val is None or val == "" or val == {} or val == []:
            continue
        table = f.get("table")
        col = f.get("column")
        if not table or not col:
            continue
        if f.get("filter_type") == "date_range" and isinstance(val, dict):
            start, end = val.get("from"), val.get("to")
            if start and end:
                clauses.append(f"Filter {table}.{col} between {start} and {end} (use bound parameters).")
            elif start:
                clauses.append(f"Filter {table}.{col} >= {start} (use bound parameter).")
            elif end:
                clauses.append(f"Filter {table}.{col} <= {end} (use bound parameter).")
        elif isinstance(val, list):
            items = [v for v in val if v not in (None, "")]
            if items:
                clauses.append(f"Filter {table}.{col} IN {items!r} (use bound parameters).")
        else:
            clauses.append(f"Filter {table}.{col} = {val!r} (use bound parameter).")
    return clauses


def _normalize_filter_value(f: dict[str, Any]) -> Any:
    val = f.get("value")
    if val is None or val == "" or val == {} or val == []:
        return None
    if f.get("filter_type") == "date_range" and isinstance(val, dict):
        start = str(val.get("from") or "").strip() or None
        end = str(val.get("to") or "").strip() or None
        if not start and not end:
            return None
        if start and end and start > end:
            return None  # Invalid inverted range; ignored safely
        return {"from": start, "to": end}
    if isinstance(val, list):
        cleaned = sorted({str(v).strip() for v in val if v is not None and str(v).strip()})
        return cleaned or None
    text = str(val).strip()
    return text or None


def normalize_filters_for_cache(filters: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return deterministic, normalized active filter specs for cache keys and change diffs."""
    out = []
    for f in filters or []:
        if not isinstance(f, dict):
            continue
        norm_val = _normalize_filter_value(f)
        if norm_val is None:
            continue
        out.append({
            "id": str(f.get("id") or ""),
            "table": str(f.get("table") or "").casefold(),
            "column": str(f.get("column") or "").casefold(),
            "filter_type": str(f.get("filter_type") or "category"),
            "value": norm_val,
        })
    out.sort(key=lambda item: (item["table"], item["column"], item["id"]))
    return out


def diff_changed_filter_ids(
    previous_filters: list[dict[str, Any]] | None,
    next_filters: list[dict[str, Any]] | None,
) -> set[str]:
    """Identify which filter IDs actually changed value between two filter states."""
    prev_map = {str(f.get("id") or ""): _normalize_filter_value(f) for f in (previous_filters or []) if isinstance(f, dict)}
    next_map = {str(f.get("id") or ""): _normalize_filter_value(f) for f in (next_filters or []) if isinstance(f, dict)}
    all_ids = set(prev_map) | set(next_map)
    return {fid for fid in all_ids if fid and prev_map.get(fid) != next_map.get(fid)}


def _extract_sql_physical_tables(sql: str | None, source_schema: dict[str, Any], dialect: str) -> set[str]:
    """Extract canonical physical table names referenced anywhere in a widget's SQL (outer + CTEs)."""
    declared = {str(t).casefold(): str(t) for t in (source_schema.get("tables") or {})}
    if not sql or not declared:
        return set()
    try:
        import sqlglot
        from sqlglot import exp
        from security.sql_validator import sql_for_parsing

        read_d = {"mssql": "tsql", "mysql": "mysql", "mariadb": "mysql", "sqlite": "sqlite", "postgresql": "postgres"}.get(dialect, dialect)
        tree = sqlglot.parse_one(sql_for_parsing(sql, parameter_style="named"), read=read_d)
        cte_names = {str(c.alias).casefold() for c in tree.find_all(exp.CTE) if c.alias}
        found: set[str] = set()
        for t in tree.find_all(exp.Table):
            if not t.name:
                continue
            if not t.db and t.name.casefold() in cte_names:
                continue
            t_key = f"{t.db}.{t.name}".casefold() if t.db else t.name.casefold()
            if t_key in declared:
                found.add(declared[t_key])
            elif t.name.casefold() in declared:
                found.add(declared[t.name.casefold()])
        return found
    except Exception:
        return set()


def _verified_parent_fk_path(
    child_tables: set[str],
    parent_table: str,
    source_schema: dict[str, Any],
) -> tuple[str, str, str] | None:
    """Find a verified single-column N:1 FK (child_table, child_fk_col, parent_pk_col) to `parent_table`."""
    target_cf = str(parent_table).casefold()
    child_cf = {c.casefold(): c for c in child_tables}
    for rel in (source_schema.get("relationships") or []):
        if not isinstance(rel, dict) or rel.get("verified") is False:
            continue
        ft = str(rel.get("from_table") or "")
        tt = str(rel.get("to_table") or "")
        fc = rel.get("from_columns") or []
        tc = rel.get("to_columns") or []
        if len(fc) == 1 and len(tc) == 1 and tt.casefold() == target_cf and ft.casefold() in child_cf:
            return child_cf[ft.casefold()], str(fc[0]), str(tc[0])
    return None


def resolve_widget_filter_dependencies(
    widgets: list[dict[str, Any]],
    filters: list[dict[str, Any]],
    source_schema: dict[str, Any] | None,
    dialect: str = "sqlite",
) -> dict[str, list[str]]:
    """Dynamically map each widget_id -> list of dashboard filter_ids that affect it."""
    deps: dict[str, list[str]] = {}
    declared_tables = (source_schema or {}).get("tables") or {}
    single_table_source = len(declared_tables) == 1
    for w in widgets or []:
        wid = str(w.get("id") or "")
        w_tables = _extract_sql_physical_tables(w.get("sql"), source_schema or {}, dialect)
        if not w_tables:
            cfg_tables = (w.get("config") or {}).get("tables_used") or []
            w_tables = {str(t) for t in cfg_tables if str(t)}
        w_tables_cf = {t.casefold() for t in w_tables}

        matched: list[str] = []
        for f in filters or []:
            if not isinstance(f, dict) or not f.get("id"):
                continue
            f_table = str(f.get("table") or "")
            if not f_table:
                continue
            if single_table_source or f_table.casefold() in w_tables_cf:
                matched.append(str(f["id"]))
            elif source_schema and w_tables and _verified_parent_fk_path(w_tables, f_table, source_schema):
                matched.append(str(f["id"]))
        deps[wid] = matched
    return deps


def _build_predicate_for_filter(
    q_ref: str,
    f: dict[str, Any],
    norm_val: Any,
    dialect: str,
) -> tuple[str, list[Any]] | None:
    """Build a parameterized SQL predicate fragment with temporary `__P__` slots."""
    if norm_val is None:
        return None
    if f.get("filter_type") == "date_range" and isinstance(norm_val, dict):
        parts: list[str] = []
        vals: list[Any] = []
        if norm_val.get("from"):
            parts.append(f"{q_ref} >= __P__")
            vals.append(str(norm_val["from"]))
        if norm_val.get("to"):
            parts.append(f"{q_ref} <= __P__")
            vals.append(str(norm_val["to"]))
        return (" AND ".join(parts), vals) if parts else None
    if isinstance(norm_val, list):
        placeholders = ", ".join("__P__" for _ in norm_val)
        return (f"{q_ref} IN ({placeholders})", list(norm_val))
    return (f"{q_ref} = __P__", [norm_val])


def _inject_where_into_select_sql(select_sql: str, predicate_sql: str) -> str:
    """Safely inject `predicate_sql` into a single SELECT clause (before GROUP BY/HAVING/ORDER BY/LIMIT)."""
    # Find top-level WHERE and tail keywords outside parentheses/quotes.
    depth = 0
    in_sq = False
    in_dq = False
    where_span: tuple[int, int] | None = None
    tail_pos: int | None = None
    i = 0
    n = len(select_sql)
    while i < n:
        ch = select_sql[i]
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if in_sq or in_dq:
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            rem = select_sql[i:]
            if where_span is None:
                m_w = re.match(r"WHERE\b", rem, re.I)
                if m_w and (i == 0 or not select_sql[i - 1].isalnum()):
                    where_span = (i, i + m_w.end())
                    i += m_w.end()
                    continue
            m_t = re.match(r"(?:GROUP\s+BY|HAVING|ORDER\s+BY|LIMIT|OFFSET|FETCH|UNION|INTERSECT|EXCEPT)\b", rem, re.I)
            if m_t and (i == 0 or not select_sql[i - 1].isalnum()):
                tail_pos = i
                break
        i += 1

    end_pos = tail_pos if tail_pos is not None else n
    if where_span is not None and where_span[1] <= end_pos:
        before = select_sql[:where_span[1]]
        existing = select_sql[where_span[1]:end_pos].strip()
        after = select_sql[end_pos:]
        return f"{before} ({existing}) AND {predicate_sql} {after}".strip()
    return f"{select_sql[:end_pos].rstrip()} WHERE {predicate_sql} {select_sql[end_pos:].lstrip()}".strip()


def _renumber_named_params(sql_with_markers: str, old_params: list[Any], inserted_params: list[Any]) -> tuple[str, list[Any]]:
    """Renumber all `:pN` and `__P__` placeholders in strict occurrence order `:p0, :p1, ...`."""
    # Match either existing :pN or newly inserted __P__ outside single quotes.
    token_re = re.compile(r"'(?:''|[^'])*'|(?<!:):p(\d+)\b|__P__")
    final_params: list[Any] = []
    ins_iter = iter(inserted_params)

    def repl(match: re.Match) -> str:
        text = match.group(0)
        if text.startswith("'"):
            return text
        if text == "__P__":
            val = next(ins_iter)
        else:
            idx = int(match.group(1))
            val = old_params[idx] if 0 <= idx < len(old_params) else None
        out = f":p{len(final_params)}"
        final_params.append(val)
        return out

    rewritten = token_re.sub(repl, sql_with_markers)
    return rewritten, final_params


def _split_cte_bodies(sql: str) -> list[tuple[int, int, str]] | None:
    """Locate (start, end, body_sql) spans for each CTE body and the outer SELECT of a WITH query."""
    m = re.match(r"^\s*WITH\s+(?:RECURSIVE\s+)?", sql, re.I)
    if not m:
        return None
    i = m.end()
    n = len(sql)
    spans: list[tuple[int, int, str]] = []
    while i < n:
        # Expect `cte_name AS (`
        m_head = re.match(r"\s*(?:\[[^\]]+\]|`[^`]+`|\"[^\"]+\"|[a-zA-Z_][\w$]*)\s*(?:\([^)]*\))?\s+AS\s*\(", sql[i:], re.I)
        if not m_head:
            return None
        body_start = i + m_head.end()
        depth = 1
        j = body_start
        in_sq = False
        while j < n and depth > 0:
            ch = sql[j]
            if ch == "'":
                in_sq = not in_sq
            elif not in_sq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            j += 1
        if depth != 0:
            return None
        body_end = j - 1
        spans.append((body_start, body_end, sql[body_start:body_end]))
        i = j
        while i < n and sql[i].isspace():
            i += 1
        if i < n and sql[i] == ",":
            i += 1
            continue
        break
    # Outer SELECT span
    outer_start = i
    if outer_start < n:
        spans.append((outer_start, n, sql[outer_start:n]))
    return spans


def _build_predicates_for_select_body(
    select_sql: str,
    active_filters: list[dict[str, Any]],
    source_schema: dict[str, Any],
    dialect: str,
) -> tuple[list[str], list[Any]]:
    """Build parameterized predicates applicable to a single SELECT body (direct table or N:1 EXISTS semi-join)."""
    import sqlglot
    from sqlglot import exp
    from security.sql_validator import sql_for_parsing

    read_d = {"mssql": "tsql", "mysql": "mysql", "mariadb": "mysql", "sqlite": "sqlite", "postgresql": "postgres"}.get(dialect, dialect)
    tree = sqlglot.parse_one(sql_for_parsing(select_sql, parameter_style="named"), read=read_d)
    if not isinstance(tree, exp.Select):
        return [], []

    declared = (source_schema.get("tables") or {})
    declared_cf = {str(t).casefold(): str(t) for t in declared}

    # Direct physical tables in THIS select's FROM / JOIN (not nested subqueries).
    direct_tables: dict[str, str] = {}  # canon_table_cf -> alias_or_name
    from_node = tree.args.get("from_") or tree.args.get("from")
    for node in [from_node] + list(tree.args.get("joins") or []):
        if node is None:
            continue
        tbl = node.this if hasattr(node, "this") else None
        if isinstance(tbl, exp.Table) and tbl.name:
            t_key = f"{tbl.db}.{tbl.name}".casefold() if tbl.db else tbl.name.casefold()
            canon = declared_cf.get(t_key) or declared_cf.get(tbl.name.casefold())
            if canon:
                direct_tables[canon.casefold()] = tbl.alias_or_name

    direct_canon_set = {declared_cf[k] for k in direct_tables if k in declared_cf}
    predicates: list[str] = []
    params: list[Any] = []

    for f in active_filters:
        norm_val = _normalize_filter_value(f)
        if norm_val is None:
            continue
        t_name = str(f.get("table") or "")
        c_name = str(f.get("column") or "")
        canon_t = declared_cf.get(t_name.casefold())
        if not canon_t:
            continue
        t_cols = (declared.get(canon_t) or {}).get("columns") or {}
        actual_col = next((col for col in t_cols if str(col).casefold() == c_name.casefold()), None)
        if not actual_col:
            continue

        t_alias = direct_tables.get(canon_t.casefold())
        if t_alias:
            q_ref = f"{quote_identifier(t_alias, dialect)}.{quote_identifier(actual_col, dialect)}"
            built = _build_predicate_for_filter(q_ref, f, norm_val, dialect)
            if built:
                predicates.append(built[0])
                params.extend(built[1])
        elif direct_canon_set:
            # Verified 1-hop N:1 parent filter via fanout-free EXISTS semi-join!
            fk_path = _verified_parent_fk_path(direct_canon_set, canon_t, source_schema)
            if fk_path:
                child_t, child_fk, parent_pk = fk_path
                child_alias = direct_tables.get(child_t.casefold())
                if child_alias:
                    p_alias = "_af_p"
                    q_parent = quote_identifier(canon_t, dialect)
                    q_p_ref = f"{p_alias}.{quote_identifier(actual_col, dialect)}"
                    built = _build_predicate_for_filter(q_p_ref, f, norm_val, dialect)
                    if built:
                        exists_sql = (
                            f"EXISTS (SELECT 1 FROM {q_parent} AS {p_alias} "
                            f"WHERE {p_alias}.{quote_identifier(parent_pk, dialect)} = "
                            f"{quote_identifier(child_alias, dialect)}.{quote_identifier(child_fk, dialect)} "
                            f"AND {built[0]})"
                        )
                        predicates.append(exists_sql)
                        params.extend(built[1])
    return predicates, params


def _inject_filters_into_sql(
    sql: str,
    parameters: list[Any],
    filters: list[dict[str, Any]],
    source_schema: dict[str, Any],
    dialect: str,
) -> tuple[str, list[Any]] | None:
    """Safely inject parameterized WHERE predicates into single-SELECT or WITH CTE widget queries.

    Only applies filters relevant to tables (or verified 1-hop N:1 parents) referenced in the query.
    Unrelated filters are ignored cleanly without triggering LLM regeneration.
    """
    active = [f for f in (filters or []) if isinstance(f, dict) and _normalize_filter_value(f) is not None]
    if not active:
        return sql, list(parameters or [])
    try:
        old_params = list(parameters or [])
        if re.match(r"^\s*WITH\b", sql, re.I):
            spans = _split_cte_bodies(sql)
            if not spans:
                return None
            # Build replacements in order so inserted_params align with left-to-right occurrence order.
            pieces: list[str] = []
            inserted_params: list[Any] = []
            cursor = 0
            any_injected = False
            for start, end, body in spans:
                pieces.append(sql[cursor:start])
                preds, pvals = _build_predicates_for_select_body(body, active, source_schema, dialect)
                if preds:
                    pieces.append(_inject_where_into_select_sql(body, " AND ".join(preds)))
                    inserted_params.extend(pvals)
                    any_injected = True
                else:
                    pieces.append(body)
                cursor = end
            pieces.append(sql[cursor:])
            if not any_injected:
                return sql, old_params
            return _renumber_named_params("".join(pieces), old_params, inserted_params)

        preds, pvals = _build_predicates_for_select_body(sql, active, source_schema, dialect)
        if not preds:
            return sql, old_params
        marked_sql = _inject_where_into_select_sql(sql, " AND ".join(preds))
        return _renumber_named_params(marked_sql, old_params, pvals)
    except Exception:
        return None


def _summarize_dashboard_answer(spec_title: str, widgets: list[dict[str, Any]], action: str = "created") -> str:
    """Grounded, deterministic executive summary without leaking raw rows or internal SQL."""
    succeeded = [w for w in widgets if w.get("status") in {"ready", "empty"}]
    failed = [w for w in widgets if w.get("status") == "error"]
    kpi_snippets = []
    for w in succeeded:
        kpi_rows = w.get("display_rows") or w.get("rows") or []
        if w.get("widget_type") == "kpi" and kpi_rows:
            row = kpi_rows[0]
            if isinstance(row, dict) and row:
                first_pair = next(((k, v) for k, v in row.items() if v is not None), None)
                if first_pair is not None:
                    col_k, first_val = first_pair
                    fmt_val = DashboardOrchestrator._format_business_value(first_val, str(col_k), w.get("column_semantics"))
                    kpi_snippets.append(f"**{w['title']}**: {fmt_val}")
    verb = {
        "created": "Created",
        "modified": "Updated",
        "refreshed": "Refreshed",
        "retrieved": "Reopened",
    }.get(action, "Prepared")
    parts = [f"{verb} **{spec_title}** with {len(succeeded)} active widget(s)."]
    if kpi_snippets:
        parts.append("Highlights: " + " · ".join(kpi_snippets[:4]) + ".")
    if failed:
        parts.append(
            f"{len(failed)} widget(s) could not be populated and can be retried individually without affecting the rest of the dashboard."
        )
    return " ".join(parts)


class DashboardOrchestrator:
    """Coordinates intent execution, profiling, planning, SQL execution, persistence, and follow-ups."""

    def __init__(self, pipeline, store: DashboardStore | None = None, result_store: ResultStore | None = None, *, rates=None):
        self.pipeline = pipeline
        self.store = store or DashboardStore()
        self.result_store = result_store or ResultStore()
        self.rates = rates
        self.profiler = DynamicDataProfiler(store=self.store)
        self.inspector = TargetedDataInspector()
        self.planner = DashboardPlanner(provider=getattr(pipeline, "sql_provider", None))

    def _connector_for_source(self, source_id: str, kind: str):
        if kind == "sql":
            conn = (self.pipeline.sql_connectors or {}).get(source_id)
            if conn is None:
                raise ValueError("Selected database is no longer connected.")
            return conn, False
        from agent.gemini_qwen_pipeline import _DataFrameSQLiteConnector
        frame = (self.pipeline.excel_sources or {}).get(source_id)
        if frame is None:
            raise ValueError("Selected spreadsheet is no longer available.")
        return _DataFrameSQLiteConnector(source_id, frame), True

    def _source_storage_key(self, owner: str, source_id: str, source_schema: dict[str, Any], kind: str) -> str:
        from agent.schema_understanding import _source_storage_key
        return _source_storage_key(str(owner), kind, str(source_id), source_schema)

    def _progress(self, callback: Callable | None, stage: str, friendly_message: str) -> None:
        LOG.info("dashboard_stage=%s message=%s", stage, friendly_message)
        if callback:
            callback("dashboard", stage, friendly_message)

    # =========================================================
    # MAIN CHAT ENTRYPOINT
    # =========================================================

    def handle_request(
        self,
        intent: DashboardIntentResult,
        question: str,
        schema: dict[str, Any],
        *,
        owner: str = "local",
        chat_id: int | None = None,
        request_id: str | None = None,
        callback: Callable | None = None,
        conversation: list[dict] | None = None,
        intent_ms: float | None = None,
    ) -> tuple[ChatResponse, dict[str, Any], dict[str, Any]]:
        started = time.perf_counter()
        user_id = self._parse_user_id(owner)

        if intent.intent == "dashboard_retrieve":
            return self._handle_retrieve(intent, user_id, chat_id, callback, started)
        if intent.intent == "dashboard_refresh":
            return self._handle_refresh_chat(intent, user_id, chat_id, schema, callback, started)
        if intent.intent == "dashboard_explain":
            return self._handle_explain(
                intent, question, user_id, chat_id, callback, started,
                conversation=conversation, intent_ms=intent_ms,
            )
        if intent.intent == "dashboard_modify":
            return self._handle_modify(intent, question, user_id, chat_id, schema, callback, started)
        return self._handle_create(question, user_id, chat_id, request_id, schema, callback, started)

    @staticmethod
    def _parse_user_id(owner: str) -> int:
        try:
            return int(str(owner))
        except (TypeError, ValueError):
            return 0

    def _resolve_active_dashboard(self, intent: DashboardIntentResult, user_id: int, chat_id: int | None) -> dict[str, Any] | None:
        if intent.target_dashboard_id:
            try:
                return self.store.get_dashboard(intent.target_dashboard_id, user_id)
            except (DashboardAccessError, KeyError):
                return None
        if chat_id is not None:
            return self.store.get_latest_for_chat(chat_id, user_id)
        return None

    # =========================================================
    # CREATE DASHBOARD
    # =========================================================

    def _handle_create(
        self,
        question: str,
        user_id: int,
        chat_id: int | None,
        request_id: str | None,
        schema: dict[str, Any],
        callback: Callable | None,
        started: float,
    ) -> tuple[ChatResponse, dict[str, Any], dict[str, Any]]:
        # Idempotency check: if this request_id already created a dashboard for this user, return it.
        if request_id:
            existing_list = self.store.list_dashboards(user_id, chat_id=chat_id)
            for item in existing_list:
                try:
                    full = self.store.get_dashboard(item["dashboard_id"], user_id)
                    if full.get("definition", {}).get("request_id") == str(request_id):
                        hydrated = self.hydrate_dashboard(full, user_id)
                        answer = _summarize_dashboard_answer(hydrated["title"], hydrated["widgets"], action="retrieved")
                        timing = {"dashboard_idempotent_hit": True, "total_seconds": time.perf_counter() - started}
                        return ChatResponse(answer=answer), self._wrap_chat_result(hydrated, answer, timing), timing
                except Exception:
                    continue

        self._progress(callback, "analyzing", "Analyzing data...")
        source_id, source_schema, kind = _select_source_for_dashboard(question, schema)
        source_key = self._source_storage_key(str(user_id), source_id, source_schema, kind)
        relevant_tables = select_relevant_tables(question, source_schema, max_tables=self.profiler.max_tables)

        # Selective data profiling + targeted inspection
        prof_started = time.perf_counter()
        connector, ephemeral = self._connector_for_source(source_id, kind)
        try:
            profile = self.profiler.profile_source(
                connector,
                source_schema,
                question=question,
                owner_scope=str(user_id),
                source_key=source_key,
                tables=relevant_tables,
            )
            inspection = self.inspector.inspect_if_needed(connector, source_schema, profile, question)
        finally:
            if ephemeral:
                connector.connection.close()
        prof_ms = round((time.perf_counter() - prof_started) * 1000)

        # Ask for clarification if data cannot safely support a dashboard.
        clar = inspection.get("clarification")
        if isinstance(clar, dict) and clar.get("needed"):
            msg = str(clar.get("question") or "Please clarify which metrics or tables you would like in the dashboard.")
            timing = {"dashboard_profiling_ms": prof_ms, "total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=msg), {
                "rows": [],
                "columns": [],
                "row_count": 0,
                "answer": msg,
                "clarification": {"id": request_id or "dashboard", "questions": [msg]},
                "performance": timing,
            }, timing

        # Dynamic dashboard planning (strip display-currency directives so SQL always queries native source amounts!)
        self._progress(callback, "planning", "Preparing dashboard...")
        plan_started = time.perf_counter()
        from web_api.currency import strip_currency_instructions
        planning_question = strip_currency_instructions(question)
        self.planner.provider = getattr(self.pipeline, "sql_provider", None)
        plan_spec: DashboardPlanSpec = self.planner.plan_create(
            planning_question, source_id, source_schema, profile, inspection=inspection
        )
        plan_ms = round((time.perf_counter() - plan_started) * 1000)

        # Execute each widget through existing verified Atlas SQL pipeline
        self._progress(callback, "generating", "Generating visualizations...")
        exec_started = time.perf_counter()
        executed_widgets = self._execute_widget_plans(
            plan_spec.widgets,
            source_id=source_id,
            source_schema=source_schema,
            kind=kind,
            full_schema=schema,
            profile=profile,
            active_filters=[],
            owner=str(user_id),
            scope=f"dashboard:{chat_id or 'new'}",
        )
        exec_ms = round((time.perf_counter() - exec_started) * 1000)

        self._progress(callback, "loading", "Loading dashboard...")
        # Keep only relevant filters (date ranges, or category filters with actual choices)
        filters_payload = [
            f.model_dump() for f in plan_spec.filters
            if f.filter_type == "date_range" or len(f.options) >= 2
        ]
        # Order widgets in BI hierarchy: KPIs first, charts next, tables last.
        rank = {"kpi": 0, "chart": 1, "table": 2}
        executed_widgets.sort(key=lambda w: rank.get(str(w.get("widget_type")), 1))
        layout_payload = [{"id": w["id"], **(w.get("layout") or {})} for w in executed_widgets]
        definition_payload = {
            "request_id": request_id,
            "prompt": question,
            "source_id": source_id,
            "source_kind": kind,
            "plan": plan_spec.model_dump(),
        }

        persisted = self.store.create_dashboard(
            owner_user_id=user_id,
            title=plan_spec.title,
            description=plan_spec.description,
            source_ids=[source_id],
            definition=definition_payload,
            widgets=executed_widgets,
            filters=filters_payload,
            layout=layout_payload,
            chat_id=chat_id,
            request_id=request_id,
        )
        succeeded_count = sum(1 for w in executed_widgets if w.get("status") in {"ready", "empty"})
        failed_count = sum(1 for w in executed_widgets if w.get("status") == "error")
        self.store.record_refresh(
            persisted["dashboard_id"],
            user_id,
            status="partial" if failed_count and succeeded_count else ("failed" if failed_count and not succeeded_count else "completed"),
            widgets_succeeded=succeeded_count,
            widgets_failed=failed_count,
            duration_ms=exec_ms,
        )

        # Attach hydrated rows and dynamic filter dependencies directly to response payload
        dashboard_payload = self._merge_persisted_with_runtime(persisted, executed_widgets)
        dep_map = resolve_widget_filter_dependencies(
            dashboard_payload["widgets"], dashboard_payload.get("filters") or [], source_schema, str(source_schema.get("dialect") or "sqlite")
        )
        for w in dashboard_payload["widgets"]:
            w["affected_filter_ids"] = dep_map.get(str(w.get("id")), [])
        # Apply active display currency (explicit request or default ATLAS_DEFAULT_CURRENCY)
        # so every widget (KPIs, charts, summary tables) is currency-consistent on initial render.
        from config import ATLAS_DEFAULT_CURRENCY
        from web_api.currency import _extract_currency_from_text, requested_rate_date as _req_rate_date
        init_curr = _extract_currency_from_text(question)
        init_date = _req_rate_date(question)
        effective_curr = init_curr or ATLAS_DEFAULT_CURRENCY
        if init_curr:
            self.store.set_user_currency_preference(persisted["dashboard_id"], user_id, init_curr, rate_date=init_date)
        dashboard_payload = self.apply_dashboard_currency(
            dashboard_payload, effective_curr, rate_date=init_date, question=question
        )
        answer = _summarize_dashboard_answer(dashboard_payload["title"], dashboard_payload["widgets"], action="created")
        total_seconds = time.perf_counter() - started
        timing = {
            "dashboard_stage": "create",
            "dashboard_profiling_ms": prof_ms,
            "dashboard_planning_ms": plan_ms,
            "dashboard_execution_ms": exec_ms,
            "widgets_total": len(executed_widgets),
            "widgets_succeeded": succeeded_count,
            "widgets_failed": failed_count,
            "total_seconds": total_seconds,
            "total_ms": round(total_seconds * 1000),
        }
        PERF_LOG.info(
            "dashboard_created dashboard_id=%s widgets=%d succeeded=%d failed=%d profile_ms=%d plan_ms=%d exec_ms=%d total_ms=%d",
            persisted["dashboard_id"], len(executed_widgets), succeeded_count, failed_count, prof_ms, plan_ms, exec_ms, timing["total_ms"],
        )
        return ChatResponse(answer=answer), self._wrap_chat_result(dashboard_payload, answer, timing), timing

    # =========================================================
    # MODIFY, REFRESH, RETRIEVE, EXPLAIN FOLLOW-UPS
    # =========================================================

    def _handle_retrieve(
        self,
        intent: DashboardIntentResult,
        user_id: int,
        chat_id: int | None,
        callback: Callable | None,
        started: float,
    ) -> tuple[ChatResponse, dict[str, Any], dict[str, Any]]:
        self._progress(callback, "loading", "Loading dashboard...")
        dash = self._resolve_active_dashboard(intent, user_id, chat_id)
        if dash is None:
            msg = "There is no saved dashboard in this conversation yet. Ask me to build a dashboard to create one."
            timing = {"total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=msg), {"rows": [], "columns": [], "row_count": 0, "answer": msg, "performance": timing}, timing

        hydrated = self.hydrate_dashboard(dash, user_id)
        answer = _summarize_dashboard_answer(hydrated["title"], hydrated["widgets"], action="retrieved")
        timing = {"dashboard_stage": "retrieve", "total_seconds": time.perf_counter() - started}
        return ChatResponse(answer=answer), self._wrap_chat_result(hydrated, answer, timing), timing

    def _handle_refresh_chat(
        self,
        intent: DashboardIntentResult,
        user_id: int,
        chat_id: int | None,
        schema: dict[str, Any],
        callback: Callable | None,
        started: float,
    ) -> tuple[ChatResponse, dict[str, Any], dict[str, Any]]:
        dash = self._resolve_active_dashboard(intent, user_id, chat_id)
        if dash is None:
            msg = "There is no active dashboard to refresh in this conversation. Ask me to build a dashboard first."
            timing = {"total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=msg), {"rows": [], "columns": [], "row_count": 0, "answer": msg, "performance": timing}, timing

        refreshed = self.refresh_dashboard(dash["dashboard_id"], user_id, schema, callback=callback)
        answer = _summarize_dashboard_answer(refreshed["title"], refreshed["widgets"], action="refreshed")
        timing = {"dashboard_stage": "refresh", "total_seconds": time.perf_counter() - started}
        return ChatResponse(answer=answer), self._wrap_chat_result(refreshed, answer, timing), timing

    def _handle_modify(
        self,
        intent: DashboardIntentResult,
        question: str,
        user_id: int,
        chat_id: int | None,
        schema: dict[str, Any],
        callback: Callable | None,
        started: float,
    ) -> tuple[ChatResponse, dict[str, Any], dict[str, Any]]:
        dash = self._resolve_active_dashboard(intent, user_id, chat_id)
        if dash is None:
            msg = "There is no active dashboard in this conversation to modify yet. Ask me to create a dashboard first."
            timing = {"total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=msg), {"rows": [], "columns": [], "row_count": 0, "answer": msg, "performance": timing}, timing

        self._progress(callback, "planning", "Preparing dashboard...")
        hydrated = self.hydrate_dashboard(dash, user_id)
        widgets = list(hydrated["widgets"])
        filters = list(hydrated.get("filters") or [])
        action = intent.modification_action or "general_modify"
        change_summary = f"Chat modification: {question[:120]}"

        if action == "change_currency":
            from web_api.currency import _extract_currency_from_text, currency_code, requested_rate_date as _req_rate_date
            target_curr = currency_code(intent.requested_currency or _extract_currency_from_text(question))
            rate_date = intent.requested_rate_date or _req_rate_date(question)
            if not target_curr:
                msg = "Please specify a valid ISO 4217 currency code (such as INR, USD, EUR, GBP, AED, JPY, CAD, or AUD)."
                timing = {"dashboard_stage": "modify_currency", "model_calls": 0, "total_seconds": time.perf_counter() - started}
                return ChatResponse(answer=msg), self._wrap_chat_result(hydrated, msg, timing), timing

            converted_dash = self.apply_dashboard_currency(
                hydrated, target_curr, rate_date=rate_date, question=question
            )
            conv_summary = converted_dash.get("currency_conversion") or {}
            if conv_summary.get("needs_clarification"):
                msg = conv_summary.get("clarification_reason") or (
                    f"The original currency for one or more financial metrics is unknown or ambiguous. "
                    f"Please specify the source currency before converting to {target_curr}."
                )
                timing = {"dashboard_stage": "modify_currency_clarify", "model_calls": 0, "total_seconds": time.perf_counter() - started}
                return ChatResponse(answer=msg), {
                    "rows": [], "columns": [], "row_count": 0, "answer": msg,
                    "clarification": {"id": f"currency:{dash['dashboard_id']}", "questions": [msg]},
                    "analysis_context": {"dashboard_id": dash["dashboard_id"]},
                    "performance": timing,
                }, timing

            # Persist per-user display currency preference (does not alter other users or regenerate SQL!).
            self.store.set_user_currency_preference(dash["dashboard_id"], user_id, target_curr, rate_date=rate_date)
            limits = conv_summary.get("limitations") or []
            if limits:
                answer = (
                    f"Attempted to display **{converted_dash['title']}** in **{target_curr}**, "
                    f"but exchange-rate conversion was partially unavailable: {' '.join(limits)}"
                )
            elif conv_summary.get("provider") == "identity" or conv_summary.get("rate") == "1":
                answer = (
                    f"Switched **{converted_dash['title']}** back to **{target_curr}** (original source currency; no conversion applied). "
                    f"{_summarize_dashboard_answer(converted_dash['title'], converted_dash['widgets'], action='modified')}"
                )
            else:
                src_curr = conv_summary.get("source_currency") or "INR"
                rate_str = conv_summary.get("rate")
                eff = conv_summary.get("effective_date") or conv_summary.get("timestamp")
                prov = conv_summary.get("provider") or "exchange-rate service"
                rate_detail = f" (1 {src_curr} = {rate_str} {target_curr}" + (f", rate date {eff}" if eff else "") + f", source: {prov})" if rate_str else ""
                answer = (
                    f"Updated **{converted_dash['title']}** to display financial metrics in **{target_curr}**{rate_detail}. "
                    f"Original database values remain unchanged. "
                    f"{_summarize_dashboard_answer(converted_dash['title'], converted_dash['widgets'], action='modified')}"
                )
            timing = {
                "dashboard_stage": "modify_currency",
                "model_calls": 0,
                "sql_queries": 0,
                "total_seconds": time.perf_counter() - started,
            }
            return ChatResponse(answer=answer), self._wrap_chat_result(converted_dash, answer, timing), timing

        if action == "remove_widget":
            target = _match_widget_by_text(widgets, question)
            if target is None or len(widgets) <= 1:
                msg = "Could not remove the widget because a dashboard needs at least one widget."
                timing = {"total_seconds": time.perf_counter() - started}
                return ChatResponse(answer=msg), self._wrap_chat_result(hydrated, msg, timing), timing
            widgets = [w for w in widgets if w["id"] != target["id"]]
            change_summary = f"Removed widget '{target['title']}'"
            updated = self.store.update_dashboard(
                dash["dashboard_id"], user_id, widgets=widgets, filters=filters, change_summary=change_summary
            )
            merged = self._merge_persisted_with_runtime(updated, widgets)
            answer = f"Removed **{target['title']}** from **{merged['title']}**."
            timing = {"dashboard_stage": "modify_remove", "total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=answer), self._wrap_chat_result(merged, answer, timing), timing

        if action == "change_chart_type":
            target = _match_widget_by_text(widgets, question)
            desired = intent.requested_chart_type
            if target is None or not desired or desired not in SUPPORTED_CHART_TYPES:
                msg = "Please specify a supported chart type (bar, horizontal bar, line, area, pie, doughnut, or scatter)."
                timing = {"total_seconds": time.perf_counter() - started}
                return ChatResponse(answer=msg), self._wrap_chat_result(hydrated, msg, timing), timing
            rows = target.get("display_rows") or target.get("rows") or []
            cols = target.get("columns") or (list(rows[0]) if rows else [])
            viz = dict(target.get("visualization") or {})
            viz["recommended"] = True
            viz["chart_type"] = desired
            validated, _ = validate_chart(viz, rows, cols) if rows else (viz, None)
            target["widget_type"] = "chart"
            target["visualization"] = validated if (validated and validated.get("recommended")) else viz
            change_summary = f"Changed '{target['title']}' to {desired} chart"
            updated = self.store.update_dashboard(
                dash["dashboard_id"], user_id, widgets=widgets, filters=filters, change_summary=change_summary
            )
            merged = self._merge_persisted_with_runtime(updated, widgets)
            answer = f"Changed **{target['title']}** to a **{desired.replace('_', ' ')}** chart."
            timing = {"dashboard_stage": "modify_chart_type", "total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=answer), self._wrap_chat_result(merged, answer, timing), timing

        if action == "add_filter":
            source_id = (dash.get("source_ids") or [None])[0]
            source_id, source_schema, kind = _select_source_for_dashboard(question, schema, preferred_source_id=source_id)
            added_filter = self._infer_filter_from_request(question, source_schema, filters)
            if added_filter is None:
                msg = "I could not identify a matching non-sensitive date or category column for that filter in the connected schema."
                timing = {"total_seconds": time.perf_counter() - started}
                return ChatResponse(answer=msg), self._wrap_chat_result(hydrated, msg, timing), timing
            filters.append(added_filter)
            updated = self.store.update_dashboard(
                dash["dashboard_id"], user_id, widgets=widgets, filters=filters,
                change_summary=f"Added filter '{added_filter['label']}'",
            )
            merged = self._merge_persisted_with_runtime(updated, widgets)
            answer = f"Added a **{added_filter['label']}** filter to **{merged['title']}**."
            timing = {"dashboard_stage": "modify_add_filter", "total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=answer), self._wrap_chat_result(merged, answer, timing), timing

        # Default: add_widget / add_comparison / general_modify -> add a new verified widget to the existing dashboard
        self._progress(callback, "generating", "Generating visualizations...")
        updated_dash = self.add_widget_to_dashboard(
            dash["dashboard_id"],
            user_id,
            question,
            schema,
            preferred_chart_type=intent.requested_chart_type,
        )
        newest = updated_dash["widgets"][-1] if updated_dash["widgets"] else None
        answer = (
            f"Added **{newest['title']}** to **{updated_dash['title']}**."
            if newest and newest.get("status") != "error"
            else f"Updated **{updated_dash['title']}**, though the new widget encountered an error and can be retried."
        )
        timing = {"dashboard_stage": "modify_add_widget", "total_seconds": time.perf_counter() - started}
        return ChatResponse(answer=answer), self._wrap_chat_result(updated_dash, answer, timing), timing

    def _handle_explain(
        self,
        intent: DashboardIntentResult,
        question: str,
        user_id: int,
        chat_id: int | None,
        callback: Callable | None,
        started: float,
        conversation: list[dict] | None = None,
        intent_ms: float | None = None,
    ) -> tuple[ChatResponse, dict[str, Any], dict[str, Any]]:
        t0 = time.perf_counter()
        t_ctx_start = time.perf_counter()
        dash = self._resolve_active_dashboard(intent, user_id, chat_id)
        ctx_ms = round((time.perf_counter() - t_ctx_start) * 1000, 2)
        if dash is None:
            msg = "There is no active dashboard in this conversation to explain."
            timing = {"dashboard_stage": "explain", "total_seconds": time.perf_counter() - started}
            return ChatResponse(answer=msg), {"rows": [], "columns": [], "row_count": 0, "answer": msg, "performance": timing}, timing

        t_ret_start = time.perf_counter()
        hydrated = self.hydrate_dashboard(dash, user_id)
        retrieval_ms = round((time.perf_counter() - t_ret_start) * 1000, 2)

        t_wid_start = time.perf_counter()
        resolution = self._resolve_explain_targets(question, hydrated, conversation or [])
        wid_ms = round((time.perf_counter() - t_wid_start) * 1000, 2)

        if resolution["mode"] == "fallback_to_sql":
            timing = {
                "dashboard_stage": "explain_fallback_to_sql",
                "stages_ms": {
                    "dashboard_context_resolution_ms": ctx_ms,
                    "result_retrieval_ms": retrieval_ms,
                    "widget_identification_ms": wid_ms,
                },
                "total_seconds": time.perf_counter() - started,
            }
            return ChatResponse(answer=""), {"_fallback_to_normal_pipeline": True, "performance": timing}, timing

        if resolution["mode"] == "clarify":
            msg = resolution["clarification_message"]
            total_s = time.perf_counter() - started
            timing = {
                "dashboard_stage": "explain_clarify",
                "stages_ms": {
                    "dashboard_context_resolution_ms": ctx_ms,
                    "result_retrieval_ms": retrieval_ms,
                    "widget_identification_ms": wid_ms,
                    "interpretation_ms": 0.0,
                    "response_generation_ms": 0.0,
                    "total_ms": round(total_s * 1000, 2),
                },
                "total_seconds": total_s,
                "total_ms": round(total_s * 1000),
            }
            return ChatResponse(answer=msg), {
                "rows": [],
                "columns": [],
                "row_count": 0,
                "answer": msg,
                "clarification": {"id": f"explain:{dash['dashboard_id']}", "questions": [msg]},
                "analysis_context": {"dashboard_id": dash["dashboard_id"]},
                "performance": timing,
            }, timing

        t_interp_start = time.perf_counter()
        targets = resolution["widgets"]
        explanation = self._build_business_explanation(
            question,
            hydrated,
            targets,
            scope=resolution["mode"],
            conversation=conversation or [],
        )
        interp_ms = round((time.perf_counter() - t_interp_start) * 1000, 2)

        t_resp_start = time.perf_counter()
        primary = targets[0] if targets else None
        active_filters = [
            f for f in (hydrated.get("filters") or [])
            if isinstance(f, dict) and _normalize_filter_value(f) is not None
        ]
        from agent.followup_suggestions import generate_dashboard_follow_up_suggestions
        suggestions = generate_dashboard_follow_up_suggestions(
            hydrated,
            question=question,
            history=conversation or [],
            targets=targets,
            active_filters=active_filters,
            max_suggestions=4,
        )
        resp_ms = round((time.perf_counter() - t_resp_start) * 1000, 2)
        total_s = time.perf_counter() - started
        stages_ms = {
            "intent_classification_ms": round(intent_ms, 2) if intent_ms is not None else round((t0 - started) * 1000, 2),
            "dashboard_context_resolution_ms": ctx_ms,
            "result_retrieval_ms": retrieval_ms,
            "widget_identification_ms": wid_ms,
            "interpretation_ms": interp_ms,
            "response_generation_ms": resp_ms,
            "total_ms": round(total_s * 1000 + (intent_ms or 0.0), 2),
        }
        PERF_LOG.info(
            "DASHBOARD_FOLLOWUP_EXPLAIN dashboard_id=%s mode=%s targets=%s ctx_ms=%.2f retrieval_ms=%.2f wid_ms=%.2f interp_ms=%.2f total_ms=%.2f",
            dash["dashboard_id"], resolution["mode"], [w.get("id") for w in targets],
            ctx_ms, retrieval_ms, wid_ms, interp_ms, stages_ms["total_ms"],
        )
        timing = {
            "dashboard_stage": "explain",
            "model_calls": 0,
            "stages_ms": stages_ms,
            "total_seconds": total_s,
            "total_ms": round(total_s * 1000),
        }
        return ChatResponse(answer=explanation), {
            "rows": [],
            "columns": [],
            "row_count": 0,
            "answer": explanation,
            "analysis_context": {
                "dashboard_id": dash["dashboard_id"],
                "explained_widget_id": primary.get("id") if primary else None,
                "explained_widget_title": primary.get("title") if primary else None,
                "active_filter_count": len(active_filters),
            },
            "follow_up_suggestions": suggestions,
            "performance": timing,
        }, timing

    @staticmethod
    def _format_business_label(col_name: str) -> str:
        from web_api.formatters import _normalize_phrase
        text = _normalize_phrase(str(col_name or ""))
        acronyms = {"id": "ID", "kpi": "KPI", "roi": "ROI", "yoy": "YoY", "mom": "MoM", "qoq": "QoQ", "inr": "INR", "usd": "USD", "avg": "Average"}
        return " ".join(acronyms.get(w.lower(), w.capitalize()) for w in text.split()) if text else str(col_name or "")

    @staticmethod
    def _format_period_label(raw: Any) -> str:
        if raw is None:
            return "Unknown period"
        text = str(raw).strip()
        months = [
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December",
        ]
        m_ym = re.match(r"^(\d{4})-(\d{2})$", text)
        if m_ym:
            idx = int(m_ym.group(2)) - 1
            if 0 <= idx < 12:
                return f"{months[idx]} {m_ym.group(1)}"
        m_ymd = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T\s].*)?$", text)
        if m_ymd:
            idx = int(m_ymd.group(2)) - 1
            if 0 <= idx < 12:
                return f"{int(m_ymd.group(3))} {months[idx]} {m_ymd.group(1)}"
        return text

    @staticmethod
    def _format_business_value(value: Any, col_name: str, semantics: dict[str, Any] | None = None) -> str:
        """Format numbers cleanly in Indian/semantic notation; NEVER emit scientific notation."""
        from web_api.formatters import _semantic_value, column_semantics as infer_semantics
        if value is None:
            return "N/A"
        sem = (semantics or {}).get(col_name)
        if not isinstance(sem, dict) or sem.get("type") in (None, "unknown"):
            inferred = infer_semantics({"columns": [col_name], "rows": [{col_name: value}]})
            sem = inferred.get(col_name) or {"type": "unknown"}
        return _semantic_value(value, sem, compact=True)

    @staticmethod
    def _is_temporal_widget(widget: dict[str, Any]) -> bool:
        viz = widget.get("visualization") or {}
        if viz.get("chart_type") in {"line", "multi_line", "area", "stacked_area"}:
            return True
        rows = widget.get("display_rows") or widget.get("rows") or []
        cols = widget.get("columns") or (list(rows[0]) if rows else [])
        date_re = re.compile(r"(?:date|month|year|week|quarter|period|time|day)", re.I)
        iso_re = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?")
        for c in cols:
            if date_re.search(str(c)):
                return True
            if rows and isinstance(rows[0].get(c), str) and iso_re.match(rows[0][c].strip()):
                return True
        return False

    def _resolve_explain_targets(
        self,
        question: str,
        dashboard: dict[str, Any],
        conversation: list[dict],
    ) -> dict[str, Any]:
        """Resolve whether user refers to the entire dashboard, a specific widget, an ambiguous chart, or needs new SQL."""
        widgets = [w for w in (dashboard.get("widgets") or []) if w.get("status") in {"ready", "empty"} and (w.get("display_rows") or w.get("rows"))]
        if not widgets:
            return {"mode": "dashboard", "widgets": dashboard.get("widgets") or []}

        lower = question.casefold()
        # 1. Entire-dashboard summary / insights requests
        if re.search(
            r"\b(?:summarize|summary\s+of|overview\s+of|important\s+insights?|key\s+insights?|key\s+takeaways?|"
            r"walk\s+me\s+through|what\s+does\s+this\s+dashboard\s+show)\b",
            lower,
        ) and not re.search(r"\b(?:this\s+chart|that\s+chart|this\s+kpi|spike)\b", lower):
            return {"mode": "dashboard", "widgets": widgets[:8]}

        # 2. Check previous conversation focus (for anaphoric follow-ups like "Why did that happen?" or "this chart")
        prev_widget_id = None
        for msg in reversed(conversation or []):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            res = msg.get("result")
            if isinstance(res, dict) and isinstance(res.get("analysis_context"), dict):
                prev_widget_id = res["analysis_context"].get("explained_widget_id")
                if prev_widget_id:
                    break

        is_causal_anaphora = bool(re.search(r"^\s*why\s+did\s+(?:that|this|it)\s+(?:happen|drop|decline|increase|spike|change)\b", lower))
        if is_causal_anaphora and prev_widget_id:
            prev_w = next((w for w in widgets if w.get("id") == prev_widget_id), None)
            if prev_w:
                return {"mode": "widget", "widgets": [prev_w]}

        # 3. Check generic demonstrative ("explain this chart" / "what does this chart show") with multiple charts & no focus
        generic_chart_ref = bool(re.fullmatch(
            r"\s*(?:please\s+|can\s+you\s+)?(?:explain|describe|interpret|summarize|what\s+does)\s+(?:this|that)\s+chart(?:\s+show|\s+mean|\s+indicate)?\s*[.?!]*\s*",
            lower,
        ))
        charts = [w for w in widgets if w.get("widget_type") == "chart"]
        if generic_chart_ref:
            if prev_widget_id:
                prev_w = next((w for w in charts if w.get("id") == prev_widget_id), None)
                if prev_w:
                    return {"mode": "widget", "widgets": [prev_w]}
            if len(charts) == 1:
                return {"mode": "widget", "widgets": [charts[0]]}
            if len(charts) >= 2:
                titles = ", ".join(f"**{w['title']}**" for w in charts[:6])
                return {
                    "mode": "clarify",
                    "widgets": [],
                    "clarification_message": f"Which chart would you like me to explain? This dashboard currently includes: {titles}.",
                }

        # 4. Dynamic scoring of widgets against question tokens, widget types, temporal trend intent, and category values
        q_tokens = _question_tokens(question)
        q_stems = {t.rstrip("s") for t in q_tokens}
        wants_trend = bool(re.search(r"\b(?:trend|over\s+time|monthly|quarterly|yearly|weekly|daily|spike|drop|decline|declining|fluctuation|growth|increasing|decreasing)\b", lower))
        wants_kpi = bool(re.search(r"\b(?:kpi|card)\b", lower))
        wants_category = bool(re.search(r"\b(?:which|highest|lowest|best|worst|top|bottom|compare|contributes?|share|category|breakdown)\b", lower))
        dash_title_cf = str(dashboard.get("title") or "").strip().casefold()
        mentions_dashboard_or_chart = bool(
            re.search(r"\b(?:dashboard|chart|widget|kpi|this\s+metric|that\s+metric|this|that)\b", lower)
            or (dash_title_cf and dash_title_cf in lower)
        )

        scored: list[tuple[float, float, dict[str, Any]]] = []
        for w in widgets:
            rows = w.get("display_rows") or w.get("rows") or []
            cols = w.get("columns") or (list(rows[0]) if rows else [])
            w_text = f"{w.get('title', '')} {w.get('description', '')} {' '.join(cols)}".casefold()
            w_stems = {t.rstrip("s") for t in re.findall(r"[a-zA-Z0-9]+", w_text) if len(t) >= 2}
            text_overlap = float(len(q_stems & w_stems))

            # Also check whether question names specific category values present in the widget's rows (e.g., "Compare Project A and Project B")
            val_hits = 0
            for r in rows[:40]:
                if not isinstance(r, dict):
                    continue
                for v in r.values():
                    if isinstance(v, str) and len(v.strip()) >= 3 and v.strip().casefold() in lower:
                        val_hits += 1
            text_overlap += min(6.0, val_hits * 2.5)

            score = text_overlap * 4.0
            is_temp = self._is_temporal_widget(w)
            wt = w.get("widget_type")
            if wants_trend:
                if is_temp and len(rows) >= 2:
                    score += 8.0
                elif wt == "kpi":
                    score -= 3.0
            if wants_category:
                if not is_temp and len(rows) >= 2:
                    score += 5.0
                    # Prefer richer multi-category widgets with value/revenue measures over 2-row mixes on ties.
                    if len(rows) >= 3:
                        score += 1.0
                    if re.search(r"\b(?:sale|sales|revenue|amount|value|profit|collection)\b", w_text):
                        score += 1.5
                elif wt == "kpi":
                    score -= 2.0
            if wants_kpi and wt == "kpi":
                score += 6.0
            if prev_widget_id and w.get("id") == prev_widget_id and mentions_dashboard_or_chart:
                score += 2.0
            scored.append((score, text_overlap, w))

        scored.sort(key=lambda item: (-item[0], -item[1]))
        best_score, best_overlap, best_widget = scored[0]

        # If the question did NOT reference the dashboard/chart AND had zero overlap with any widget's
        # titles, columns, or category values -> requires fresh database query via normal Atlas pipeline!
        if not mentions_dashboard_or_chart and best_overlap == 0.0:
            return {"mode": "fallback_to_sql", "widgets": []}

        # If user asks "Why did sales decline?" or a causal question, include top matching chart + any related breakdown widget for context
        if re.search(r"\b(?:why|what\s+caused|explain)\b", lower) and len(scored) >= 2 and scored[1][0] >= 4.0:
            return {"mode": "widget_with_context", "widgets": [best_widget, scored[1][2]]}
        return {"mode": "widget", "widgets": [best_widget]}

    def _analyze_widget_facts(self, widget: dict[str, Any], question: str) -> dict[str, Any]:
        """Compute exact, grounded analytical facts from hydrated widget rows with human-friendly formatting."""
        rows = widget.get("display_rows") or widget.get("rows") or []
        cols = widget.get("columns") or (list(rows[0]) if rows else [])
        semantics = widget.get("column_semantics") or {}
        num_cols = [c for c in cols if any(isinstance(r.get(c), (int, float)) and not isinstance(r.get(c), bool) for r in rows if isinstance(r, dict))]
        dim_cols = [c for c in cols if c not in num_cols]
        is_temporal = self._is_temporal_widget(widget)
        title = self._format_business_label(widget.get("title") or "Widget") if re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)+", str(widget.get("title") or ""), re.I) else str(widget.get("title") or "Widget")

        if not rows or not num_cols:
            return {"kind": "empty", "title": title, "row_count": len(rows)}

        from web_api.formatters import _IDENTIFIER, _COUNT_HEAD, _normalize_phrase
        non_id_nums = [
            c for c in num_cols
            if (semantics.get(str(c), {}).get("type") != "identifier")
            and not (
                not _COUNT_HEAD.search(_normalize_phrase(str(c)))
                and _IDENTIFIER.search(_normalize_phrase(str(c)))
            )
        ]
        measure_pool = non_id_nums or num_cols
        q_stems = {t.rstrip("s") for t in _question_tokens(question)}

        def _metric_rank(col: str) -> tuple[int, int]:
            c_stems = {t.rstrip("s") for t in re.findall(r"[a-zA-Z0-9]+", str(col).casefold()) if len(t) >= 2}
            q_hit = len(q_stems & c_stems)
            is_monetary = 1 if (
                semantics.get(str(col), {}).get("type") == "currency"
                or re.search(r"(?:sale|revenue|amount|value|profit|collection|price|cost|spend)", str(col), re.I)
            ) else 0
            return (q_hit, is_monetary)

        metric = max(measure_pool, key=_metric_rank)
        metric_label = self._format_business_label(metric)
        dim = dim_cols[0] if dim_cols else None

        # Single scalar KPI
        if len(rows) == 1:
            val = rows[0].get(metric)
            formatted = self._format_business_value(val, metric, semantics)
            return {
                "kind": "kpi",
                "title": title,
                "metric_label": metric_label,
                "formatted_value": formatted,
                "raw_value": val,
            }

        points: list[tuple[str, str, float]] = []
        for idx, r in enumerate(rows):
            if not isinstance(r, dict):
                continue
            raw_v = r.get(metric)
            if not isinstance(raw_v, (int, float)) or isinstance(raw_v, bool):
                continue
            raw_k = r.get(dim) if dim else f"Row {idx + 1}"
            label_k = self._format_period_label(raw_k) if is_temporal else str(raw_k if raw_k is not None else "Unspecified")
            points.append((str(raw_k), label_k, float(raw_v)))

        if len(points) < 2:
            val = points[0][2] if points else None
            return {
                "kind": "kpi",
                "title": title,
                "metric_label": metric_label,
                "formatted_value": self._format_business_value(val, metric, semantics),
            }

        if is_temporal:
            first_raw, first_lbl, first_v = points[0]
            last_raw, last_lbl, last_v = points[-1]
            peak_raw, peak_lbl, peak_v = max(points, key=lambda x: x[2])
            low_raw, low_lbl, low_v = min(points, key=lambda x: x[2])
            delta = last_v - first_v
            pct = ((delta / abs(first_v)) * 100.0) if first_v != 0 else None
            vals_only = [p[2] for p in points]
            mean_v = sum(vals_only) / len(vals_only)
            variance = sum((v - mean_v) ** 2 for v in vals_only) / len(vals_only)
            std_v = variance ** 0.5
            # Detect notable spikes or sharp drops (> 1.5 std dev from mean or > 50% step jump)
            spikes = []
            for i, (_, lbl, v) in enumerate(points):
                if std_v > 0 and (v - mean_v) >= 1.5 * std_v:
                    spikes.append((lbl, v, "spike"))
                elif std_v > 0 and (mean_v - v) >= 1.5 * std_v:
                    spikes.append((lbl, v, "dip"))
                elif i > 0 and points[i - 1][2] > 0 and abs(v - points[i - 1][2]) / points[i - 1][2] >= 0.75:
                    spikes.append((lbl, v, "spike" if v > points[i - 1][2] else "drop"))
            return {
                "kind": "time_series",
                "title": title,
                "metric_label": metric_label,
                "period_count": len(points),
                "first_label": first_lbl,
                "first_fmt": self._format_business_value(first_v, metric, semantics),
                "last_label": last_lbl,
                "last_fmt": self._format_business_value(last_v, metric, semantics),
                "peak_label": peak_lbl,
                "peak_fmt": self._format_business_value(peak_v, metric, semantics),
                "low_label": low_lbl,
                "low_fmt": self._format_business_value(low_v, metric, semantics),
                "mean_fmt": self._format_business_value(mean_v, metric, semantics),
                "delta": delta,
                "delta_fmt": self._format_business_value(abs(delta), metric, semantics),
                "pct_change": pct,
                "spikes": [(lbl, self._format_business_value(v, metric, semantics), kind) for lbl, v, kind in spikes[:3]],
            }

        # Categorical ranking & comparison
        ranked = sorted(points, key=lambda x: x[2], reverse=True)
        total_v = sum(p[2] for p in ranked if p[2] > 0)
        top_raw, top_lbl, top_v = ranked[0]
        bot_raw, bot_lbl, bot_v = ranked[-1]
        top_share = (top_v / total_v * 100.0) if total_v > 0 and top_v > 0 else None
        bot_share = (bot_v / total_v * 100.0) if total_v > 0 and bot_v > 0 else None

        # Detect if user explicitly named 2 categories to compare (e.g. "Compare Project A and Project B")
        lower_q = question.casefold()
        named_matches = [p for p in ranked if len(p[1].strip()) >= 2 and p[1].strip().casefold() in lower_q]
        return {
            "kind": "categorical",
            "title": title,
            "metric_label": metric_label,
            "dim_label": self._format_business_label(dim) if dim else "Category",
            "category_count": len(ranked),
            "total_fmt": self._format_business_value(total_v, metric, semantics) if total_v > 0 else None,
            "top_label": top_lbl,
            "top_fmt": self._format_business_value(top_v, metric, semantics),
            "top_share": top_share,
            "bot_label": bot_lbl,
            "bot_fmt": self._format_business_value(bot_v, metric, semantics),
            "bot_share": bot_share,
            "gap_fmt": self._format_business_value(top_v - bot_v, metric, semantics),
            "top_items": [
                (lbl, self._format_business_value(v, metric, semantics), (v / total_v * 100.0) if total_v > 0 and v > 0 else None)
                for _, lbl, v in ranked[:4]
            ],
            "named_comparison": [
                (lbl, v, self._format_business_value(v, metric, semantics), (v / total_v * 100.0) if total_v > 0 and v > 0 else None)
                for _, lbl, v in named_matches[:2]
            ] if len(named_matches) >= 2 else [],
        }

    def _build_business_explanation(
        self,
        question: str,
        dashboard: dict[str, Any],
        targets: list[dict[str, Any]],
        *,
        scope: str,
        conversation: list[dict],
    ) -> str:
        """Produce a clear, accurate, business-oriented explanation with zero scientific notation or raw SQL."""
        lower = question.casefold()
        asks_why = bool(re.search(r"\b(?:why|what\s+caused|reason|driver|because)\b", lower))
        asks_spike = bool(re.search(r"\b(?:spike|outlier|unusual|peak|surge|drop|dip)\b", lower))

        active_filters = [
            f"{f.get('label', f.get('column', 'Filter'))}: {_normalize_filter_value(f)}"
            for f in (dashboard.get("filters") or [])
            if isinstance(f, dict) and _normalize_filter_value(f) is not None
        ]
        filter_note = f" *(Reflects active filters: {', '.join(active_filters)}.)*" if active_filters else ""

        facts_list = [self._analyze_widget_facts(w, question) for w in targets]

        # 1. Whole-dashboard executive summary
        if scope == "dashboard":
            lines = [f"**Executive Summary — {dashboard.get('title', 'Dashboard')}**{filter_note}"]
            kpis = [f for f in facts_list if f["kind"] == "kpi"]
            if kpis:
                kpi_line = " · ".join(f"**{k['title']}**: {k['formatted_value']}" for k in kpis[:5])
                lines.append(f"- **Headline Metrics:** {kpi_line}.")
            for f in facts_list:
                if f["kind"] == "time_series":
                    lines.append(f"- **Trend ({f['title']}):** {self._render_time_series_sentence(f, asks_spike=False)}")
                elif f["kind"] == "categorical":
                    lines.append(f"- **Top Performers ({f['title']}):** {self._render_categorical_sentence(f)}")
            return "\n".join(lines)

        # 2. Focused widget explanation (+ optional sibling context)
        primary = facts_list[0] if facts_list else {"kind": "empty", "title": "Widget"}
        paragraphs: list[str] = []

        if primary["kind"] == "empty":
            return f"**{primary['title']}** currently has no displayed records to analyze. Try clearing active filters or refreshing the dashboard."

        if primary["kind"] == "kpi":
            paragraphs.append(
                f"In **{primary['title']}**, {primary['metric_label']} stands at **{primary['formatted_value']}**.{filter_note}"
            )
        elif primary["kind"] == "time_series":
            paragraphs.append(f"**{primary['title']}**{filter_note}\n\n{self._render_time_series_sentence(primary, asks_spike=asks_spike)}")
        elif primary["kind"] == "categorical":
            paragraphs.append(f"**{primary['title']}**{filter_note}\n\n{self._render_categorical_sentence(primary)}")

        # Include sibling context widget if relevant
        if len(facts_list) > 1 and facts_list[1]["kind"] in {"categorical", "time_series"}:
            sib = facts_list[1]
            if sib["kind"] == "categorical":
                paragraphs.append(f"**Related Breakdown ({sib['title']}):** {self._render_categorical_sentence(sib)}")
            elif sib["kind"] == "time_series":
                paragraphs.append(f"**Related Trend ({sib['title']}):** {self._render_time_series_sentence(sib, asks_spike=asks_spike)}")

        # Honest boundary between observed facts and unproven causation
        if asks_why:
            paragraphs.append(
                "**Note on Root Cause:** The figures above summarize the observed pattern in the displayed dashboard data. "
                "Because underlying operational or external drivers are not directly recorded in this chart, "
                "a targeted breakdown query (for example, by region, product line, or transaction volume) would be needed to confirm the root cause."
            )

        return "\n\n".join(paragraphs)

    @staticmethod
    def _render_time_series_sentence(f: dict[str, Any], *, asks_spike: bool) -> str:
        delta = f["delta"]
        pct = f["pct_change"]
        if delta > 0:
            direction = "increased"
            pace = "strong growth" if (pct is not None and pct >= 25) else ("moderate growth" if (pct is not None and pct >= 5) else "slight growth")
        elif delta < 0:
            direction = "decreased"
            pace = "a sharp decline" if (pct is not None and pct <= -25) else ("a moderate decline" if (pct is not None and pct <= -5) else "a slight dip")
        else:
            direction = "remained flat"
            pace = "stable performance"

        pct_str = f" by approximately **{abs(pct):.1f}%**" if pct is not None else ""
        parts = [
            f"{f['metric_label']} {direction}{pct_str} between **{f['first_label']}** ({f['first_fmt']}) "
            f"and **{f['last_label']}** ({f['last_fmt']}), indicating {pace} across {f['period_count']} periods."
        ]
        parts.append(
            f"The highest period was **{f['peak_label']}** at **{f['peak_fmt']}**, "
            f"while the lowest was **{f['low_label']}** at **{f['low_fmt']}** (period average: {f['mean_fmt']})."
        )
        if f.get("spikes"):
            spike_notes = "; ".join(f"**{lbl}** ({fmt}, notable {kind})" for lbl, fmt, kind in f["spikes"])
            parts.append(f"Significant fluctuations detected: {spike_notes}.")
        elif asks_spike:
            parts.append(
                f"The most prominent peak occurred in **{f['peak_label']}** at **{f['peak_fmt']}** compared to the period average of {f['mean_fmt']}."
            )
        return " ".join(parts)

    @staticmethod
    def _render_categorical_sentence(f: dict[str, Any]) -> str:
        named = f.get("named_comparison") or []
        if len(named) >= 2:
            (l1, v1, fmt1, s1), (l2, v2, fmt2, s2) = named[0], named[1]
            diff = v1 - v2
            pct_diff = f" ({abs(diff) / abs(v2) * 100:.1f}% higher)" if v2 != 0 and diff != 0 else ""
            s1_txt = f" ({s1:.1f}% share)" if s1 is not None else ""
            s2_txt = f" ({s2:.1f}% share)" if s2 is not None else ""
            if diff == 0:
                return f"**{l1}** ({fmt1}) and **{l2}** ({fmt2}) have identical {f['metric_label']}."
            return (
                f"**{l1}** leads with **{fmt1}**{s1_txt} compared to **{l2}** at **{fmt2}**{s2_txt}"
                f"{pct_diff}."
            )

        top_share_txt = f" ({f['top_share']:.1f}% of the total)" if f.get("top_share") is not None else ""
        bot_share_txt = f" ({f['bot_share']:.1f}%)" if f.get("bot_share") is not None else ""
        parts = [
            f"**{f['top_label']}** is the top contributor in {f['metric_label']} at **{f['top_fmt']}**{top_share_txt}, "
            f"while **{f['bot_label']}** is lowest at **{f['bot_fmt']}**{bot_share_txt} "
            f"(a gap of {f['gap_fmt']} across {f['category_count']} categories)."
        ]
        if len(f.get("top_items") or []) >= 3:
            second = f["top_items"][1]
            sec_share = f" ({second[2]:.1f}%)" if second[2] is not None else ""
            parts.append(f"Next highest is **{second[0]}** at **{second[1]}**{sec_share}.")
        return " ".join(parts)

    # =========================================================
    # DIRECT API OPERATIONS (HYDRATE, REFRESH, ADD WIDGET, DRILLDOWN)
    # =========================================================

    def hydrate_dashboard(
        self,
        dashboard_record: dict[str, Any],
        user_id: int,
        *,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Rehydrate persisted widgets with their owner-verified ResultStore snapshots and filter dependencies."""
        hydrated_widgets = []
        for w in dashboard_record.get("widgets") or []:
            item = dict(w)
            result_id = item.get("result_id")
            if result_id:
                try:
                    page = self.result_store.page(result_id, str(user_id), page=1)
                    item["rows"] = page.get("rows") or []
                    item["columns"] = page.get("columns") or []
                    item["row_count"] = page.get("row_count", len(item["rows"]))
                    item["total_row_count"] = page.get("total_row_count", item["row_count"])
                    item["pagination"] = page.get("pagination")
                    item["column_semantics"] = resolve_widget_column_semantics(item)
                    if item.get("status") == "pending":
                        item["status"] = "empty" if not item["rows"] else "ready"
                except ResultUnavailable:
                    item["rows"] = []
                    item["columns"] = []
                    item["row_count"] = 0
                    item["snapshot_expired"] = True
                    if item.get("status") == "ready":
                        item["status"] = "stale"
            else:
                item.setdefault("rows", [])
                item.setdefault("columns", [])
                item.setdefault("row_count", len(item["rows"]))
            hydrated_widgets.append(item)

        # Populate dynamic affected_filter_ids so frontend knows which widgets depend on each filter.
        filters = dashboard_record.get("filters") or []
        if filters:
            src_schema = None
            dialect = "sqlite"
            if schema:
                src_id = (dashboard_record.get("source_ids") or [None])[0]
                try:
                    _, src_schema, _ = _select_source_for_dashboard(
                        dashboard_record.get("title") or "", schema, preferred_source_id=src_id
                    )
                    dialect = str(src_schema.get("dialect") or "sqlite")
                except Exception:
                    src_schema = None
            dep_map = resolve_widget_filter_dependencies(hydrated_widgets, filters, src_schema, dialect)
            for item in hydrated_widgets:
                item["affected_filter_ids"] = dep_map.get(str(item.get("id")), [])
        hydrated_payload = {**dashboard_record, "widgets": hydrated_widgets}
        # Apply this user's persisted display currency preference without re-running SQL.
        try:
            pref = self.store.get_user_currency_preference(dashboard_record["dashboard_id"], user_id)
        except Exception:
            pref = {"display_currency": None, "rate_date": None}
        from config import ATLAS_DEFAULT_CURRENCY
        effective_curr = pref.get("display_currency") or ATLAS_DEFAULT_CURRENCY
        hydrated_payload = self.apply_dashboard_currency(
            hydrated_payload,
            effective_curr,
            rate_date=pref.get("rate_date"),
        )
        try:
            from agent.dashboard.layout_normalizer import normalize_dashboard_layout
            hydrated_payload["widgets"] = normalize_dashboard_layout(hydrated_payload.get("widgets") or [])
        except Exception as exc:
            LOG.debug("Dashboard layout normalization skipped: %s", exc)
        try:
            from agent.dashboard.quality_validator import validate_dashboard_quality
            hydrated_payload["quality"] = validate_dashboard_quality(
                hydrated_payload,
                apply_safe_corrections=True,
            ).to_dict()
        except Exception as exc:
            LOG.debug("Dashboard quality validation skipped: %s", exc)
        return hydrated_payload

    def apply_dashboard_currency(
        self,
        dashboard_payload: dict[str, Any],
        target_currency: str,
        *,
        rate_date: str | None = None,
        question: str = "",
        rates=None,
    ) -> dict[str, Any]:
        """Convert all financial widgets in-memory from immutable raw `rows` into `display_rows`.

        Guarantees:
        - Zero SQL queries and zero LLM calls.
        - Raw `w['rows']` are never mutated; repeated switching never accumulates drift.
        - Exchange rates are fetched via `CachedRates` and reused across every widget.
        - Non-financial columns (counts, percentages, IDs, etc.) are untouched.
        """
        from web_api.currency import RATES as DEFAULT_RATES, currency_code, converted_rows, presentation_context
        from config import ATLAS_DEFAULT_CURRENCY

        active_rates = rates or self.rates or DEFAULT_RATES
        target = currency_code(target_currency) or ATLAS_DEFAULT_CURRENCY
        updated_widgets: list[dict[str, Any]] = []
        all_limitations: list[str] = []
        needs_clarification = False
        clarification_reason: str | None = None
        summary_meta: dict[str, Any] | None = None

        for w in dashboard_payload.get("widgets") or []:
            item = dict(w)
            raw_rows = item.get("rows") or []
            if not raw_rows or item.get("status") in {"error", "unavailable", "stale"}:
                updated_widgets.append(item)
                continue
            cols = item.get("columns") or (list(raw_rows[0].keys()) if isinstance(raw_rows[0], dict) else [])
            # Start from raw column_semantics (preserving original source currency provenance, never double-converting!)
            base_semantics = dict(item.get("_source_column_semantics") or item.get("column_semantics") or {})
            if "_source_column_semantics" not in item:
                # Re-infer clean source semantics from raw rows & SQL so repeated currency switching never loses source currency.
                base_semantics = resolve_widget_column_semantics({
                    "rows": raw_rows,
                    "columns": cols,
                    "sql": item.get("sql"),
                    "dialect": item.get("dialect"),
                    "question": item.get("question"),
                    "title": item.get("title"),
                })
                # Keep explicit currency_unknown or genuine non-default explicit source currency from prior metadata,
                # NEVER letting a stale/previously-converted target currency override an explicit column-name source currency!
                prior_conv = (item.get("currency_conversion") or {}).get("conversions") or {}
                for ck, cv in (item.get("column_semantics") or {}).items():
                    if isinstance(cv, dict) and ck in base_semantics:
                        if cv.get("currency_unknown"):
                            base_semantics[ck] = {**base_semantics[ck], "currency_unknown": True}
                            base_semantics[ck].pop("currency", None)
                        elif (
                            cv.get("confidence") == "explicit"
                            and cv.get("currency")
                            and base_semantics[ck].get("confidence") != "explicit"
                            and not (ck in prior_conv and prior_conv[ck].get("provider") != "identity")
                        ):
                            base_semantics[ck] = {**base_semantics[ck], "currency": cv["currency"], "confidence": "explicit"}
            item["_source_column_semantics"] = base_semantics

            ctx, limits = presentation_context(
                {
                    "rows": raw_rows,
                    "columns": cols,
                    "sql": item.get("sql"),
                    "dialect": item.get("dialect"),
                    "column_semantics": base_semantics,
                },
                question=question or str(item.get("question") or item.get("title") or ""),
                rates=active_rates,
                target_currency=target,
                rate_date=rate_date,
            )
            if limits:
                all_limitations.extend(limits)
                item["limitations"] = list(dict.fromkeys((item.get("limitations") or []) + limits))
            if ctx:
                if ctx.get("needs_clarification"):
                    needs_clarification = True
                    clarification_reason = clarification_reason or ctx.get("clarification_reason")
                item["column_semantics"] = ctx["column_semantics"]
                item["currency_conversion"] = ctx
                has_non_identity = any(
                    conv.get("provider") != "identity"
                    for conv in (ctx.get("conversions") or {}).values()
                )
                any_failed = any(
                    bool(meta.get("conversion_failed"))
                    for meta in (ctx.get("currency_columns") or {}).values()
                )
                if has_non_identity:
                    conv_display = converted_rows(raw_rows, ctx, rates=active_rates)
                    # If all financial columns converted cleanly and rows contain a currency-code
                    # metadata column (e.g. currency='USD'), reflect the target display currency
                    # in display_rows ONLY (raw rows remain untouched).
                    if not any_failed and conv_display:
                        curr_meta_cols = [
                            c for c in cols
                            if str(c).strip().lower() in {"currency", "currency_code", "curr_code", "iso_currency"}
                        ]
                        if curr_meta_cols:
                            conv_display = [
                                {**r, **{mc: target for mc in curr_meta_cols if r.get(mc) is not None}}
                                for r in conv_display
                            ]
                    item["display_rows"] = conv_display
                else:
                    item["display_rows"] = None
                for conv in (ctx.get("conversions") or {}).values():
                    if summary_meta is None or (summary_meta.get("provider") == "identity" and conv.get("provider") != "identity"):
                        summary_meta = {
                            "source_currency": conv.get("source_currency"),
                            "target_currency": target,
                            "rate": conv.get("rate"),
                            "timestamp": conv.get("timestamp"),
                            "effective_date": conv.get("effective_date") or rate_date,
                            "provider": conv.get("provider"),
                            "rate_date": rate_date,
                        }
            else:
                item["display_rows"] = None
            updated_widgets.append(item)

        conversion_summary: dict[str, Any] = {
            **(summary_meta or {
                "source_currency": ATLAS_DEFAULT_CURRENCY,
                "target_currency": target,
                "rate": "1" if target == ATLAS_DEFAULT_CURRENCY else None,
                "timestamp": None,
                "effective_date": rate_date,
                "provider": "identity" if target == ATLAS_DEFAULT_CURRENCY else None,
                "rate_date": rate_date,
            }),
            "needs_clarification": needs_clarification,
            "clarification_reason": clarification_reason,
            "limitations": list(dict.fromkeys(all_limitations)),
        }
        return {
            **dashboard_payload,
            "widgets": updated_widgets,
            "display_currency": target,
            "currency_rate_date": rate_date,
            "currency_conversion": conversion_summary,
        }

    def refresh_dashboard(
        self,
        dashboard_id: str,
        user_id: int,
        schema: dict[str, Any],
        *,
        widget_id: str | None = None,
        filters: list[dict[str, Any]] | None = None,
        changed_filter_ids: list[str] | None = None,
        bypass_cache: bool = False,
        request_id: str | None = None,
        request_version: int | None = None,
        cancel_event=None,
        callback: Callable | None = None,
    ) -> dict[str, Any]:
        """Fast, dependency-scoped, filter-cached, concurrent widget refresh without regenerating the dashboard."""
        started = time.perf_counter()
        req_id = str(request_id or "refresh")
        dash = self.store.get_dashboard(dashboard_id, user_id)
        tenant_id = str(dash.get("tenant_id") or f"user:{user_id}")
        active_version = int(dash.get("active_version") or dash.get("version") or 1)
        prev_filters = list(dash.get("filters") or [])
        active_filters = list(filters) if filters is not None else prev_filters

        PERF_LOG.info(
            "FILTER_STATE_UPDATED request_id=%s dashboard_id=%s request_version=%s active_filter_count=%d bypass_cache=%s",
            req_id, dashboard_id, request_version, len(normalize_filters_for_cache(active_filters)), bypass_cache,
        )

        # Hydrate current widgets with dynamic filter dependency metadata.
        hydrated = self.hydrate_dashboard(dash, user_id, schema=schema)
        all_widgets = hydrated["widgets"]

        # Resolve per-widget filter dependencies against live source schema.
        src_map: dict[str, tuple[str, dict[str, Any], str]] = {}
        dep_map: dict[str, list[str]] = {}
        for w in all_widgets:
            src_id = w.get("source_id") or (dash.get("source_ids") or [None])[0]
            try:
                resolved = _select_source_for_dashboard(
                    w.get("question") or dash["title"], schema, preferred_source_id=src_id
                )
                src_map[w["id"]] = resolved
                w_deps = resolve_widget_filter_dependencies(
                    [w], active_filters, resolved[1], str(resolved[1].get("dialect") or "sqlite")
                )
                dep_map[w["id"]] = w_deps.get(w["id"], [])
                w["affected_filter_ids"] = dep_map[w["id"]]
            except ValueError:
                dep_map[w["id"]] = []
                w["affected_filter_ids"] = []

        # Determine exact affected widgets so unrelated widgets are NEVER refreshed unnecessarily.
        if widget_id:
            target_widgets = [w for w in all_widgets if w["id"] == widget_id]
        elif bypass_cache or filters is None:
            target_widgets = list(all_widgets)
        else:
            changed_ids = set(changed_filter_ids or []) or diff_changed_filter_ids(prev_filters, active_filters)
            if not changed_ids:
                # Identical filter state submitted -> no widget execution needed!
                target_widgets = []
            else:
                target_widgets = [
                    w for w in all_widgets
                    if (set(dep_map.get(w["id"], [])) & changed_ids) or w.get("snapshot_expired")
                ]

        target_ids = [w["id"] for w in target_widgets]
        unchanged_ids = [w["id"] for w in all_widgets if w["id"] not in set(target_ids)]
        PERF_LOG.info(
            "FILTER_DEPENDENCY_RESOLVED request_id=%s dashboard_id=%s affected_widgets=%s unchanged_widgets=%s",
            req_id, dashboard_id, target_ids, unchanged_ids,
        )

        def is_stale() -> bool:
            return bool(cancel_event is not None and cancel_event.is_set())

        if is_stale():
            PERF_LOG.info("STALE_REQUEST_IGNORED request_id=%s dashboard_id=%s stage=before_execution", req_id, dashboard_id)
            return {**hydrated, "filters": active_filters, "stale": True, "request_version": request_version}

        if bypass_cache:
            self.store.invalidate_filter_cache(dashboard_id, widget_key=widget_id)

        # Pre-inspect each connected SQL source ONCE for this refresh batch instead of N times.
        batch_schema_snapshots: dict[str, dict[str, Any]] = {}
        for w in target_widgets:
            if w["id"] not in src_map:
                continue
            resolved_id, _, kind = src_map[w["id"]]
            if kind == "sql" and resolved_id not in batch_schema_snapshots:
                connector = (self.pipeline.sql_connectors or {}).get(resolved_id)
                reader = getattr(connector, "get_schema_metadata", None)
                if reader:
                    try:
                        batch_schema_snapshots[resolved_id] = reader()
                    except Exception:
                        pass

        cache_hits = 0
        cache_misses = 0
        widget_timings: dict[str, int] = {}

        def refresh_one(w: dict[str, Any]) -> tuple[str, dict[str, Any], bool, bool]:
            """Return (widget_id, runtime_widget, succeeded, was_cache_hit)."""
            wid = w["id"]
            w_start = time.perf_counter()
            PERF_LOG.info("WIDGET_REFRESH_REQUESTED request_id=%s dashboard_id=%s widget_id=%s", req_id, dashboard_id, wid)
            if is_stale():
                PERF_LOG.info("STALE_REQUEST_IGNORED request_id=%s dashboard_id=%s widget_id=%s", req_id, dashboard_id, wid)
                return wid, w, True, False
            check_cancelled()

            if wid not in src_map:
                err_msg = "Selected data source is no longer connected."
                return wid, {**w, "status": "unavailable", "error": err_msg, "rows": [], "columns": [], "row_count": 0}, False, False

            resolved_id, source_schema, kind = src_map[wid]
            sql_text = w.get("sql")
            sql_params = list(w.get("sql_parameters") or [])
            preferred_ct = (w.get("visualization") or {}).get("chart_type")
            dialect = str(source_schema.get("dialect") or "sqlite")

            # Scope active filters ONLY to filters that actually affect this widget.
            w_filter_ids = set(dep_map.get(wid, []))
            relevant_filters = [
                f for f in active_filters
                if isinstance(f, dict) and str(f.get("id") or "") in w_filter_ids and _normalize_filter_value(f) is not None
            ]
            norm_relevant = normalize_filters_for_cache(relevant_filters)
            has_relevant_filter = bool(norm_relevant)

            # 1. Check tenant/user/source/dashboard/widget/version/filter cache!
            cache_key = None
            if sql_text:
                cache_key = self.store.build_filter_cache_key(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    source_id=resolved_id,
                    dashboard_id=dashboard_id,
                    widget_key=wid,
                    version_number=active_version,
                    sql_text=sql_text,
                    normalized_filters=norm_relevant,
                )
            if cache_key and not bypass_cache:
                cached = self.store.get_filter_cache(
                    cache_key, tenant_id=tenant_id, user_id=user_id, dashboard_id=dashboard_id
                )
                if cached and cached.get("result_id"):
                    try:
                        page = self.result_store.page(cached["result_id"], str(user_id), page=1)
                        elapsed = round((time.perf_counter() - w_start) * 1000)
                        widget_timings[wid] = elapsed
                        PERF_LOG.info(
                            "CACHE_HIT request_id=%s dashboard_id=%s widget_id=%s duration_ms=%d",
                            req_id, dashboard_id, wid, elapsed,
                        )
                        rows = page.get("rows") or []
                        cols = page.get("columns") or []
                        return wid, {
                            **w,
                            "widget_type": cached.get("widget_type") or w.get("widget_type") or "chart",
                            "rows": rows,
                            "display_rows": cached.get("display_rows"),
                            "columns": cols,
                            "row_count": page.get("row_count", len(rows)),
                            "total_row_count": page.get("total_row_count", len(rows)),
                            "pagination": page.get("pagination"),
                            "result_id": cached["result_id"],
                            "column_semantics": resolve_widget_column_semantics({
                                **w,
                                "rows": rows,
                                "columns": cols,
                                "sql": sql_text,
                                "dialect": dialect,
                                "column_semantics": cached.get("column_semantics") or {},
                            }),
                            "visualization": cached.get("visualization") or w.get("visualization") or {},
                            "status": "empty" if not rows else "ready",
                            "error": None,
                            "snapshot_expired": False,
                            "affected_filter_ids": dep_map.get(wid, []),
                        }, True, True
                    except ResultUnavailable:
                        pass

            PERF_LOG.info("CACHE_MISS request_id=%s dashboard_id=%s widget_id=%s", req_id, dashboard_id, wid)
            PERF_LOG.info("WIDGET_QUERY_STARTED request_id=%s dashboard_id=%s widget_id=%s source_id=%s", req_id, dashboard_id, wid, resolved_id)

            res: dict[str, Any] | None = None
            verified_snap = batch_schema_snapshots.get(resolved_id)

            # 2. Fast parameterized SQL execution path (ZERO LLM calls!)
            if sql_text:
                injected = (
                    _inject_filters_into_sql(sql_text, sql_params, relevant_filters, source_schema, dialect)
                    if has_relevant_filter
                    else (sql_text, sql_params)
                )
                if injected is not None:
                    try:
                        res = self.pipeline.rerun_verified_sql(
                            resolved_id,
                            injected[0],
                            injected[1],
                            schema,
                            owner=str(user_id),
                            scope=f"dashboard:{dashboard_id}",
                            question=w.get("question") or "",
                            widget_type=w.get("widget_type") or "chart",
                            preferred_chart_type=preferred_ct,
                            result_store=self.result_store,
                            verified_current_schema=verified_snap,
                        )
                    except Exception as exc:
                        LOG.warning("parameterized_filter_rerun_failed widget=%s error=%s", wid, type(exc).__name__)
                        res = None

            # 3. Verified SQL pipeline fallback ONLY when widget has no SQL or filter alters query structure beyond AST injection.
            if res is None:
                filter_notes = _format_filter_instructions(relevant_filters)
                scoped_schema = _scope_sql_generation_schema(schema, resolved_id, source_schema, kind)
                res = self.pipeline.execute_analytical_query(
                    w.get("question") or w.get("title") or "Summarize data",
                    schema,
                    owner=str(user_id),
                    scope=f"dashboard:{dashboard_id}",
                    sql_generation_schema=scoped_schema,
                    extra_context={"active_filters": filter_notes} if filter_notes else None,
                    preferred_chart_type=preferred_ct,
                    widget_type=w.get("widget_type") or "chart",
                    result_store=self.result_store,
                )

            elapsed = round((time.perf_counter() - w_start) * 1000)
            widget_timings[wid] = elapsed
            PERF_LOG.info(
                "WIDGET_QUERY_COMPLETED request_id=%s dashboard_id=%s widget_id=%s status=%s duration_ms=%d",
                req_id, dashboard_id, wid, res.get("status"), elapsed,
            )

            if res.get("status") == "error":
                return wid, {**w, "status": "error", "error": res.get("error"), "rows": [], "columns": [], "row_count": 0}, False, False

            runtime_widget = {
                **w,
                "widget_type": res.get("resolved_widget_type") or w.get("widget_type") or "chart",
                "rows": res.get("rows") or [],
                "display_rows": res.get("display_rows"),
                "columns": res.get("columns") or [],
                "row_count": res.get("row_count", len(res.get("rows") or [])),
                "total_row_count": res.get("total_row_count", res.get("row_count", 0)),
                "pagination": res.get("pagination"),
                "result_id": res.get("result_id"),
                "column_semantics": resolve_widget_column_semantics(res),
                "visualization": res.get("visualization") or w.get("visualization") or {},
                "status": res.get("status", "ready"),
                "error": None,
                "snapshot_expired": False,
                "affected_filter_ids": dep_map.get(wid, []),
            }
            if cache_key and res.get("result_id"):
                self.store.set_filter_cache(
                    cache_key,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    dashboard_id=dashboard_id,
                    widget_key=wid,
                    source_id=resolved_id,
                    version_number=active_version,
                    result_id=res["result_id"],
                    meta={
                        "widget_type": runtime_widget["widget_type"],
                        "visualization": runtime_widget["visualization"],
                        "column_semantics": runtime_widget["column_semantics"],
                        "display_rows": runtime_widget.get("display_rows"),
                    },
                )
            return wid, runtime_widget, True, False

        # Execute affected widgets concurrently with controlled pool bounds (sequential for ephemeral DataFrame sheets).
        succeeded = 0
        failed = 0
        updated_runtime: dict[str, dict[str, Any]] = {}
        has_ephemeral_sheet = any(src_map.get(w["id"], ("", {}, ""))[2] == "excel" for w in target_widgets)
        use_parallel = len(target_widgets) > 1 and not has_ephemeral_sheet and ATLAS_DASHBOARD_MAX_CONCURRENCY > 1

        if use_parallel:
            with ThreadPoolExecutor(max_workers=min(ATLAS_DASHBOARD_MAX_CONCURRENCY, len(target_widgets))) as pool:
                futures = [pool.submit(refresh_one, w) for w in target_widgets]
                for fut in as_completed(futures):
                    wid, rw, ok, hit = fut.result()
                    updated_runtime[wid] = rw
                    if ok:
                        succeeded += 1
                    else:
                        failed += 1
                    if hit:
                        cache_hits += 1
                    elif not is_stale():
                        cache_misses += 1
        else:
            for w in target_widgets:
                wid, rw, ok, hit = refresh_one(w)
                updated_runtime[wid] = rw
                if ok:
                    succeeded += 1
                else:
                    failed += 1
                if hit:
                    cache_hits += 1
                elif not is_stale():
                    cache_misses += 1

        if is_stale():
            PERF_LOG.info("STALE_REQUEST_IGNORED request_id=%s dashboard_id=%s stage=after_execution", req_id, dashboard_id)
            return {**hydrated, "filters": active_filters, "stale": True, "request_version": request_version}

        # Persist active filter state lightly (without churning dashboard versions!) and update widget pointers.
        if filters is not None:
            try:
                self.store.update_active_filters(dashboard_id, user_id, active_filters)
            except DashboardAccessError:
                pass
        for wid, rw in updated_runtime.items():
            self.store.update_widget_runtime_state(
                dashboard_id,
                user_id,
                wid,
                result_id=rw.get("result_id"),
                status=rw.get("status", "ready"),
                error=rw.get("error"),
            )

        duration_ms = round((time.perf_counter() - started) * 1000)
        self.store.record_refresh(
            dashboard_id,
            user_id,
            widget_id=widget_id,
            status="partial" if failed and succeeded else ("failed" if failed and not succeeded else "completed"),
            widgets_succeeded=succeeded,
            widgets_failed=failed,
            duration_ms=duration_ms,
        )
        PERF_LOG.info(
            "FILTER_REFRESH_COMPLETED request_id=%s dashboard_id=%s request_version=%s affected=%d unchanged=%d cache_hits=%d cache_misses=%d duration_ms=%d",
            req_id, dashboard_id, request_version, len(target_widgets), len(unchanged_ids), cache_hits, cache_misses, duration_ms,
        )
        final_widgets = [updated_runtime.get(w["id"], w) for w in all_widgets]
        refreshed_payload = {
            **hydrated,
            "filters": active_filters,
            "widgets": final_widgets,
            "request_version": request_version,
            "refresh_meta": {
                "refreshed_widget_ids": target_ids,
                "unchanged_widget_ids": unchanged_ids,
                "cache_hits": cache_hits,
                "cache_misses": cache_misses,
                "duration_ms": duration_ms,
                "widget_timings_ms": widget_timings,
            },
        }
        try:
            pref = self.store.get_user_currency_preference(dashboard_id, user_id)
        except Exception:
            pref = {"display_currency": None, "rate_date": None}
        from config import ATLAS_DEFAULT_CURRENCY
        effective_curr = pref.get("display_currency") or ATLAS_DEFAULT_CURRENCY
        refreshed_payload = self.apply_dashboard_currency(
            refreshed_payload,
            effective_curr,
            rate_date=pref.get("rate_date"),
        )
        return refreshed_payload

    def add_widget_to_dashboard(
        self,
        dashboard_id: str,
        user_id: int,
        question: str,
        schema: dict[str, Any],
        *,
        widget_type: str | None = None,
        preferred_chart_type: str | None = None,
    ) -> dict[str, Any]:
        """Plan, verify, execute, and append one new widget to an existing dashboard."""
        self.store.authorize(dashboard_id, user_id, required_role="editor")
        dash = self.store.get_dashboard(dashboard_id, user_id)
        hydrated = self.hydrate_dashboard(dash, user_id)
        if len(hydrated["widgets"]) >= ATLAS_DASHBOARD_MAX_WIDGETS:
            raise ValueError(f"Dashboard already has the maximum of {ATLAS_DASHBOARD_MAX_WIDGETS} widgets.")

        preferred_source = (dash.get("source_ids") or [None])[0]
        source_id, source_schema, kind = _select_source_for_dashboard(question, schema, preferred_source_id=preferred_source)
        source_key = self._source_storage_key(str(user_id), source_id, source_schema, kind)
        relevant_tables = select_relevant_tables(question, source_schema, max_tables=self.profiler.max_tables)
        connector, ephemeral = self._connector_for_source(source_id, kind)
        try:
            profile = self.profiler.profile_source(
                connector, source_schema, question=question, owner_scope=str(user_id), source_key=source_key, tables=relevant_tables
            )
        finally:
            if ephemeral:
                connector.connection.close()

        self.planner.provider = getattr(self.pipeline, "sql_provider", None)
        widget_plan = self.planner.plan_single_widget(
            question,
            source_id,
            source_schema,
            profile,
            preferred_chart_type=preferred_chart_type,
            existing_widget_ids={w["id"] for w in hydrated["widgets"]},
        )
        if widget_type in {"kpi", "chart", "table"}:
            widget_plan.widget_type = widget_type
        executed = self._execute_widget_plans(
            [widget_plan],
            source_id=source_id,
            source_schema=source_schema,
            kind=kind,
            full_schema=schema,
            profile=profile,
            active_filters=dash.get("filters") or [],
            owner=str(user_id),
            scope=f"dashboard:{dashboard_id}",
        )[0]

        next_widgets = list(hydrated["widgets"]) + [executed]
        updated = self.store.update_dashboard(
            dashboard_id,
            user_id,
            widgets=next_widgets,
            change_summary=f"Added widget '{executed['title']}'",
        )
        return self._merge_persisted_with_runtime(updated, next_widgets)

    def drilldown_widget(
        self,
        dashboard_id: str,
        user_id: int,
        widget_id: str,
        dimension_column: str,
        dimension_value: Any,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        """Run a safe, verified, parameterized drill-down query for a clicked widget category/value."""
        dash = self.store.get_dashboard(dashboard_id, user_id)
        target = next((w for w in dash["widgets"] if w["id"] == widget_id), None)
        if target is None:
            raise KeyError("Widget not found.")

        src_id = target.get("source_id") or (dash.get("source_ids") or [None])[0]
        resolved_id, source_schema, kind = _select_source_for_dashboard(
            target.get("question") or dash["title"], schema, preferred_source_id=src_id
        )
        drill_question = (
            f"Provide a detailed aggregated breakdown for '{target['title']}' filtered where "
            f"{dimension_column} = {dimension_value!r} (limit to top 50 rows, exclude sensitive personal fields)."
        )
        scoped_schema = _scope_sql_generation_schema(schema, resolved_id, source_schema, kind)
        res = self.pipeline.execute_analytical_query(
            drill_question,
            schema,
            owner=str(user_id),
            scope=f"dashboard_drilldown:{dashboard_id}:{widget_id}",
            sql_generation_schema=scoped_schema,
            extra_context={
                "drilldown": {
                    "parent_widget": target["title"],
                    "filter_column": dimension_column,
                    "filter_value": dimension_value,
                    "parameterize_values": True,
                }
            },
            widget_type="table",
            result_store=self.result_store,
        )
        drill_rows = res.get("display_rows") or res.get("rows") or []
        drill_cols = res.get("columns") or []
        drill_sem = resolve_widget_column_semantics(res)
        try:
            pref = self.store.get_user_currency_preference(dashboard_id, user_id)
        except Exception:
            pref = {"display_currency": None, "rate_date": None}
        from config import ATLAS_DEFAULT_CURRENCY
        from web_api.currency import RATES as DEFAULT_RATES, converted_rows as _conv_rows, presentation_context as _pres_ctx
        target_curr = pref.get("display_currency") or ATLAS_DEFAULT_CURRENCY
        if drill_rows and target_curr:
            active_rates = self.rates or DEFAULT_RATES
            ctx, _ = _pres_ctx(
                {"rows": drill_rows, "columns": drill_cols, "sql": res.get("sql"), "dialect": res.get("dialect"), "column_semantics": drill_sem},
                question=str(widget.get("question") or widget.get("title") or ""),
                rates=active_rates,
                target_currency=target_curr,
                rate_date=pref.get("rate_date"),
            )
            if ctx:
                drill_sem = ctx["column_semantics"]
                if any(c.get("provider") != "identity" for c in (ctx.get("conversions") or {}).values()):
                    drill_rows = _conv_rows(drill_rows, ctx, rates=active_rates)
        return {
            "widget_id": widget_id,
            "dimension_column": dimension_column,
            "dimension_value": dimension_value,
            "status": res.get("status", "ready"),
            "error": res.get("error"),
            "rows": drill_rows,
            "columns": drill_cols,
            "row_count": res.get("row_count", 0),
            "total_row_count": res.get("total_row_count", 0),
            "result_id": res.get("result_id"),
            "pagination": res.get("pagination"),
            "column_semantics": drill_sem,
        }

    # =========================================================
    # WIDGET EXECUTION HELPERS
    # =========================================================

    def _execute_widget_plans(
        self,
        widget_plans: list[DashboardWidgetPlan],
        *,
        source_id: str,
        source_schema: dict[str, Any],
        kind: str,
        full_schema: dict[str, Any],
        profile: dict[str, Any],
        active_filters: list[dict[str, Any]],
        owner: str,
        scope: str,
    ) -> list[dict[str, Any]]:
        compact_prof = compact_profile_for_llm(profile)
        filter_notes = _format_filter_instructions(active_filters)
        profiled_tables = list((profile.get("tables") or {}).keys())

        def run_one(plan: DashboardWidgetPlan) -> dict[str, Any]:
            check_cancelled()
            # Scope schema ONLY to the tables relevant to this widget (plus profiled FK neighbors)
            widget_tables = list(dict.fromkeys((plan.tables_used or []) + profiled_tables))
            scoped_gen_schema = _scope_sql_generation_schema(full_schema, source_id, source_schema, kind, widget_tables)
            extra = {
                "widget_type": plan.widget_type,
                "aggregation_grain": plan.aggregation_grain,
                "date_column": plan.date_column,
                "profile_summary": {
                    "tables": {t: compact_prof["tables"][t] for t in widget_tables if t in compact_prof["tables"]},
                    "relationships": compact_prof.get("relationships", []),
                },
            }
            if filter_notes:
                extra["active_filters"] = filter_notes

            res = self.pipeline.execute_analytical_query(
                plan.question,
                full_schema,
                owner=owner,
                scope=scope,
                sql_generation_schema=scoped_gen_schema,
                extra_context=extra,
                profile=profile,
                preferred_chart_type=plan.preferred_chart_type,
                widget_type=plan.widget_type,
                result_store=self.result_store,
            )
            stored_sql = res.get("sql") or res.get("_internal_sql")
            stored_params = res.get("sql_parameters") or res.get("_internal_parameters") or []
            resolved_w_type = res.get("resolved_widget_type") or plan.widget_type
            layout_dict = plan.layout.model_dump()
            if resolved_w_type == "kpi":
                layout_dict = {**layout_dict, "w": 3, "h": 2}
            elif resolved_w_type == "table":
                layout_dict = {**layout_dict, "w": 12, "h": 5}
            return {
                "id": plan.id,
                "widget_key": plan.id,
                "widget_type": resolved_w_type,
                "title": plan.title,
                "description": plan.description,
                "question": plan.question,
                "source_id": source_id,
                "source_kind": res.get("source_kind", kind),
                "sql": stored_sql,
                "executable_sql": res.get("executable_sql"),
                "sql_parameters": stored_params,
                "dialect": res.get("dialect") or source_schema.get("dialect"),
                "visualization": res.get("visualization") or {"recommended": False},
                "config": {
                    "dimensions": plan.dimensions,
                    "measures": plan.measures,
                    "date_column": plan.date_column,
                    "aggregation_grain": plan.aggregation_grain,
                    "supports_comparison": plan.supports_comparison,
                },
                "layout": layout_dict,
                "drilldown": {
                    "enabled": bool(plan.drilldown_dimension or plan.dimensions),
                    "dimension": plan.drilldown_dimension or (plan.dimensions[0] if plan.dimensions else None),
                },
                "result_id": res.get("result_id"),
                "rows": res.get("rows") or [],
                "display_rows": res.get("display_rows"),
                "columns": res.get("columns") or [],
                "row_count": res.get("row_count", len(res.get("rows") or [])),
                "total_row_count": res.get("total_row_count", res.get("row_count", 0)),
                "pagination": res.get("pagination"),
                "column_semantics": resolve_widget_column_semantics(res),
                "currency_conversion": res.get("currency_conversion"),
                "limitations": res.get("limitations") or [],
                "status": res.get("status", "ready"),
                "error": res.get("error"),
            }

        # SQLite/DataFrame in-memory connectors run safely sequentially; networked SQL connectors
        # run with bounded concurrency to reduce wall-clock dashboard build latency.
        use_parallel = (
            kind == "sql"
            and str(source_schema.get("dialect") or "").lower() not in {"sqlite", "duckdb"}
            and len(widget_plans) > 1
            and ATLAS_DASHBOARD_MAX_CONCURRENCY > 1
        )
        if not use_parallel:
            return [run_one(p) for p in widget_plans]

        ordered: list[dict[str, Any] | None] = [None] * len(widget_plans)
        with ThreadPoolExecutor(max_workers=min(ATLAS_DASHBOARD_MAX_CONCURRENCY, len(widget_plans))) as pool:
            future_map = {pool.submit(run_one, plan): idx for idx, plan in enumerate(widget_plans)}
            for fut in as_completed(future_map):
                idx = future_map[fut]
                try:
                    ordered[idx] = fut.result()
                except Exception as exc:
                    plan = widget_plans[idx]
                    ordered[idx] = {
                        "id": plan.id,
                        "widget_key": plan.id,
                        "widget_type": plan.widget_type,
                        "title": plan.title,
                        "question": plan.question,
                        "source_id": source_id,
                        "layout": plan.layout.model_dump(),
                        "visualization": {"recommended": False},
                        "rows": [],
                        "columns": [],
                        "row_count": 0,
                        "status": "error",
                        "error": "This visualization could not be generated right now.",
                    }
        return [item for item in ordered if item is not None]

    @staticmethod
    def _infer_filter_from_request(
        question: str,
        source_schema: dict[str, Any],
        existing_filters: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        from agent.dashboard.profiler import classify_column_kind
        existing_pairs = {(f.get("table"), f.get("column")) for f in existing_filters if isinstance(f, dict)}
        wants_date = bool(re.search(r"\b(?:date|time|month|year|period|range|calendar)\b", question, re.I))
        q_tokens = _question_tokens(question)

        best: tuple[float, str, str, str] | None = None
        for t_name, t_meta in (source_schema.get("tables") or {}).items():
            for c_name, c_meta in ((t_meta or {}).get("columns") or {}).items():
                if (t_name, c_name) in existing_pairs or is_sensitive_column(c_name):
                    continue
                kind = classify_column_kind(c_name, c_meta)
                if wants_date and kind == "temporal":
                    score = 10.0
                    c_tokens = set(re.findall(r"[a-zA-Z0-9]+", c_name.casefold()))
                    score += 3.0 * len(q_tokens & c_tokens)
                    if best is None or score > best[0]:
                        best = (score, t_name, c_name, "date_range")
                elif not wants_date and kind in {"categorical", "boolean"}:
                    c_tokens = set(re.findall(r"[a-zA-Z0-9]+", f"{t_name}_{c_name}".casefold()))
                    overlap = len(q_tokens & c_tokens)
                    if overlap > 0:
                        score = 5.0 * overlap
                        if best is None or score > best[0]:
                            best = (score, t_name, c_name, "category")
        if best is None:
            return None
        _, t_name, c_name, f_type = best
        label = re.sub(r"[_\-]+", " ", c_name).strip().title()
        return {
            "id": f"filter_{len(existing_filters) + 1}_{c_name}",
            "label": label,
            "table": t_name,
            "column": c_name,
            "filter_type": f_type,
            "options": [],
            "value": None,
        }

    @staticmethod
    def _merge_persisted_with_runtime(persisted: dict[str, Any], runtime_widgets: list[dict[str, Any]]) -> dict[str, Any]:
        by_id = {str(w.get("id")): w for w in runtime_widgets}
        merged_widgets = []
        for pw in persisted.get("widgets") or []:
            rw = by_id.get(str(pw.get("id")), {})
            merged_widgets.append({**pw, **rw})
        return {**persisted, "widgets": merged_widgets}

    @staticmethod
    def _wrap_chat_result(dashboard: dict[str, Any], answer: str, timing: dict[str, Any]) -> dict[str, Any]:
        from agent.followup_suggestions import generate_dashboard_follow_up_suggestions
        return {
            "rows": [],
            "columns": [],
            "row_count": 0,
            "total_row_count": 0,
            "answer": answer,
            "dashboard": dashboard,
            "verification": {"status": "VERIFIED", "scope": "dashboard_verified_sql"},
            "visualization": {"recommended": False},
            "follow_up_suggestions": generate_dashboard_follow_up_suggestions(
                dashboard,
                max_suggestions=4,
            ),
            "performance": timing,
        }
