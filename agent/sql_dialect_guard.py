"""Conservative dialect checks for model-generated read-only SQL.

Not a SQL parser, SQL injection defense, or substitute for database validation.
"""
from __future__ import annotations

import re

_DIALECT_ALIASES = {
    "mssql": "tsql", "sqlserver": "tsql", "sql_server": "tsql", "tsql": "tsql",
    "mysql": "mysql", "mariadb": "mysql",
    "postgres": "postgres", "postgresql": "postgres",
    "sqlite": "sqlite", "oracle": "oracle", "duckdb": "duckdb",
}

# Only strong incompatibilities. Some functions are implemented as extensions,
# compatibility aliases, or user-defined functions, so this is deliberately not exhaustive.
_UNSUPPORTED_FUNCTIONS = {
    "tsql": {"strftime", "date_format", "julianday", "unixepoch", "to_char"},
    "mysql": {"strftime", "julianday", "unixepoch", "datepart", "datefromparts", "datename", "to_char", "date_trunc"},
    "postgres": {"strftime", "date_format", "julianday", "unixepoch", "datepart", "datefromparts", "datename"},
    "sqlite": {"date_format", "datepart", "datefromparts", "datename", "to_char", "dateadd", "datediff", "date_trunc"},
    "oracle": {"strftime", "date_format", "julianday", "unixepoch", "datepart", "datefromparts", "datename", "dateadd"},
    "duckdb": {"datepart", "datefromparts", "datename", "dateadd"},
}

# Check syntactic features only when they are unambiguously invalid.
_NO_LIMIT = {"tsql", "oracle"}
_NO_TOP = {"mysql", "postgres", "sqlite", "oracle", "duckdb"}


def _mask_literals_and_comments(sql: str) -> str:
    """Mask comments and strings; retain quoted identifiers for syntax checks."""
    result = list(sql)
    i, n = 0, len(sql)
    while i < n:
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end < 0 else end
        elif sql.startswith("/*", i):
            pos = sql.find("*/", i + 2)
            end = n if pos < 0 else pos + 2
        elif sql[i] == "'":
            end = i + 1
            while end < n:
                if sql[end] == "'":
                    if end + 1 < n and sql[end + 1] == "'":
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
        elif sql[i] in ('"', '`', '['):
            # Identifiers can contain function-looking names. Mask them too.
            quote = sql[i]
            close = ']' if quote == '[' else quote
            end = i + 1
            while end < n:
                if sql[end] == close:
                    if end + 1 < n and sql[end + 1] == close:
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
        elif sql[i] == '$':
            # PostgreSQL/DuckDB dollar-quoted strings.
            match = re.match(r'\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$', sql[i:])
            if match:
                tag = match.group(0)
                pos = sql.find(tag, i + len(tag))
                end = n if pos < 0 else pos + len(tag)
            else:
                i += 1
                continue
        else:
            i += 1
            continue
        for j in range(i, end):
            if result[j] != '\n':
                result[j] = ' '
        i = end
    return ''.join(result)


def validate_generated_sql_dialect(sql: str, dialect: str) -> None:
    """Reject selected cross-dialect constructs with actionable feedback."""
    key = (dialect or '').strip().lower()
    engine = _DIALECT_ALIASES.get(key)
    if engine is None:
        raise ValueError(f"Unknown SQL dialect {dialect!r}; cannot verify compatibility.")
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Generated SQL is empty.")
    source = _mask_literals_and_comments(sql)
    for name in sorted(_UNSUPPORTED_FUNCTIONS[engine]):
        # Avoid matching a method/function qualified by a dot.
        if re.search(r'(?<![\w.])' + re.escape(name) + r'\s*\(', source, re.I):
            raise ValueError(
                f"SQL function {name}() is not supported by the selected {engine} "
                "dialect. Rewrite the query using native functions for this database."
            )
    if engine in _NO_LIMIT and re.search(r'\bLIMIT\s+(?:\d+\b|\?|:[A-Za-z_]\w*\b|%s)', source, re.I):
        raise ValueError(f"LIMIT pagination is not valid for {engine}; use native row limiting.")
    if engine in _NO_TOP and re.search(r'\bSELECT\s+(?:ALL\s+|DISTINCT\s+)?TOP\s*(?:\(|\d)', source, re.I):
        raise ValueError(f"SELECT TOP is not valid for {engine}; use native row limiting.")
