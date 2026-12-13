"""Repair same-SELECT GROUP BY aliases for dialects that disallow them.

Only expands aliases representing scalar expressions; never guesses schema columns.
Existing query safety and execution checks must still run after this transform.
"""
from __future__ import annotations


def repair_group_by_aliases(sql: str, dialect: str) -> str:
    from agent.sql_dialect import normalize_dialect
    target = normalize_dialect(dialect)
    if target not in {"tsql", "postgres", "oracle"}:
        return sql

    from sqlglot import parse, exp
    from sqlglot.errors import ErrorLevel

    statements = parse(sql, read=target, error_level=ErrorLevel.RAISE)
    if len(statements) != 1 or statements[0] is None:
        raise ValueError("Expected one SQL statement")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise ValueError("Expected a read-only query")

    changed = False
    for select in tree.find_all(exp.Select):
        group = select.args.get("group")
        if group is None:
            continue
        aliases = {}
        for projection in select.expressions:
            if isinstance(projection, exp.Alias):
                aliases[projection.alias.casefold()] = projection.this
        if not aliases:
            continue
        new_groups = []
        select_changed = False
        for group_expr in group.expressions:
            if isinstance(group_expr, exp.Column) and not group_expr.table:
                replacement = aliases.get(group_expr.name.casefold())
                if replacement is not None and not isinstance(replacement, exp.Column):
                    if replacement.find(exp.AggFunc) or replacement.find(exp.Window):
                        raise ValueError("GROUP BY references an aggregate/window alias")
                    new_groups.append(replacement.copy())
                    select_changed = True
                    continue
            new_groups.append(group_expr)
        if select_changed:
            group.set("expressions", new_groups)
            changed = True
    if not changed:
        return sql
    return tree.sql(dialect=target, unsupported_level=ErrorLevel.RAISE)
