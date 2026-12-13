"""Conservative schema-grounded question/SQL consistency checks.

This is NOT a semantic correctness proof. It catches detectable omissions and
hardcoded comparison values before any database query is executed. Neither
this module nor its caller contains dataset-specific table/column mappings.
"""
from __future__ import annotations

import re

from sqlglot import exp, parse_one

from agent.sql_identifier_repair import resolve_sql_dialect


def structural_literal(literal):
    """AST control arguments are distinct from user/data values."""
    parent = literal.parent
    if parent is None:
        return False
    if any(parent.args.get(key) is literal for key in ("unit", "format", "zone")):
        return True
    if isinstance(parent, exp.Anonymous):
        arguments = parent.expressions
        if literal in arguments:
            position = arguments.index(literal)
            function = parent.name.upper()
            if function in {"DATE", "DATETIME"} and position > 0:
                return True
            if function in {"STRFTIME", "PRINTF"} and position == 0:
                return True
    if not literal.is_string:
        if isinstance(parent, (exp.Limit, exp.Offset, exp.Group, exp.Ordered)):
            return True
        if literal.find_ancestor(exp.WindowSpec):
            return True
    return False


def _mentioned(text: str, identifier: str) -> bool:
    """Match complete table/column identifiers (including spaces/underscores)."""
    words = re.findall(r"[a-z0-9]+", str(identifier).lower())
    if not words:
        return False
    return bool(re.search(r"(?<![a-z0-9])" + r"[\s_]+".join(map(re.escape, words)) + r"(?![a-z0-9])", text.lower()))


def validate_question_coverage(
    question: str, sql: str, parameters: list, schema: dict,
    dialect: str = "mysql", parameter_style: str = "format",
) -> None:
    """Check explicit source, grouping and literal-filter coverage without
    mistaking output aliases or CTE columns for physical identifiers.

    Physical schema validation is the SQLExecutor's responsibility. This check
    is deliberately conservative: it never invents semantic join requirements.
    """
    if not schema or not schema.get("tables"):
        return
    from security.sql_validator import sql_for_parsing
    from sqlglot.optimizer.scope import traverse_scope
    tree = parse_one(sql_for_parsing(sql, parameter_style), read=resolve_sql_dialect(dialect))
    if tree is None:
        raise ValueError("Generated SQL could not be parsed.")
    tables = schema["tables"]
    actual = {str(name).casefold() for name in tables}
    physical = {t.name.casefold() for scope in traverse_scope(tree)
                for t in scope.sources.values() if isinstance(t, exp.Table)}
    # Explicitly named tables are mandatory. Also treat a question that
    # mentions multiple *distinct, verified* table names as a multi-source
    # request; do not silently omit one of the requested sources. A single
    # ordinary word that happens to be a table name is not enough.
    named_tables = {name for name in tables if _mentioned(question, name)}
    required = {name for name in tables if _explicit_table_reference(question, name)}
    if len(named_tables) >= 2:
        required.update(named_tables)
    missing = [name for name in required if name.casefold() not in physical]
    if missing:
        raise ValueError("SQL omits table(s) explicitly requested by the question: " + ", ".join(sorted(missing)))

    # A simple SELECT with an explicit dimension must project AND group by it.
    # Complex nested/window queries require scope-aware semantic analysis and
    # should not be rejected by a shallow outer-SELECT heuristic.
    selections = list(tree.find_all(exp.Select))
    if len(selections) == 1 and not any(tree.find_all(exp.Window)):
        select = selections[0]
        grouped = select.args.get("group")
        visible = {col.name.casefold() for item in select.expressions
                   for col in item.find_all(exp.Column)}
        grouped_names = ({col.name.casefold() for item in grouped.expressions
                          for col in item.find_all(exp.Column)} if grouped else set())
        aliases = {item.alias.casefold(): {col.name.casefold() for col in item.find_all(exp.Column)}
                   for item in select.expressions if isinstance(item, exp.Alias) and item.alias}
        grouped_names.update(name for alias in aliases
                             for name in aliases[alias]
                             if alias in grouped_names)
        for table in tables.values():
            for name in table.get("columns", {}):
                tokens = re.findall(r"[a-z0-9]+", str(name).casefold())
                phrase = r"[\s_]+".join(map(re.escape, tokens))
                if tokens and re.search(r"\b(?:by|per|each|every)\s+(?:the\s+)?" + phrase + r"s?\b", question, re.I):
                    if name.casefold() not in visible or name.casefold() not in grouped_names:
                        raise ValueError("SQL does not preserve the requested breakdown by " + name)

    # A bare row count does not answer a request to show matching records.
    # Only apply to a single SELECT, not multi-stage/CTE/window analytics.
    if len(selections) == 1:
        select = selections[0]
        projections = [item.this if isinstance(item, exp.Alias) else item
                       for item in select.expressions]
        count_only = (len(projections) == 1 and
                      isinstance(projections[0], exp.Count) and
                      not select.args.get("group"))
        asks_for_count = bool(re.search(
            r"\b(?:count|how many|number of|total number of)\b",
            question, flags=re.IGNORECASE,
        ))
        if count_only and not asks_for_count:
            raise ValueError(
                "SQL returns only a row count, but the question did not request a count. "
                "Return the requested records or measures instead."
            )

    # LAG means "previous observed row", not "previous calendar year".
    # With gaps in the data it silently gives incorrect YoY growth, so require
    # an explicit continuity comparison when LAG drives a YoY answer.
    # A self-join against year +/- 1 does not use LAG and needs no extra rule.
    if re.search(r"\b(?:year[\s-]*over[\s-]*year|yoy)\b", question, re.I):
        if any(isinstance(node, exp.Lag) for node in tree.walk()):
            def is_one(node):
                return isinstance(node, exp.Literal) and not node.is_string and str(node.this) in {"1", "1.0"}

            has_consecutive_predicate = any(
                isinstance(predicate, exp.EQ)
                and any(
                    isinstance(part, (exp.Add, exp.Sub))
                    and (is_one(part.left) or is_one(part.right))
                    and (isinstance(part.left, exp.Column) or isinstance(part.right, exp.Column))
                    for part in predicate.walk()
                )
                for predicate in tree.walk()
            )
            if not has_consecutive_predicate:
                raise ValueError(
                    "A LAG-based year-over-year comparison must verify consecutive "
                    "calendar years (or use a self-join on year +/- 1). "
                    "The previous available row is not necessarily the previous year."
                )

    # Hardcoded predicate strings are rejected, while format strings and
    # output labels in other expressions are permitted.
    predicates = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
                  exp.Like, exp.ILike, exp.Between, exp.In)
    for node in tree.walk():
        if isinstance(node, predicates) and any(
            value.is_string and not structural_literal(value) for value in node.find_all(exp.Literal)
        ):
            raise ValueError("A string filter was embedded as a literal; bind its value instead.")


def _explicit_table_reference(question: str, table_name: str) -> bool:
    """
    Detect explicit references to an actual table.

    Does not treat ordinary business terminology as
    a mandatory table reference.
    """
    name = re.escape(table_name)

    patterns = [
        # Backtick-quoted table identifiers
        rf"`{name}`",

        # Quoted table identifiers
        rf'"{name}"',

        # Explicit table references
        rf"\btable\s+(?:named\s+|called\s+)?{name}\b",

        # "from sales table", "using sales table"
        rf"\b(?:from|using|in|of)\s+(?:the\s+)?{name}\s+table\b",

        # "sales table"
        rf"\b{name}\s+table\b",
    ]

    return any(
        re.search(pattern, question, flags=re.IGNORECASE)
        for pattern in patterns
    )
