"""Analytical SQL correctness & join-fanout guard extending Atlas's SQLVerifier.

Detects analytical defects that syntactically valid SQL can still exhibit:
- Join fanout / double-counting (aggregating parent measures across a 1:N join)
- Chasm traps (joining two 1:N child tables to one parent in the same aggregation scope)
- Many-to-many aggregation multiplication without CTE pre-aggregation
- Grouping grain mismatches (non-aggregated SELECT columns missing from GROUP BY)
- Division-by-zero / unguarded NULL denominator patterns
- Post-execution row multiplication and inconsistent result checks
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from numbers import Real
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from security.sql_validator import parse_one_cached, sql_for_parsing


@dataclass
class AnalyticalCheckResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    repair_instructions: list[str] = field(default_factory=list)
    status: str = "VALID"  # "VALID" | "INVALID" | "VALIDATION_UNRESOLVED"
    structured_errors: list[dict[str, Any]] = field(default_factory=list)


def _read_dialect(dialect: str) -> str:
    return {
        "mssql": "tsql",
        "mysql": "mysql",
        "mariadb": "mysql",
        "sqlite": "sqlite",
        "postgresql": "postgres",
    }.get(str(dialect or "sqlite").lower(), str(dialect or "sqlite").lower())


def _canonical_table_map(schema: dict[str, Any]) -> dict[str, str]:
    tables = (schema or {}).get("tables") or {}
    mapping: dict[str, str] = {}
    for key, meta in tables.items():
        mapping[str(key).casefold()] = str(key)
        if isinstance(meta, dict) and meta.get("name"):
            name = str(meta["name"])
            mapping.setdefault(name.casefold(), str(key))
            if meta.get("schema"):
                mapping[f"{meta['schema']}.{name}".casefold()] = str(key)
    return mapping


def _build_cardinality_index(
    schema: dict[str, Any],
    profile: dict[str, Any] | None,
    canon: dict[str, str],
) -> dict[tuple[str, str], str]:
    """Map directed (table_a, table_b) -> cardinality from a to b ('1:1', 'N:1', '1:N', 'M:N').

    By convention in schema relationships, `from_table` holds the FK and `to_table`
    holds the referenced PK, so `from_table -> to_table` defaults to `N:1` and
    `to_table -> from_table` defaults to `1:N` unless profiling proves `1:1` or `M:N`.
    """
    edges: dict[tuple[str, str], str] = {}
    reverse_map = {"1:1": "1:1", "N:1": "1:N", "1:N": "N:1", "M:N": "M:N"}

    for rel in (schema or {}).get("relationships") or []:
        if not isinstance(rel, dict) or rel.get("verified") is False:
            continue
        ft = canon.get(str(rel.get("from_table") or "").casefold())
        tt = canon.get(str(rel.get("to_table") or "").casefold())
        if not ft or not tt or ft == tt:
            continue
        # Default relational FK direction: child(N) -> parent(1).
        edges[(ft, tt)] = "N:1"
        edges[(tt, ft)] = "1:N"

    # Override with empirically profiled cardinalities when available.
    for rel in (profile or {}).get("relationships") or []:
        if not isinstance(rel, dict):
            continue
        ft = canon.get(str(rel.get("from_table") or "").casefold())
        tt = canon.get(str(rel.get("to_table") or "").casefold())
        card = str(rel.get("cardinality") or "")
        if ft and tt and card in reverse_map:
            edges[(ft, tt)] = card
            edges[(tt, ft)] = reverse_map[card]
    return edges


_GROUP_BY_ALIAS_DIALECTS = {"postgres", "postgresql", "mysql", "mariadb", "sqlite", "duckdb", "bigquery", "snowflake"}


def _iter_scope_nodes(node: exp.Expression, *, stop_at_window: bool = False, stop_at_agg: bool = False):
    """Yield AST nodes belonging to the current SELECT scope without descending into nested queries."""
    stack: list[exp.Expression] = [node]
    while stack:
        cur = stack.pop()
        yield cur
        if isinstance(cur, (exp.Subquery, exp.Select, exp.Union)):
            if cur is not node:
                continue
        if stop_at_window and isinstance(cur, exp.Window):
            continue
        if stop_at_agg and isinstance(cur, exp.AggFunc):
            continue
        for child in cur.iter_expressions():
            stack.append(child)


def _find_direct_agg_funcs(node: exp.Expression) -> list[exp.AggFunc]:
    """Return aggregate functions evaluated in THIS SELECT scope (excluding window functions & subqueries)."""
    aggs: list[exp.AggFunc] = []
    for cur in _iter_scope_nodes(node, stop_at_window=True):
        if isinstance(cur, exp.AggFunc):
            aggs.append(cur)
    # Also detect nested aggregate inside a window function, e.g. SUM(SUM(x)) OVER ().
    for cur in _iter_scope_nodes(node, stop_at_window=False):
        if isinstance(cur, exp.Window) and isinstance(cur.this, exp.AggFunc):
            inner_target = cur.this.this
            if isinstance(inner_target, exp.Expression):
                for inner in _iter_scope_nodes(inner_target, stop_at_window=True):
                    if isinstance(inner, exp.AggFunc):
                        aggs.append(inner)
    return aggs


def _is_aggregated_node(node: exp.Expression) -> bool:
    return bool(_find_direct_agg_funcs(node))


def _unaggregated_columns(node: exp.Expression) -> list[exp.Column]:
    """Collect columns in `node` evaluated outside any aggregate function in THIS scope.

    - Never descends into nested subqueries (validated in their own Scope).
    - Never descends into direct AggFunc arguments (those are aggregated).
    - For exp.Window (e.g. `SUM(x) OVER (PARTITION BY y)`), `x` and `y` ARE evaluated
      at the post-GROUP-BY row level, so they must be grouped or wrapped in an inner AggFunc.
    """
    cols: list[exp.Column] = []

    def _walk(cur: exp.Expression, in_window_fn_head: bool = False) -> None:
        if cur is not node and isinstance(cur, (exp.Subquery, exp.Select, exp.Union)):
            return
        if isinstance(cur, exp.Window):
            # Walk window function's argument(s), PARTITION BY, and ORDER BY.
            # If cur.this is e.g. SUM(x), SUM is the window operator, so its argument x
            # is NOT aggregated unless x itself contains an AggFunc (e.g. SUM(SUM(x)) OVER ()).
            if isinstance(cur.this, exp.Expression):
                _walk(cur.this, in_window_fn_head=isinstance(cur.this, exp.AggFunc))
            for child in cur.iter_expressions():
                if child is not cur.this:
                    _walk(child, in_window_fn_head=False)
            return
        if isinstance(cur, exp.AggFunc):
            if in_window_fn_head:
                # Top-level window operator (e.g. SUM in SUM(x) OVER ()): inspect its arguments.
                for child in cur.iter_expressions():
                    _walk(child, in_window_fn_head=False)
            # Otherwise it's a real aggregate in this SELECT scope: columns inside are aggregated.
            return
        if isinstance(cur, exp.Column):
            cols.append(cur)
            return
        for child in cur.iter_expressions():
            _walk(child, in_window_fn_head=False)

    _walk(node)
    return cols


def _contains_additive_agg(node: exp.Expression) -> bool:
    for agg in _find_direct_agg_funcs(node):
        if isinstance(agg, (exp.Sum, exp.Avg)):
            return True
        if isinstance(agg, exp.Count) and not agg.find(exp.Distinct):
            return True
    return False


def _scope_label(sc: Scope) -> str:
    if sc.is_root:
        return "outer SELECT"
    if sc.is_cte:
        parent_cte = sc.expression.find_ancestor(exp.CTE)
        name = parent_cte.alias_or_name if parent_cte is not None else ""
        return f"CTE '{name}'" if name else "CTE SELECT"
    if sc.is_derived_table:
        parent_sub = sc.expression.find_ancestor(exp.Subquery)
        name = parent_sub.alias_or_name if parent_sub is not None else ""
        return f"derived table '{name}'" if name else "derived table SELECT"
    if sc.is_union:
        return "UNION branch SELECT"
    return "subquery SELECT"


def _strip_alias_and_parens(node: exp.Expression) -> exp.Expression:
    cur = node
    while isinstance(cur, (exp.Alias, exp.Paren)):
        cur = cur.this
    return cur


def _has_zero_guard(denom: exp.Expression) -> bool:
    if isinstance(denom, exp.Literal):
        try:
            return float(denom.this) != 0.0
        except Exception:
            return True
    for func in denom.find_all(exp.Nullif):
        return True
    for case in denom.find_all(exp.Case):
        return True
    for anon in denom.find_all(exp.Anonymous):
        if str(anon.name).upper() in {"NULLIF", "GREATEST", "COALESCE"}:
            return True
    return False


def validate_analytical_sql(
    sql: str,
    source_schema: dict[str, Any],
    dialect: str,
    *,
    profile: dict[str, Any] | None = None,
    strict_fanout: bool = True,
) -> AnalyticalCheckResult:
    """Validate join fanout, double counting, grouping grain, and division safety."""
    errors: list[str] = []
    warnings: list[str] = []
    repairs: list[str] = []
    structured_errors: list[dict[str, Any]] = []
    norm_dialect = _read_dialect(dialect)

    try:
        parseable = sql_for_parsing(sql, parameter_style="named")
        tree = parse_one_cached(parseable, norm_dialect)
    except Exception:
        # Syntax errors are already handled by validate_select / validate_sql_structure.
        return AnalyticalCheckResult(passed=True)

    canon = _canonical_table_map(source_schema)
    card_index = _build_cardinality_index(source_schema, profile, canon)
    declared_tables = (source_schema or {}).get("tables") or {}

    def resolve_phys(node: exp.Table) -> str | None:
        key = f"{node.db}.{node.name}" if node.db else node.name
        return canon.get(str(key).casefold()) or canon.get(str(node.name).casefold())

    try:
        scopes = list(traverse_scope(tree))
    except Exception as exc:
        return AnalyticalCheckResult(
            passed=True,
            status="VALIDATION_UNRESOLVED",
            warnings=[f"Scope analysis could not resolve SQL structure safely ({type(exc).__name__})."],
        )

    for sc in scopes:
        select_expr = sc.expression
        if not isinstance(select_expr, exp.Select):
            continue

        scope_name = _scope_label(sc)
        # Map alias -> physical table (for direct physical tables in this scope),
        # and track ALL source relation names (physical tables, CTEs, derived tables).
        alias_to_phys: dict[str, str] = {}
        phys_tables_in_scope: list[str] = []
        source_relation_names: list[str] = []
        for alias, (_, src) in sc.selected_sources.items():
            source_relation_names.append(str(alias))
            if isinstance(src, exp.Table):
                pt = resolve_phys(src)
                if pt:
                    alias_to_phys[str(alias).casefold()] = pt
                    if pt not in phys_tables_in_scope:
                        phys_tables_in_scope.append(pt)

        selects = list(select_expr.selects or [])
        group_node = select_expr.args.get("group")
        having_node = select_expr.args.get("having")
        has_direct_agg = any(_is_aggregated_node(s) for s in selects)
        is_aggregated_scope = bool(has_direct_agg or group_node is not None or having_node is not None)

        # ------------------------------------------------------------------
        # 1. Join Fanout, Double Counting & Chasm Trap Checks
        # ------------------------------------------------------------------
        if has_direct_agg and len(phys_tables_in_scope) >= 2:
            # Find which tables have additive aggregates (SUM/AVG/non-distinct COUNT) in SELECT.
            aggregated_tables: set[str] = set()
            for sel in selects:
                if not _contains_additive_agg(sel):
                    continue
                for agg in _find_direct_agg_funcs(sel):
                    if isinstance(agg, exp.Count) and agg.find(exp.Distinct):
                        continue
                    for col in agg.find_all(exp.Column):
                        if col.table:
                            pt = alias_to_phys.get(str(col.table).casefold())
                            if pt:
                                aggregated_tables.add(pt)
                        else:
                            # Unqualified column: locate physical table declaring it in this scope.
                            c_cf = str(col.name).casefold()
                            owners = [
                                pt for pt in phys_tables_in_scope
                                if c_cf in {str(k).casefold() for k in (declared_tables.get(pt, {}).get("columns") or {})}
                            ]
                            if len(owners) == 1:
                                aggregated_tables.add(owners[0])

            # Check if any aggregated parent table P is joined directly to a 1:N child C or M:N table.
            for parent_t in sorted(aggregated_tables):
                child_joins = [
                    other for other in phys_tables_in_scope
                    if other != parent_t and card_index.get((parent_t, other)) in {"1:N", "M:N"}
                ]
                if child_joins:
                    msg = (
                        f"Potential double counting / join fanout in {scope_name}: aggregating columns from '{parent_t}' "
                        f"while joining directly to one-to-many or many-to-many table(s) {', '.join(child_joins)} "
                        f"in the same SELECT scope."
                    )
                    repair_msg = (
                        f"In {scope_name}, pre-aggregate measures from '{parent_t}' and {', '.join(child_joins)} "
                        f"in separate CTEs grouped by their shared join key before joining them."
                    )
                    if strict_fanout:
                        errors.append(msg)
                        repairs.append(repair_msg)
                        structured_errors.append({
                            "scope": scope_name,
                            "expression": parent_t,
                            "source_relations": source_relation_names,
                            "rule": "join_fanout",
                            "reason": msg,
                            "expected_correction": repair_msg,
                        })
                    else:
                        warnings.append(msg)

            # Check for Chasm Trap: a table P in this scope joined to >= 2 distinct 1:N child tables.
            for hub in phys_tables_in_scope:
                many_children = [
                    other for other in phys_tables_in_scope
                    if other != hub and card_index.get((hub, other)) in {"1:N", "M:N"}
                ]
                if len(many_children) >= 2:
                    msg = (
                        f"Chasm trap / row multiplication in {scope_name}: table '{hub}' is joined simultaneously to multiple "
                        f"one-to-many tables ({', '.join(many_children)}) in the same aggregated query."
                    )
                    repair_msg = (
                        f"In {scope_name}, aggregate each child table ({', '.join(many_children)}) in its own CTE keyed by "
                        f"'{hub}' before joining to '{hub}'."
                    )
                    if strict_fanout:
                        errors.append(msg)
                        repairs.append(repair_msg)
                        structured_errors.append({
                            "scope": scope_name,
                            "expression": hub,
                            "source_relations": source_relation_names,
                            "rule": "chasm_trap",
                            "reason": msg,
                            "expected_correction": repair_msg,
                        })
                    else:
                        warnings.append(msg)

        # ------------------------------------------------------------------
        # 2. Scope-Aware Grouping Grain Consistency Check (SELECT & HAVING)
        # ------------------------------------------------------------------
        if is_aggregated_scope:
            group_exprs = list(group_node.expressions or []) if group_node else []
            group_sql_keys = {_strip_alias_and_parens(g).sql(dialect=norm_dialect).casefold() for g in group_exprs}
            group_sql_generic = {_strip_alias_and_parens(g).sql().casefold() for g in group_exprs}
            group_col_names: set[str] = set()
            group_qual_cols: set[tuple[str, str]] = set()
            for g in group_exprs:
                g_inner = _strip_alias_and_parens(g)
                if isinstance(g_inner, exp.Column):
                    group_col_names.add(str(g_inner.name).casefold())
                    if g_inner.table:
                        group_qual_cols.add((str(g_inner.table).casefold(), str(g_inner.name).casefold()))

            # Positional GROUP BY 1, 2 (supported in postgres, mysql, sqlite, duckdb, etc.)
            positional_groups = {
                int(g.this) for g in group_exprs
                if isinstance(g, exp.Literal) and not g.is_string and str(g.this).isdigit()
            }
            for pos in positional_groups:
                if 1 <= pos <= len(selects):
                    pos_inner = _strip_alias_and_parens(selects[pos - 1])
                    group_sql_keys.add(pos_inner.sql(dialect=norm_dialect).casefold())
                    group_sql_generic.add(pos_inner.sql().casefold())
                    if isinstance(pos_inner, exp.Column):
                        group_col_names.add(str(pos_inner.name).casefold())
                        if pos_inner.table:
                            group_qual_cols.add((str(pos_inner.table).casefold(), str(pos_inner.name).casefold()))

            # Build SELECT projection alias map for this scope (for dialect GROUP BY alias & HAVING alias).
            select_alias_to_expr: dict[str, exp.Expression] = {}
            select_agg_aliases: set[str] = set()
            select_grouped_aliases: set[str] = set()
            allow_group_by_alias = norm_dialect in _GROUP_BY_ALIAS_DIALECTS
            for idx, sel in enumerate(selects, start=1):
                if isinstance(sel, exp.Alias) and sel.alias:
                    alias_cf = str(sel.alias).casefold()
                    inner_expr = _strip_alias_and_parens(sel)
                    select_alias_to_expr[alias_cf] = inner_expr
                    if _is_aggregated_node(inner_expr) and not _unaggregated_columns(inner_expr):
                        select_agg_aliases.add(alias_cf)
                    if (
                        idx in positional_groups
                        or (allow_group_by_alias and (alias_cf in group_sql_keys or alias_cf in group_sql_generic or alias_cf in group_col_names))
                    ):
                        select_grouped_aliases.add(alias_cf)
                        group_sql_keys.add(inner_expr.sql(dialect=norm_dialect).casefold())
                        group_sql_generic.add(inner_expr.sql().casefold())
                        if isinstance(inner_expr, exp.Column):
                            group_col_names.add(str(inner_expr.name).casefold())

            def _col_is_grouped(col: exp.Column) -> bool:
                c_sql_d = col.sql(dialect=norm_dialect).casefold()
                c_sql_g = col.sql().casefold()
                c_name = str(col.name).casefold()
                if c_sql_d in group_sql_keys or c_sql_g in group_sql_generic:
                    return True
                if col.table:
                    if (str(col.table).casefold(), c_name) in group_qual_cols:
                        return True
                    # If GROUP BY has unqualified `col`, it covers `alias.col` when in same scope.
                    if c_name in group_col_names and not any(t != str(col.table).casefold() and n == c_name for t, n in group_qual_cols):
                        return True
                else:
                    if c_name in group_col_names:
                        return True
                return False

            def _expr_is_grouped(expr: exp.Expression) -> bool:
                e_inner = _strip_alias_and_parens(expr)
                if e_inner.sql(dialect=norm_dialect).casefold() in group_sql_keys:
                    return True
                if e_inner.sql().casefold() in group_sql_generic:
                    return True
                return False

            # Validate SELECT projections in this aggregated scope
            for idx, sel in enumerate(selects, start=1):
                inner = _strip_alias_and_parens(sel)
                if isinstance(inner, (exp.Literal, exp.Star)):
                    continue
                if idx in positional_groups or _expr_is_grouped(inner):
                    continue
                alias_cf = str(sel.alias).casefold() if isinstance(sel, exp.Alias) and sel.alias else ""
                if alias_cf and alias_cf in select_grouped_aliases:
                    continue

                # Check every column evaluated outside an aggregate function in this scope.
                # Note: if `inner` is e.g. `YEAR(booking_date)` and `GROUP BY YEAR(booking_date)`,
                # `_expr_is_grouped(inner)` already matched above. Also check if sub-expressions
                # (like `DATEFROMPARTS(...)` inside `CAST(DATEFROMPARTS(...) AS DATE)`) match GROUP BY.
                unagg_cols = _unaggregated_columns(inner)
                if not unagg_cols:
                    continue
                uncovered: list[exp.Column] = []
                for col in unagg_cols:
                    if _col_is_grouped(col):
                        continue
                    # Check if any ancestor expression within `inner` is directly in GROUP BY
                    anc = col.parent
                    covered_by_expr = False
                    while anc is not None and anc is not sel:
                        if _expr_is_grouped(anc):
                            covered_by_expr = True
                            break
                        anc = anc.parent
                    if not covered_by_expr:
                        uncovered.append(col)

                if uncovered:
                    col_list = ", ".join(sorted({c.sql(dialect=norm_dialect) for c in uncovered}))
                    src_desc = ", ".join(source_relation_names) or "current scope"
                    msg = (
                        f"Grouping grain mismatch in {scope_name}: non-aggregated SELECT column(s) "
                        f"({col_list}) from [{src_desc}] are missing from GROUP BY."
                    )
                    repair_msg = (
                        f"In {scope_name} (sources: {src_desc}), either add `{col_list}` to the GROUP BY clause "
                        f"if it defines the output grain, or aggregate `{col_list}` (e.g. SUM/MIN/MAX/COUNT) if it is a measure."
                    )
                    errors.append(msg)
                    repairs.append(repair_msg)
                    structured_errors.append({
                        "scope": scope_name,
                        "expression": sel.sql(dialect=norm_dialect),
                        "offending_columns": sorted({c.sql(dialect=norm_dialect) for c in uncovered}),
                        "source_relations": source_relation_names,
                        "rule": "grouping_grain",
                        "reason": msg,
                        "expected_correction": repair_msg,
                    })

            # Validate HAVING clause in this aggregated scope
            if having_node is not None and isinstance(having_node.this, exp.Expression):
                having_unagg = _unaggregated_columns(having_node.this)
                bad_having: list[exp.Column] = []
                for col in having_unagg:
                    c_name = str(col.name).casefold()
                    if _col_is_grouped(col):
                        continue
                    # Allow SELECT aggregate or grouped alias in HAVING when unqualified (e.g. HAVING total_sales > 100)
                    if not col.table and (c_name in select_agg_aliases or c_name in select_grouped_aliases):
                        continue
                    anc = col.parent
                    covered_by_expr = False
                    while anc is not None and anc is not having_node:
                        if _expr_is_grouped(anc):
                            covered_by_expr = True
                            break
                        anc = anc.parent
                    if not covered_by_expr:
                        bad_having.append(col)
                if bad_having:
                    col_list = ", ".join(sorted({c.sql(dialect=norm_dialect) for c in bad_having}))
                    src_desc = ", ".join(source_relation_names) or "current scope"
                    msg = (
                        f"HAVING grain mismatch in {scope_name}: ungrouped column(s) ({col_list}) "
                        f"referenced in HAVING without aggregation."
                    )
                    repair_msg = (
                        f"In {scope_name}, move the filter on `{col_list}` to the WHERE clause before aggregation, "
                        f"or wrap `{col_list}` in an aggregate function in HAVING."
                    )
                    errors.append(msg)
                    repairs.append(repair_msg)
                    structured_errors.append({
                        "scope": scope_name,
                        "expression": having_node.sql(dialect=norm_dialect),
                        "offending_columns": sorted({c.sql(dialect=norm_dialect) for c in bad_having}),
                        "source_relations": source_relation_names,
                        "rule": "having_grain",
                        "reason": msg,
                        "expected_correction": repair_msg,
                    })

        # ------------------------------------------------------------------
        # 3. Division-by-Zero / NULL Denominator Safety Check
        # ------------------------------------------------------------------
        for sel in selects:
            for div in sel.find_all(exp.Div):
                denom = div.expression
                if denom is not None and not _has_zero_guard(denom):
                    warnings.append(
                        f"Division expression `{div.sql()}` does not guard against zero denominators; wrap denominator with NULLIF(..., 0)."
                    )

    return AnalyticalCheckResult(
        passed=len(errors) == 0,
        errors=list(dict.fromkeys(errors)),
        warnings=list(dict.fromkeys(warnings)),
        repair_instructions=list(dict.fromkeys(repairs)),
        status="VALID" if not errors else "INVALID",
        structured_errors=structured_errors,
    )


def validate_execution_sanity(
    rows: list[dict[str, Any]],
    columns: list[str],
    *,
    widget_type: str = "chart",
    expected_max_rows: int | None = None,
    category_field: str | None = None,
) -> list[str]:
    """Post-execution analytical checks on returned query rows."""
    issues: list[str] = []
    if not rows:
        return issues

    if expected_max_rows is not None and expected_max_rows > 0 and len(rows) > expected_max_rows * 5 and len(rows) > 500:
        issues.append(
            f"Unexpected row multiplication: returned {len(rows)} rows compared to expected bound {expected_max_rows}."
        )

    # Check non-finite numbers
    for col in columns:
        vals = [r.get(col) for r in rows]
        for v in vals:
            if isinstance(v, Real) and not isinstance(v, bool) and not math.isfinite(float(v)):
                issues.append(f"Column '{col}' contains non-finite numeric values.")
                break

    # Check duplicate category keys in charts that expect unique category grain (bar/line/pie)
    if widget_type == "chart" and category_field and category_field in columns and len(rows) > 1:
        cats = [r.get(category_field) for r in rows if r.get(category_field) is not None]
        if len(cats) != len(set(str(c) for c in cats)):
            issues.append(
                f"Duplicate category labels detected in '{category_field}'; check GROUP BY grain or series dimension."
            )

    return issues
