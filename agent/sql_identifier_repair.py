import re

from sqlglot import errors, exp, parse_one
from sqlglot.optimizer.scope import Scope, traverse_scope


DIALECT_ALIASES = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "mariadb": "mysql",
    "mysql": "mysql",
    "sqlserver": "tsql",
    "sql_server": "tsql",
    "mssql": "tsql",
    "tsql": "tsql",
    "sqlite": "sqlite",
    "duckdb": "duckdb",
    "oracle": "oracle",
    "bigquery": "bigquery",
    "snowflake": "snowflake",
    "redshift": "redshift",
    "spark": "spark",
    "trino": "trino",
    "clickhouse": "clickhouse",
}


def resolve_sql_dialect(dialect: str) -> str:
    """Convert connector dialect names to SQLGlot names."""
    if not dialect:
        raise ValueError(
            "SQL dialect must be supplied by the active connector."
        )

    key = str(dialect).strip().lower()

    resolved = DIALECT_ALIASES.get(key, key)

    # Verify that SQLGlot supports this dialect.
    from sqlglot import Dialect
    try:
        Dialect.get_or_raise(resolved)
    except Exception as exc:
        raise ValueError(
            f"Unsupported SQL dialect: {dialect}"
        ) from exc

    return resolved


def _identifier_key(value):
    """
    Normalize identifiers for matching only.

    Example:
        Sale_Amount -> saleamount
        Sale Amount -> saleamount

    Original names are always preserved in generated SQL.
    """
    return "".join(
        char
        for char in str(value).casefold()
        if char.isalnum()
    )


def _table_metadata(table, schema):
    """Resolve a physical table from the verified schema."""
    tables = schema.get("tables") or {}

    matches = [
        metadata
        for name, metadata in tables.items()
        if str(name).casefold() == (f"{table.db}.{table.name}" if table.db else table.name).casefold()
    ]

    if len(matches) != 1:
        return None

    return matches[0]


def _physical_columns(table, schema):
    metadata = _table_metadata(table, schema)

    if metadata is None:
        return None

    return list((metadata.get("columns") or {}).keys())


def _is_select_alias_reference(column, scope):
    """
    Recognize aliases used in ORDER BY, GROUP BY, HAVING.

    Do not confuse SQL output aliases with physical columns.
    """
    if column.table:
        return False

    select = scope.expression

    if not isinstance(select, exp.Select):
        return False

    aliases = {
        expression.alias.casefold()
        for expression in select.expressions
        if isinstance(expression, exp.Alias)
        and expression.alias
    }

    if column.name.casefold() not in aliases:
        return False

    for context_type in (exp.Order, exp.Group, exp.Having):
        ancestor = column.find_ancestor(context_type)

        if ancestor is not None:
            return (
                ancestor.find_ancestor(exp.Select)
                is select
            )

    return False


def _derived_output_columns(source):
    """Get visible output names from a CTE/derived SELECT, never base columns.

    Unknown/unnamed projections are intentionally ignored. SQLGlot provides
    named_selects for Select/Union nodes; aliases are preserved as authored.
    """
    if not isinstance(source, Scope):
        return []
    return [str(name) for name in getattr(source.expression, "named_selects", []) if name]


def _mask_bind_placeholders(sql, parameter_style="format"):
    """Protect existing binds across AST round-tripping without changing values.

    Only actual unquoted bind tokens are masked. The SQL validator owns the
    lexical comment/quote scanner; import it lazily to avoid an import cycle.
    """
    from security.sql_validator import _mask_quoted_and_reject_comments

    masked = _mask_quoted_and_reject_comments(sql)
    pattern = r"%s|(?<!:):p\d+\b|\$\d+\b"
    if parameter_style == "qmark":
        pattern += r"|\?"
    matches = list(re.finditer(pattern, masked))
    if not matches:
        return sql, {}

    prefix = "__ATLAS_BIND_TOKEN_"
    while prefix in sql:
        prefix += "X"
    protected, replacements = sql, {}
    for index, match in reversed(list(enumerate(matches))):
        token = f"{prefix}{index}__"
        replacements[token] = sql[match.start():match.end()]
        protected = protected[:match.start()] + token + protected[match.end():]
    return protected, replacements


def _visible_sources(scope):
    """Actual FROM/JOIN sources, not merely CTEs available in the scope."""
    return {
        str(alias).casefold(): source
        for alias, (_, source) in scope.selected_sources.items()
    }


def _candidate_columns(column, scope, schema):
    """Find visible physical/derived columns without crossing query scopes.

    Qualified columns resolve to their one explicit source. Unqualified columns
    may be repaired only if exactly one candidate exists across all sources.
    """
    visible = _visible_sources(scope)
    if column.table:
        source = visible.get(column.table.casefold())
        sources = [source] if source is not None else []
    else:
        sources = list(visible.values())

    exact, normalized = [], []
    seen = set()
    for source in sources:
        if id(source) in seen:
            continue
        seen.add(id(source))
        if isinstance(source, exp.Table):
            names = _physical_columns(source, schema) or []
        elif isinstance(source, Scope):
            names = _derived_output_columns(source)
        else:
            continue

        for real_name in names:
            item = (source, real_name)
            if real_name.casefold() == column.name.casefold():
                exact.append(item)
            elif _identifier_key(real_name) == _identifier_key(column.name):
                normalized.append(item)
    return exact, normalized


def repair_sql_identifiers(
    sql: str,
    schema: dict,
    dialect: str,
    parameter_style: str = "format",
) -> str:
    """
    Repair unambiguous physical column identifier errors.

    Supports:
    - Multiple SQL dialects
    - Column names containing spaces
    - Underscore/space formatting differences
    - Table aliases
    - CTE definitions
    - Nested subqueries
    - Physical columns inside derived queries
    - SQL output aliases

    Restrictions:
    - Does not invent columns
    - Does not guess ambiguous matches
    - Repairs unambiguous derived output names without changing their definitions
    - Preserves existing DB-API placeholders and their values
    """
    if not sql or not schema or not schema.get("tables"):
        return sql

    dialect = resolve_sql_dialect(dialect)

    protected_sql, bindings = _mask_bind_placeholders(sql, parameter_style)
    try:
        tree = parse_one(protected_sql, read=dialect)
    except errors.ParseError as exc:
        raise ValueError(f"Generated {dialect} SQL could not be parsed: {str(exc)[:300]}") from exc

    if tree is None:
        raise ValueError("Unable to parse generated SQL.")

    scopes = list(traverse_scope(tree))

    changed = False

    for scope in scopes:
        for column in scope.columns:
            if column.name in bindings:
                continue

            if _is_select_alias_reference(column, scope):
                continue

            # The candidate resolver separates physical table identifiers
            # from output columns of CTEs and derived SELECTs.
            exact, normalized = _candidate_columns(
                column,
                scope,
                schema,
            )

            # Already valid or ambiguous: never invent an owner.
            if exact:
                continue

            # Only repair a unique verified match.
            if len(normalized) != 1:
                continue

            _, real_name = normalized[0]

            column.set(
                "this",
                exp.Identifier(
                    this=real_name,
                    quoted=True,
                ),
            )

            changed = True

    if not changed:
        return sql

    rendered = tree.sql(dialect=dialect)
    for token, placeholder in bindings.items():
        if rendered.count(token) != 1:
            raise ValueError("SQL repair failed to preserve a bound parameter.")
        rendered = rendered.replace(token, placeholder, 1)
    return rendered
