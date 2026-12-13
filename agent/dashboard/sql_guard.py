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

from security.sql_validator import sql_for_parsing


@dataclass
class AnalyticalCheckResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    repair_instructions: list[str] = field(default_factory=list)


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


def _is_aggregated_node(node: exp.Expression) -> bool:
    return bool(node.find(exp.AggFunc))


def _contains_additive_agg(node: exp.Expression) -> bool:
    for agg in node.find_all(exp.AggFunc):
        if isinstance(agg, (exp.Sum, exp.Avg)):
            return True
        if isinstance(agg, exp.Count) and not agg.find(exp.Distinct):
            return True
    return False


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

    try:
        parseable = sql_for_parsing(sql, parameter_style="named")
        tree = sqlglot.parse_one(parseable, read=_read_dialect(dialect))
    except Exception:
        # Syntax errors are already handled by validate_select / validate_sql_structure.
        return AnalyticalCheckResult(passed=True)

    canon = _canonical_table_map(source_schema)
    card_index = _build_cardinality_index(source_schema, profile, canon)
    declared_tables = (source_schema or {}).get("tables") or {}

    def resolve_phys(node: exp.Table) -> str | None:
        key = f"{node.db}.{node.name}" if node.db else node.name
        return canon.get(str(key).casefold()) or canon.get(str(node.name).casefold())

    for sc in traverse_scope(tree):
        select_expr = sc.expression
        if not isinstance(select_expr, exp.Select):
            continue

        # Map alias -> physical table (for direct physical tables in this scope).
        alias_to_phys: dict[str, str] = {}
        phys_tables_in_scope: list[str] = []
        for alias, (_, src) in sc.selected_sources.items():
            if isinstance(src, exp.Table):
                pt = resolve_phys(src)
                if pt:
                    alias_to_phys[str(alias).casefold()] = pt
                    if pt not in phys_tables_in_scope:
                        phys_tables_in_scope.append(pt)

        selects = list(select_expr.selects or [])
        has_any_agg = any(_is_aggregated_node(s) for s in selects)
        group_node = select_expr.args.get("group")

        # ------------------------------------------------------------------
        # 1. Join Fanout, Double Counting & Chasm Trap Checks
        # ------------------------------------------------------------------
        if has_any_agg and len(phys_tables_in_scope) >= 2:
            # Find which tables have additive aggregates (SUM/AVG/non-distinct COUNT) in SELECT.
            aggregated_tables: set[str] = set()
            for sel in selects:
                if not _contains_additive_agg(sel):
                    continue
                for agg in sel.find_all(exp.AggFunc):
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
                        f"Potential double counting / join fanout: aggregating columns from '{parent_t}' "
                        f"while joining directly to one-to-many or many-to-many table(s) {', '.join(child_joins)} "
                        f"in the same SELECT scope."
                    )
                    if strict_fanout:
                        errors.append(msg)
                        repairs.append(
                            f"Pre-aggregate measures from '{parent_t}' and {', '.join(child_joins)} in separate CTEs "
                            f"grouped by their shared join key before joining them."
                        )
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
                        f"Chasm trap / row multiplication: table '{hub}' is joined simultaneously to multiple "
                        f"one-to-many tables ({', '.join(many_children)}) in the same aggregated query."
                    )
                    if strict_fanout:
                        errors.append(msg)
                        repairs.append(
                            f"Aggregate each child table ({', '.join(many_children)}) in its own CTE keyed by "
                            f"'{hub}' before joining to '{hub}'."
                        )
                    else:
                        warnings.append(msg)

        # ------------------------------------------------------------------
        # 2. Grouping Grain Consistency Check
        # ------------------------------------------------------------------
        if has_any_agg:
            group_exprs = list(group_node.expressions or []) if group_node else []
            group_sql_keys = {g.sql().casefold() for g in group_exprs}
            group_col_names = {
                str(g.name).casefold() for g in group_exprs if isinstance(g, exp.Column)
            }
            # Allow positional GROUP BY 1, 2
            positional_groups = {
                int(g.this) for g in group_exprs
                if isinstance(g, exp.Literal) and not g.is_string and str(g.this).isdigit()
            }
            for idx, sel in enumerate(selects, start=1):
                if _is_aggregated_node(sel):
                    continue
                inner = _strip_alias_and_parens(sel)
                if isinstance(inner, exp.Literal):
                    continue
                if idx in positional_groups:
                    continue
                alias_cf = str(sel.alias).casefold() if isinstance(sel, exp.Alias) and sel.alias else ""
                inner_sql_cf = inner.sql().casefold()
                if inner_sql_cf in group_sql_keys or (alias_cf and alias_cf in group_sql_keys):
                    continue
                # Check if all columns referenced outside aggregates are covered by GROUP BY.
                referenced_cols = list(inner.find_all(exp.Column))
                if not referenced_cols:
                    continue
                uncovered = [
                    c for c in referenced_cols
                    if c.sql().casefold() not in group_sql_keys and str(c.name).casefold() not in group_col_names
                ]
                if uncovered:
                    col_list = ", ".join(sorted({c.sql() for c in uncovered}))
                    errors.append(
                        f"Grouping grain mismatch: non-aggregated SELECT column(s) ({col_list}) are missing from GROUP BY."
                    )
                    repairs.append(
                        f"Include {col_list} in the GROUP BY clause or wrap them in an explicit aggregate function."
                    )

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
