"""Conservative analytical checks on untrusted generated SQL.

Only rejects problems that can be identified from the user's wording and the
SQL AST. It does NOT prove business semantics or infer table relationships.
Physical identifiers and date columns come from the currently inspected schema.
"""
from __future__ import annotations

import re


class SemanticSQLValidationError(ValueError):
    """A generated SQL query has a detectable analytical defect."""


def _tokens(text: str) -> list[str]:
    # Normalize only for comparisons, never for constructing SQL identifiers.
    return re.findall(r"[a-z0-9]+", str(text).casefold())


def requested_quantity_metrics(question: str) -> list[str]:
    """Return explicitly requested 'total <metric> quantity' phrases."""
    matches = re.findall(
        r"\btotal\s+([a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,3})\s+quantit(?:y|ies)\b",
        question, flags=re.IGNORECASE,
    )
    return list(dict.fromkeys(m.strip().casefold() for m in matches))


def _date_columns(schema: dict) -> set[str]:
    names = set()
    for table in (schema.get("tables") or {}).values():
        for column, info in (table.get("columns") or {}).items():
            dtype = str(info.get("type", "") if isinstance(info, dict) else info).upper()
            if (re.search(r"DATE|TIME|TIMESTAMP", dtype)
                    or re.search(r"(?:^|_)(?:date|time|timestamp)(?:_|$)", str(column), re.I)):
                names.add(str(column).casefold())
    return names


def _has_date_window(tree, date_columns: set[str], exp) -> bool:
    if not date_columns:
        return False
    comparison_types = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.EQ)
    # Date comparisons must actually constrain rows or conditional aggregation.
    # MAX(date) in a SELECT is NOT a recent-demand filter.
    for container in tree.walk():
        if not isinstance(container, (exp.Where, exp.Case)):
            continue
        for predicate in container.walk():
            if isinstance(predicate, comparison_types) and any(
                col.name.casefold() in date_columns
                for col in predicate.find_all(exp.Column)
            ):
                return True
    return False


def _preserves_missing_rows(tree, exp) -> bool:
    # Sufficient structural patterns, not a guarantee of correct missing-row semantics.
    if any(isinstance(node, (exp.Union, exp.Except)) for node in tree.walk()):
        return True
    if any(isinstance(node, exp.Exists) for node in tree.walk()):
        return True
    if any(isinstance(node, exp.Join) and str(node.args.get("kind") or "").upper() == "FULL"
           for node in tree.walk()):
        return True
    if any(isinstance(node, exp.Is) and isinstance(node.expression, exp.Null)
           for node in tree.walk()):
        return True
    return False


def validate_semantic_sql(
    question: str, sql: str, schema: dict, *, dialect: str,
    parameter_style: str = "format",
) -> None:
    """Raise only for high-confidence omissions or unsafe aggregate structures.

    This is one layer of validation, not an endorsement of the returned numbers.
    """
    from sqlglot import exp, parse_one
    from agent.sql_identifier_repair import resolve_sql_dialect
    from security.sql_validator import sql_for_parsing

    tree = parse_one(sql_for_parsing(sql, parameter_style), read=resolve_sql_dialect(dialect))
    if tree is None:
        raise SemanticSQLValidationError("Generated SQL could not be parsed for semantic validation.")

    # A requested quantity measure must be visible in the final output. These
    # are user phrases, not assumptions about physical tables or column names.
    requested = requested_quantity_metrics(question)
    if requested:
        outer = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
        if outer is not None:
            outputs = [" ".join(_tokens(item.alias_or_name)) for item in outer.expressions
                       if getattr(item, "alias_or_name", None)]
            # Do not assume synonyms (e.g. sold vs sales) or physical schema
            # names. Count distinct quantity/total projections instead; this
            # catches omissions while accepting reasonable alias variations.
            measure_outputs = [alias for alias in outputs if any(
                word in {"total", "qty", "quantity", "quantities"}
                for word in _tokens(alias)
            )]
            if len(measure_outputs) < len(requested):
                raise SemanticSQLValidationError(
                    "The question explicitly requests " + str(len(requested)) +
                    " separate total-quantity metrics, but SQL returns only " +
                    str(len(measure_outputs)) + " named total/quantity outputs. "
                    "Return each requested measure independently using verified "
                    "sources; do not substitute one metric for another."
                )

    # Detect the common fanout error: summing measures from two independently
    # joined sources in the SAME SELECT scope. CTE-level preaggregations are fine.
    for select in tree.find_all(exp.Select):
        if not select.args.get("joins"):
            continue
        contributing_aliases = set()
        for agg in select.find_all(exp.Sum):
            if agg.find_ancestor(exp.Select) is not select:
                continue
            for column in agg.find_all(exp.Column):
                if column.find_ancestor(exp.Select) is select and column.table:
                    contributing_aliases.add(column.table.casefold())
        if len(contributing_aliases) >= 2:
            raise SemanticSQLValidationError(
                "The same SELECT sums quantities from multiple joined sources. "
                "A one-to-many join can multiply totals even if the query executes. "
                "Aggregate each independent source separately at the required grain "
                "in CTEs/subqueries, then join those grouped results using verified keys. "
                "Do not simply add more SUM() calls to the existing joined SELECT."
            )

    # Missing-counterpart questions must preserve rows absent from one source.
    # LEFT JOIN anchored to the wrong side plus 'purchase_qty = 0' cannot do so.
    asks_missing = bool(re.search(
        r"\b(?:no\s+corresponding|without\s+(?:a\s+|any\s+)?(?:matching|corresponding)|"
        r"without\s+[^.]{0,45}?\s+records?|missing\s+[^.]{0,45}?\s+records?)\b",
        question, re.I,
    ))
    if asks_missing and not _preserves_missing_rows(tree, exp):
        raise SemanticSQLValidationError(
            "The question asks for records with no matching counterpart, but SQL "
            "does not demonstrate a missing-row-preserving strategy. "
            "Use NOT EXISTS, an anti-join with IS NULL, FULL JOIN, or a UNION of "
            "keys from all relevant sources before joining aggregates. "
            "Do not anchor the result solely on the table whose records may be absent."
        )

    # Recent-demand and explicit rolling-window questions must filter a verified
    # date column; projecting MAX(date) alone does not implement a time window.
    asks_recent = bool(re.search(
        r"\brecent\s+(?:demand|sales|purchases|activity)\b|"
        r"\b(?:last|past|previous)\s+(?:(?:\d+|one|two|three|four|six|twelve)\s+)?"
        r"(?:days?|weeks?|months?|years?)\b",
        question, re.I,
    ))
    if asks_recent and not _has_date_window(tree, _date_columns(schema), exp):
        raise SemanticSQLValidationError(
            "The question requires recent or rolling-window analysis, but SQL "
            "does not filter a verified date column in WHERE or conditional aggregation. "
            "Apply the requested time window to the relevant activity measure. "
            "If 'recent' is undefined, ask for the period rather than inventing one."
        )
