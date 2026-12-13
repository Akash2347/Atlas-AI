"""Safely bind inline string values in common MySQL filter predicates.

Only transform a plan that has no pre-existing placeholders or parameters.
Other cases are left untouched for the existing SQL validator/repair path.
This is a correctness guard, not a substitute for validating SQL or using a
read-only database account.
"""
from __future__ import annotations

import re
from typing import Any

from sqlglot import exp, parse_one

from agent.sql_identifier_repair import resolve_sql_dialect


_TOKEN_PREFIX = "__ATLAS_SQL_BIND_"


def parameterize_sql(sql: str, parameters: list[Any] | None = None,
                     dialect: str = "mysql", parameter_style: str = "format") -> tuple[str, list[Any]]:
    """Bind filter string literals without hardcoded column/table/value names.

    Supports column-to-string comparisons, IN lists, BETWEEN bounds and LIKE.
    Preserves legitimate function format strings, CASE output labels, etc.
    Does not modify queries with existing placeholders/parameters; those are
    handled by the existing validation/repair path to avoid bind-order errors.
    """
    params = list(parameters or [])
    if not isinstance(sql, str) or not sql.strip():
        return sql, params

    # Never rewrite queries that already use binds. Mixing inline literals with
    # existing binds requires a more sophisticated token-level order merge.
    # The existing coverage validator will reject any remaining inline filters.
    has_placeholders=bool("%s" in sql or "?" in sql or re.search(r"(?<!:):[A-Za-z_]\w*\b", sql))
    if has_placeholders:
        return sql, params
    
    params=[]
    tree = parse_one(sql, read=resolve_sql_dialect(dialect))
    candidates: list[exp.Literal] = []
    seen: set[int] = set()

    def add(value):
        if isinstance(value, exp.Literal) and value.is_string and id(value) not in seen:
            seen.add(id(value))
            candidates.append(value)

    comparison_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT,
                        exp.LTE, exp.Like, exp.ILike)
    for node in tree.walk():
        if isinstance(node, comparison_types):
            left, right = node.left, node.right
            # Bind only column comparisons, not literal-only computations.
            if isinstance(left, exp.Column):
                add(right)
            elif isinstance(right, exp.Column):
                add(left)
        elif isinstance(node, exp.In) and isinstance(node.this, exp.Column):
            if not node.args.get("query"):
                for value in node.expressions:
                    add(value)
        elif isinstance(node, exp.Between) and isinstance(node.this, exp.Column):
            add(node.args.get("low"))
            add(node.args.get("high"))

    if not candidates:
        return sql, params

    # Use unique AST identifier tokens rather than raw string replacement.
    # Sorting by their positions in rendered SQL guarantees DB-API bind order,
    # even when AST traversal order differs from SQL expression order.
    values: dict[str, str] = {}
    for index, literal in enumerate(candidates):
        token = f"{_TOKEN_PREFIX}{index}__"
        values[token] = literal.this
        literal.replace(exp.Var(this=token))

    rendered = tree.sql(dialect=resolve_sql_dialect(dialect))
    token_pattern = re.compile(r"__ATLAS_SQL_BIND_\d+__")
    ordered: list[str] = []

    def replace_token(match):
        token = match.group(0)
        if token not in values:
            raise ValueError("Unexpected SQL binding token")
        ordered.append(values[token])
        return "%s" if parameter_style == "format" else f":p{len(ordered)-1}"

    rewritten = token_pattern.sub(replace_token, rendered)
    if len(ordered) != len(values):
        raise ValueError("SQL binding conversion did not preserve all values")
    return rewritten, ordered
