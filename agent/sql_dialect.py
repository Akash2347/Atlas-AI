"""Conservative, dialect-aware normalization of model-generated SQL.

Only translate queries with a recognizable foreign-dialect signature. Never
invent source schema identifiers, substitute user values, or suppress SQL
validation. Translating SQL does NOT establish semantic correctness.
"""
from __future__ import annotations

import re

from agent.sql_alias_repair import repair_group_by_aliases
from agent.sql_comment_normalizer import strip_sql_comments
from agent.sql_dialect_guard import (
    _DIALECT_ALIASES,
    _mask_literals_and_comments,
    validate_generated_sql_dialect,
)


def normalize_dialect(value: str) -> str:
    key = str(value or "").strip().casefold()
    if key not in _DIALECT_ALIASES:
        raise ValueError(f"Unsupported SQL dialect: {value!r}")
    return _DIALECT_ALIASES[key]


def detect_generated_dialect(sql: str, target_dialect: str) -> str | None:
    """Infer a source dialect only for distinctive, nonliteral syntax."""
    target = normalize_dialect(target_dialect)
    code = _mask_literals_and_comments(sql)
    signals: set[str] = set()

    functions = (
        ("strftime", "sqlite"), ("julianday", "sqlite"),
        ("unixepoch", "sqlite"), ("date_format", "mysql"),
        ("datefromparts", "tsql"), ("datename", "tsql"),
        ("datepart", "tsql"), ("to_char", "postgres"),
        ("date_trunc", "postgres"), ("dateadd", "tsql"),
    )
    for function, dialect in functions:
        # Some engines implement compatibility aliases (e.g. DuckDB STRFTIME).
        if function == "strftime" and target in {"sqlite", "duckdb"}:
            continue
        if function == "to_char" and target in {"postgres", "oracle", "duckdb"}:
            continue
        if function == "date_trunc" and target in {"postgres", "duckdb", "tsql"}:
            continue
        if function == "dateadd" and target in {"tsql", "duckdb"}:
            continue
        if re.search(r"(?<![\w.])" + function + r"\s*\(", code, re.I):
            if dialect != target:
                signals.add(dialect)

    if target in {"tsql", "oracle"} and re.search(
        r"\bLIMIT\s+(?:\d+\b|\?|:p\d+\b|%s)(?=\s|$|;)", code, re.I
    ):
        signals.add("sqlite")
    if target != "tsql" and re.search(
        r"\bSELECT\s+(?:ALL\s+|DISTINCT\s+)?TOP\s*(?:\(|\d)", code, re.I
    ):
        signals.add("tsql")

    if len(signals) > 1:
        # Mixed-dialect output cannot safely be assigned one source grammar.
        raise ValueError("Generated SQL mixes incompatible dialect syntaxes")
    return next(iter(signals), None)


def _protect_parameters(sql: str) -> tuple[str, dict[str, str]]:
    """Protect :pN / %s outside literals and comments while transpiling."""
    code = _mask_literals_and_comments(sql)
    matches = list(re.finditer(r"(?<!:)\:p\d+\b|%s", code, flags=re.I))
    protected = sql
    markers: dict[str, str] = {}
    for n, match in reversed(list(enumerate(matches))):
        marker = f"ATLASBINDMARKER{n}XYZ"
        if marker in sql:
            raise ValueError("Reserved SQL bind marker collision")
        original = sql[match.start():match.end()]
        markers[marker] = original
        protected = protected[:match.start()] + "'" + marker + "'" + protected[match.end():]
    return protected, markers


class SQLSyntaxVerificationError(ValueError):
    """Structured SQL parse/truncation/CTE syntax failure."""

    def __init__(self, message: str, *, category: str = "sql_parse_error", line: int | None = None,
                 column: int | None = None, excerpt: str | None = None):
        super().__init__(message)
        self.category = category
        self.line = line
        self.column = column
        self.col = column
        self.excerpt = excerpt


def _line_col_at(text: str, pos: int) -> tuple[int, int]:
    pos = max(0, min(pos, len(text)))
    line = text.count("\n", 0, pos) + 1
    last_nl = text.rfind("\n", 0, pos)
    col = pos + 1 if last_nl < 0 else pos - last_nl
    return line, col


def validate_sql_structure(sql: str) -> str:
    """Validate complete SQL envelope, balanced parentheses, and well-formed CTE boundaries before AST transforms."""
    if not isinstance(sql, str) or not sql.strip():
        raise SQLSyntaxVerificationError("Generated SQL is empty", category="sql_truncated")
    stripped = sql.strip()
    uncommented = strip_sql_comments(stripped).strip()
    masked = _mask_literals_and_comments(stripped)

    # 1. Detect obvious truncated SQL endings (check uncommented SQL so quoted identifiers/literals at end of query are not stripped as spaces)
    if re.search(r"(?:,\s*|\b(?:SELECT|FROM|JOIN|ON|WHERE|AND|OR|GROUP\s+BY|ORDER\s+BY|HAVING|AS|IN|BETWEEN)\s*)$", uncommented, re.I):
        line, col = _line_col_at(stripped, len(stripped))
        raise SQLSyntaxVerificationError(
            f"Generated SQL appears truncated at end of statement (Line {line}, Col {col}).",
            category="sql_truncated",
            line=line,
            column=col,
            excerpt=stripped[-120:],
        )

    # 2. Validate balanced parentheses with exact location
    stack: list[int] = []
    for idx, ch in enumerate(masked):
        if ch == "(":
            stack.append(idx)
        elif ch == ")":
            if not stack:
                line, col = _line_col_at(stripped, idx)
                excerpt = stripped[max(0, idx - 50):min(len(stripped), idx + 50)]
                raise SQLSyntaxVerificationError(
                    f"Unmatched closing parenthesis ')' at Line {line}, Col {col}: {excerpt!r}",
                    category="malformed_cte_or_parenthesis",
                    line=line,
                    column=col,
                    excerpt=excerpt,
                )
            stack.pop()
    if stack:
        open_idx = stack[-1]
        line, col = _line_col_at(stripped, len(stripped))
        open_line, open_col = _line_col_at(stripped, open_idx)
        excerpt = stripped[max(0, open_idx - 30):min(len(stripped), open_idx + 90)]
        raise SQLSyntaxVerificationError(
            f"Unclosed parenthesis '(' opened at Line {open_line}, Col {open_col} (incomplete query at Line {line}, Col {col}): {excerpt!r}",
            category="sql_truncated",
            line=line,
            column=col,
            excerpt=excerpt,
        )

    # 3. Validate top-level CTE boundaries: inside WITH ..., each CTE body `name AS (...)` must be followed by `, next_cte AS (` or `SELECT`
    with_match = re.match(r"^\s*WITH\s+(?:RECURSIVE\s+)?", masked, re.I)
    if with_match:
        pos = with_match.end()
        n = len(masked)
        cte_count = 0
        while pos < n:
            while pos < n and masked[pos].isspace():
                pos += 1
            id_match = re.match(r"(?:[A-Za-z_][A-Za-z0-9_]*|\s+)\s*", masked[pos:])
            if not id_match:
                line, col = _line_col_at(stripped, pos)
                excerpt = stripped[max(0, pos - 40):min(len(stripped), pos + 60)]
                raise SQLSyntaxVerificationError(
                    f"Malformed CTE header at Line {line}, Col {col}: {excerpt!r}",
                    category="malformed_cte_boundary",
                    line=line,
                    column=col,
                    excerpt=excerpt,
                )
            pos += id_match.end()
            # Optional column list: cte_name (col1, col2) AS (...)
            if pos < n and masked[pos] == "(":
                depth = 1
                pos += 1
                while pos < n and depth > 0:
                    if masked[pos] == "(":
                        depth += 1
                    elif masked[pos] == ")":
                        depth -= 1
                    pos += 1
                while pos < n and masked[pos].isspace():
                    pos += 1
            as_match = re.match(r"AS\s*\(", masked[pos:], re.I)
            if not as_match:
                line, col = _line_col_at(stripped, pos)
                excerpt = stripped[max(0, pos - 40):min(len(stripped), pos + 60)]
                raise SQLSyntaxVerificationError(
                    f"Expected 'AS (' for CTE definition at Line {line}, Col {col}: {excerpt!r}",
                    category="malformed_cte_boundary",
                    line=line,
                    column=col,
                    excerpt=excerpt,
                )
            # Scan inside CTE body parentheses
            open_paren_pos = pos + as_match.end() - 1
            pos = open_paren_pos + 1
            depth = 1
            while pos < n and depth > 0:
                if masked[pos] == "(":
                    depth += 1
                elif masked[pos] == ")":
                    depth -= 1
                pos += 1
            cte_body_masked = masked[open_paren_pos + 1:pos - 1]
            # Detect malformed trailing alias or stray identifier after GROUP BY / ORDER BY / WHERE inside CTE before ')'
            bad_group_alias = re.search(
                r"\bGROUP\s+BY\s+[A-Za-z0-9_.\s,]+\b([A-Za-z_][A-Za-z0-9_]*)\s+([A-Za-z_][A-Za-z0-9_]*)\s*$",
                cte_body_masked.strip(),
                re.I,
            )
            if bad_group_alias and bad_group_alias.group(2).upper() not in {
                "HAVING", "ORDER", "LIMIT", "OFFSET", "ASC", "DESC", "WITH", "ROLLUP", "CUBE",
            } and bad_group_alias.group(1).upper() not in {
                "BY", "AND", "OR", "AS", "END", "ELSE", "THEN", "WHEN",
            }:
                err_pos = open_paren_pos + 1 + bad_group_alias.start(2)
                line, col = _line_col_at(stripped, err_pos)
                excerpt = stripped[max(0, err_pos - 45):min(len(stripped), err_pos + 45)]
                raise SQLSyntaxVerificationError(
                    f"Malformed CTE body or stray alias {bad_group_alias.group(2)!r} after GROUP BY at Line {line}, Col {col}: {excerpt!r}",
                    category="malformed_cte_boundary",
                    line=line,
                    column=col,
                    excerpt=excerpt,
                )
            cte_count += 1
            while pos < n and masked[pos].isspace():
                pos += 1
            if pos >= n:
                line, col = _line_col_at(stripped, len(stripped))
                raise SQLSyntaxVerificationError(
                    f"Truncated CTE query at Line {line}, Col {col} (missing final SELECT after WITH clause).",
                    category="sql_truncated",
                    line=line,
                    column=col,
                    excerpt=stripped[-120:],
                )
            if pos < n and masked[pos] == ",":
                pos += 1
                continue
            if re.match(r"SELECT\b", masked[pos:], re.I):
                break
            line, col = _line_col_at(stripped, pos)
            excerpt = stripped[max(0, pos - 45):min(len(stripped), pos + 45)]
            raise SQLSyntaxVerificationError(
                f"Malformed CTE boundary at Line {line}, Col {col} (expected ',' or 'SELECT' after CTE closing parenthesis): {excerpt!r}",
                category="malformed_cte_boundary",
                line=line,
                column=col,
                excerpt=excerpt,
            )
    return sql


def convert_sql_dialect(sql: str, target_dialect: str) -> str:
    """Return target dialect SQL or fail closed with an actionable error.

    Native SQL is unchanged. Known foreign expressions are AST-transpiled
    with SQLGlot, retaining bound parameters; unsupported translations trigger
    the normal bounded model repair loop, never silent substitution.
    """
    target = normalize_dialect(target_dialect)
    if not isinstance(sql, str) or not sql.strip():
        raise SQLSyntaxVerificationError("Generated SQL is empty", category="sql_truncated")

    # LLMs sometimes add ordinary comments. Remove them before identifier
    # repair; the strict read-only and schema validators still run later.
    sql = strip_sql_comments(sql)
    validate_sql_structure(sql)

    try:
        validate_generated_sql_dialect(sql, target)
        return repair_group_by_aliases(sql, target)
    except ValueError as incompatibility:
        if isinstance(incompatibility, SQLSyntaxVerificationError):
            raise
        # Only recover recognizable cross-dialect mismatches; don't bypass
        # unknown dialect or unrelated safety failures.
        source = detect_generated_dialect(sql, target)
        if not source:
            raise incompatibility

    try:
        from sqlglot import exp, parse
        from sqlglot.errors import ErrorLevel, ParseError, UnsupportedError
    except ImportError as exc:
        raise RuntimeError("SQLGlot is required by Atlas: pip install -r requirements.txt") from exc

    protected, markers = _protect_parameters(sql)
    try:
        statements = parse(protected, read=source, error_level=ErrorLevel.RAISE)
        if len(statements) != 1 or statements[0] is None:
            raise ValueError("Expected exactly one SQL statement")
        tree = statements[0]
        if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            raise ValueError("Only read-only SELECT statements may be translated")
        prohibited = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop,
                      exp.Alter, exp.Merge, exp.Command)
        if any(tree.find(node) is not None for node in prohibited):
            raise ValueError("SQL translation refused a non-read-only statement")
        generated = tree.sql(dialect=target, unsupported_level=ErrorLevel.RAISE)
    except (ParseError, UnsupportedError) as exc:
        raise ValueError(
            f"Cannot safely translate {source} query into {target}: {str(exc)[:400]}"
        ) from exc

    for marker, original in markers.items():
        pattern = re.compile(r"(?:N)?'" + re.escape(marker) + r"'", re.I)
        generated, count = pattern.subn(lambda _match: original, generated)
        if count != 1:
            raise ValueError("SQL translation could not preserve bound parameters")

    validate_generated_sql_dialect(generated, target)
    return repair_group_by_aliases(generated, target)


def _format_sql_literal(value: object, dialect: str) -> str:
    """Type-aware, dialect-aware SQL literal formatting for standalone query execution."""
    from datetime import date, datetime, time as dt_time
    from decimal import Decimal
    import math

    target = normalize_dialect(dialect)
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        if target == "tsql":
            return "1" if value else "0"
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("Non-finite numeric parameter cannot be converted to a SQL literal")
        return str(value)
    if isinstance(value, datetime):
        iso = value.strftime("%Y-%m-%d %H:%M:%S") + (f".{value.microsecond:06d}".rstrip("0") if value.microsecond else "")
        escaped = iso.replace("'", "''")
        return f"'{escaped}'"
    if isinstance(value, date):
        escaped = value.isoformat().replace("'", "''")
        return f"'{escaped}'"
    if isinstance(value, dt_time):
        escaped = value.isoformat().replace("'", "''")
        return f"'{escaped}'"
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL byte in string parameter cannot be safely inlined")
        if target in {"mysql", "mariadb"}:
            escaped = (
                value.replace("\\", "\\\\")
                .replace("'", "''")
                .replace("\r", "\\r")
                .replace("\n", "\\n")
            )
            return f"'{escaped}'"
        escaped = value.replace("'", "''")
        if target == "tsql" and any(ord(ch) > 127 for ch in value):
            return f"N'{escaped}'"
        return f"'{escaped}'"
    raise ValueError(f"Unsupported parameter type for standalone SQL literal: {type(value).__name__}")


def render_executable_sql(
    sql: str,
    parameters: list | tuple | None = None,
    dialect: str = "mysql",
    parameter_style: str = "named",
) -> dict:
    """Produce a standalone runnable SQL query with dialect-aware bound literal escaping.

    Never performs naive string replacement. Mask quoted literals first so only genuine
    bind tokens outside string literals and identifiers are substituted.
    """
    from security.sql_validator import _mask_quoted_and_reject_comments

    params = list(parameters or [])
    if not isinstance(sql, str) or not sql.strip():
        return {
            "executable_sql": None,
            "is_parameterized": False,
            "standalone_executable": False,
            "conversion_note": None,
        }
    try:
        target = normalize_dialect(dialect)
    except ValueError:
        target = str(dialect or "sql").strip().casefold()

    try:
        masked = _mask_quoted_and_reject_comments(sql)
    except ValueError as exc:
        return {
            "executable_sql": None,
            "is_parameterized": bool(params),
            "standalone_executable": False,
            "conversion_note": f"Query could not be converted into standalone SQL ({exc}). Bind the displayed parameters before executing.",
        }

    named_matches = list(re.finditer(r"(?<!:):p(\d+)\b", masked, flags=re.I))
    format_matches = list(re.finditer(r"%s", masked))
    qmark_matches = list(re.finditer(r"\?", masked))

    if named_matches and not format_matches:
        matches = named_matches
        mode = "named"
    elif format_matches and not named_matches:
        matches = format_matches
        mode = "format"
    elif qmark_matches and not named_matches and not format_matches:
        matches = qmark_matches
        mode = "qmark"
    elif not named_matches and not format_matches and not qmark_matches:
        if params:
            return {
                "executable_sql": None,
                "is_parameterized": True,
                "standalone_executable": False,
                "conversion_note": "Parameters were supplied without matching placeholders in the SQL statement.",
            }
        return {
            "executable_sql": sql,
            "is_parameterized": False,
            "standalone_executable": True,
            "conversion_note": None,
        }
    else:
        return {
            "executable_sql": None,
            "is_parameterized": True,
            "standalone_executable": False,
            "conversion_note": "Query mixes incompatible parameter placeholder styles; bind parameters manually in your SQL client.",
        }

    try:
        rewritten = sql
        for ordinal, match in reversed(list(enumerate(matches))):
            idx = int(match.group(1)) if mode == "named" else ordinal
            if idx < 0 or idx >= len(params):
                raise ValueError(f"Missing parameter value for placeholder at position {ordinal}")
            literal_sql = _format_sql_literal(params[idx], target)
            rewritten = rewritten[:match.start()] + literal_sql + rewritten[match.end():]
        # Verify the resulting standalone query still parses cleanly as a single statement in target dialect
        from security.sql_validator import validate_sql_dialect
        if target in _DIALECT_ALIASES.values():
            validate_sql_dialect(rewritten, target)
        return {
            "executable_sql": rewritten,
            "is_parameterized": True,
            "standalone_executable": True,
            "conversion_note": None,
        }
    except Exception as exc:
        return {
            "executable_sql": None,
            "is_parameterized": True,
            "standalone_executable": False,
            "conversion_note": f"Standalone literal conversion unavailable ({exc}). Supply the parameter values shown below when running in your SQL client.",
        }
