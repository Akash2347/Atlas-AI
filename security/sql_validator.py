"""Validate model SQL using the connected database dialect and a read-only AST.

Requires sqlglot (installed with requirements.txt). Treat LLM output as untrusted.
The database account should additionally have SELECT-only permissions.
"""
from __future__ import annotations

from functools import lru_cache
import re
from typing import Any, Iterable

from security.sql_reference_errors import SQLReferenceError
from sqlglot import errors, exp, parse
import sqlglot

from agent.sql_identifier_repair import resolve_sql_dialect


UNSAFE_FUNCTIONS = {
    "LOAD_FILE", "LOAD_XML", "SLEEP", "BENCHMARK", "GET_LOCK", "RELEASE_LOCK",
    "IS_FREE_LOCK", "IS_USED_LOCK", "MASTER_POS_WAIT", "SYS_EVAL", "SYS_EXEC",
    "PG_READ_FILE", "PG_READ_BINARY_FILE", "PG_LS_DIR", "PG_STAT_FILE",
    "PG_SLEEP", "PG_TERMINATE_BACKEND", "PG_CANCEL_BACKEND", "PG_RELOAD_CONF",
    "PG_ROTATE_LOGFILE", "LO_IMPORT", "LO_EXPORT",
    "DBLINK", "DBLINK_EXEC", "DBLINK_CONNECT", "DBLINK_SEND_QUERY",
    "XP_CMDSHELL", "SP_EXECUTESQL", "OPENROWSET", "OPENQUERY", "OPENDATASOURCE",
    "DBMS_SCHEDULER",
}
UNSAFE_AST_NODES = {
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "TruncateTable",
    "Command", "Set", "SetItem", "Use", "Grant", "Revoke", "Transaction", "Commit",
    "Rollback", "Execute", "Copy", "LoadData", "Into", "Lock", "Kill", "Call",
    "Pragma", "Attach", "Detach", "Prepare", "Declare", "WaitFor",
}


def _mask_quoted_and_reject_comments(sql: str) -> str:
    """Mask quoted literals; reject SQL comments, statement chaining safely."""
    result = []
    i = 0
    state = None
    while i < len(sql):
        char = sql[i]
        if state:
            if char == "\\" and i + 1 < len(sql) and state in ("'", '"'):
                result.extend("  ")
                i += 2
                continue
            closing = "]" if state == "[" else state
            if char == closing:
                if i + 1 < len(sql) and sql[i + 1] == char:
                    result.extend("  ")
                    i += 2
                    continue
                state = None
            result.append(" ")
        elif char in ("'", '"', "`", "["):
            state = char
            result.append(" ")
        elif sql.startswith("--", i) or sql.startswith("/*", i) or char == "#":
            raise ValueError("SQL comments are not permitted in generated queries.")
        else:
            result.append(char)
        i += 1
    if state is not None:
        raise ValueError("Unterminated SQL string or identifier.")
    return "".join(result)


def sql_for_parsing(sql: str, parameter_style: str = "format") -> str:
    """Replace only genuine bind placeholders, never quoted text."""
    masked = _mask_quoted_and_reject_comments(sql)
    pattern = r"(?<!:):p\d+\b" if parameter_style == "named" else r"%s"
    result = sql
    for match in reversed(list(re.finditer(pattern, masked))):
        result = result[:match.start()] + "NULL" + result[match.end():]
    return result


@lru_cache(maxsize=256)
def _parse_statements_cached(parse_sql: str, read_dialect: str) -> tuple[exp.Expression, ...]:
    return tuple(stmt for stmt in parse(parse_sql, read=read_dialect) if stmt is not None)


def parse_one_cached(parse_sql: str, read_dialect: str) -> exp.Expression:
    """Return a defensive copy of a cached sqlglot AST to eliminate redundant parsing across stages."""
    stmts = _parse_statements_cached(parse_sql, read_dialect)
    if len(stmts) != 1:
        return sqlglot.parse_one(parse_sql, read=read_dialect)
    return stmts[0].copy()


def validate_select(
    sql: str,
    allowed_tables: Iterable[str] | None = None,
    parameters: Iterable[Any] | None = None,
    schema: dict | None = None,
    dialect: str = "mysql",
    parameter_style: str = "format",
) -> str:
    """Allow one SELECT/CTE; verify live-schema table and qualified column names."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("The generated SQL query is empty.")
    sql = sql.strip()
    if sql.startswith("```"):
        sql = "\n".join(line for line in sql.splitlines()
                        if not line.strip().startswith("```")).strip()
    masked = _mask_quoted_and_reject_comments(sql)
    semicolons = [m.start() for m in re.finditer(";", masked)]
    if semicolons:
        if len(semicolons) != 1 or masked[semicolons[0] + 1:].strip():
            raise ValueError("Multiple SQL statements are not allowed.")
        sql = sql[:semicolons[0]].rstrip()
        masked = masked[:semicolons[0]]

    if not re.match(r"^\s*(?:SELECT|WITH)\b", masked, re.IGNORECASE):
        raise ValueError("Only SELECT and WITH ... SELECT are permitted.")
    # Parameters are bound by the connector. Replace only unquoted placeholders
    # with NULL for parser inspection, preserving the actual executed SQL.
    if parameter_style == "named":
        occurrences = list(re.finditer(r"(?<!:):p(\d+)\b", masked))
        expected = list(range(len(occurrences)))
        if [int(m.group(1)) for m in occurrences] != expected:
            raise ValueError("SQL named parameters must be :p0, :p1, ... in occurrence order.")
    else:
        occurrences = list(re.finditer(r"%s", masked))
    if parameters is not None and len(occurrences) != len(list(parameters)):
        raise ValueError("SQL placeholder count does not match parameter count.")
    parse_sql = sql
    for match in reversed(occurrences):
        parse_sql = parse_sql[:match.start()] + "NULL" + parse_sql[match.end():]
    try:
        statements = [stmt.copy() for stmt in _parse_statements_cached(parse_sql, resolve_sql_dialect(dialect))]
    except Exception as exc:
        raise ValueError(f"Invalid {dialect} syntax: {str(exc)[:180]}") from exc
    if len(statements) != 1:
        raise ValueError("Expected exactly one SELECT statement.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise ValueError("Only read-only SELECT query trees are permitted.")

    if any(node.__class__.__name__ == "Lock" for node in tree.walk()) or any(
        getattr(select, "args", {}).get("into") is not None
        for select in tree.find_all(exp.Select)
    ):
        raise ValueError("SELECT locking or INTO operations are not allowed.")
    declared_tables = (schema or {}).get("tables", {})
    allowed = {str(table).lower() for table in (
        declared_tables if schema is not None else (allowed_tables or [])
    )}
    check_tables = schema is not None or allowed_tables is not None
    cte_names = {str(node.alias).lower() for node in tree.find_all(exp.CTE) if node.alias}
    table_aliases = {}
    def physical_table_key(node):
        if node.catalog:
            raise ValueError("Cross-database/catalog SQL references are not allowed.")
        return f"{node.db}.{node.name}" if node.db else node.name

    for node in tree.walk():
        if type(node).__name__ in UNSAFE_AST_NODES:
            raise ValueError(f"Forbidden SQL operation: {type(node).__name__}.")
        if isinstance(node, exp.Anonymous):
            func_name = node.name
        elif isinstance(node, exp.Func):
            func_name = node.sql_name()
        else:
            func_name = ""
        if str(func_name).upper() in UNSAFE_FUNCTIONS:
            raise ValueError("Unsafe SQL function blocked.")
        if isinstance(node, exp.Table):
            table_name = physical_table_key(node)
            if not node.db and node.name.lower() in cte_names:
                continue
            if check_tables and table_name.lower() not in allowed:
                # In MySQL/MariaDB the qualifier is a *database*, unlike
                # SQL Server/PostgreSQL where it normally identifies a schema.
                # Preserve the explicit cross-database diagnostic while still
                # allowing only verified schema-qualified objects elsewhere.
                if node.db and dialect.lower() in {"mysql", "mariadb"}:
                    raise ValueError(
                        f"Cross-database SQL reference is not allowed: {table_name}"
                    )
                raise SQLReferenceError(
                    f"SQL references a table outside the live schema: {table_name}",
                    kind="unknown_table", identifier=table_name,
                )
            table_aliases[node.alias_or_name.lower()] = table_name

    # Validate columns against the actual source visible within each scope.
    # A CTE's projected aliases are *not* columns of its physical base table.
    if schema is not None:
        from sqlglot.optimizer.scope import traverse_scope, Scope
        actual = {str(t).casefold(): {str(c).casefold() for c in d.get("columns", {})}
                  for t, d in declared_tables.items()}

        def source_columns(source):
            if isinstance(source, exp.Table):
                return actual.get(physical_table_key(source).casefold())
            if isinstance(source, Scope):
                output_names = [str(name).casefold() for name in
                                getattr(source.expression, "named_selects", [])]
                # SELECT * means the complete output schema is unknown from
                # projection metadata alone; let the database decide.
                if not output_names or "*" in output_names:
                    return None
                return set(output_names)
            return None

        def valid_outer_reference(scope, column):
            """Allow correlated columns only when an outer source verifies them."""
            parent = getattr(scope, "parent", None)
            while parent is not None:
                visible = {str(alias).casefold(): source
                           for alias, (_, source) in parent.selected_sources.items()}
                if column.table:
                    source = visible.get(column.table.casefold())
                    if source is not None:
                        columns = source_columns(source)
                        return columns is None or column.name.casefold() in columns
                else:
                    possible = [cols for source in visible.values()
                                if (cols := source_columns(source)) is not None
                                and column.name.casefold() in cols]
                    if len(possible) == 1:
                        return True
                parent = getattr(parent, "parent", None)
            return False

        for scope in traverse_scope(tree):
            sources = {str(alias).casefold(): source
                       for alias, (_, source) in scope.selected_sources.items()}
            select = scope.expression
            aliases = {expr.alias.casefold() for expr in getattr(select, "expressions", [])
                       if isinstance(expr, exp.Alias) and expr.alias}

            for col in scope.columns:
                if col.is_star:
                    continue
                name = col.name.casefold()
                if not col.table and name in aliases and any(
                    col.find_ancestor(kind) is not None
                    for kind in (exp.Order, exp.Group, exp.Having)
                ):
                    continue

                if col.table:
                    owner = sources.get(col.table.casefold())
                    if owner is None:
                        # Valid correlated references may belong to a parent
                        # SELECT scope rather than a locally visible source.
                        if valid_outer_reference(scope, col):
                            continue
                        raise SQLReferenceError(
                            f"Unknown table alias or source {col.table} in query scope.",
                            kind="unknown_source_alias", identifier=col.table,
                            qualifier=col.table,
                        )
                    available = source_columns(owner)
                    if available is not None and name not in available:
                        raise SQLReferenceError(
                            f"Unknown column {col.table}.{col.name} in live schema or derived output.",
                            kind="unknown_column", identifier=col.name,
                            qualifier=col.table,
                        )
                else:
                    available_sets = [source_columns(source) for source in sources.values()]
                    # If any derived source uses SELECT *, ownership cannot
                    # be safely proved statically, so defer to the DB engine.
                    if available_sets and all(cols is not None for cols in available_sets):
                        owners = sum(name in cols for cols in available_sets)
                        if not owners:
                            if valid_outer_reference(scope, col):
                                continue
                            raise SQLReferenceError(
                                f"Unknown column {col.name} in query scope.",
                                kind="unknown_column", identifier=col.name,
                            )
                        if owners > 1:
                            raise SQLReferenceError(
                                f"Ambiguous column {col.name}; qualify its source.",
                                kind="ambiguous_column", identifier=col.name,
                            )
    return sql

def validate_sql_dialect(sql: str, dialect: str) -> None:
    try:
        statements = sqlglot.parse(
            sql,
            read=resolve_sql_dialect(dialect),
            error_level=errors.ErrorLevel.RAISE,
        )
        if len(statements) != 1 or statements[0] is None:
            raise ValueError("Expected one SQL statement.")
    except errors.ParseError as exc:
        raise ValueError(
            f"Invalid {dialect} SQL syntax: {exc}"
        ) from exc
