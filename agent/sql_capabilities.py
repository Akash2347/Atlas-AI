"""Engine/version feature checks, independent of dataset identifiers.

This registry is intentionally conservative: it rejects *known* unsupported
built-ins and leaves unfamiliar functions to the database. It cannot prove
arbitrary function availability (server extensions and UDFs may differ).
"""
from __future__ import annotations

import re

from sqlglot import errors, exp, parse_one

from agent.sql_identifier_repair import resolve_sql_dialect


# SQL dialect support does NOT imply database runtime function support.
# These are standard builtin defaults, not claims about installed extensions.
_KNOWN_UNAVAILABLE = {
    "mysql": frozenset({"PERCENTILE_CONT", "PERCENTILE_DISC", "MEDIAN"}),
    "sqlite": frozenset({"PERCENTILE_CONT", "PERCENTILE_DISC", "MEDIAN"}),
    "postgres": frozenset({"MEDIAN"}),
    "tsql": frozenset({"MEDIAN"}),
}

# Features that are only available starting from these engine versions.
# These are SQL engine version rules, never table/column/business rules.
_MIN_WINDOW_VERSION = {
    "mysql": (8, 0), "mariadb": (10, 2), "sqlite": (3, 25),
}
_MIN_CTE_VERSION = {
    "mysql": (8, 0), "mariadb": (10, 2), "sqlite": (3, 8, 3),
}


def _version_tuple(version):
    if not version:
        return None
    match = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(version))
    if not match:
        return None
    return tuple(int(value) if value is not None else 0 for value in match.groups())


def _supports_feature(engine, version, minimums):
    current = _version_tuple(version)
    required = minimums.get(str(engine).strip().casefold())
    return current is None or required is None or current >= required


_PERCENTILE_GUIDANCE = (
    "Use exact continuous percentile interpolation: sort non-NULL values, "
    "compute position = 1 + (COUNT(*) - 1) * percentile, select the "
    "FLOOR and CEIL ranked observations using ROW_NUMBER(), then "
    "interpolate between those values. Calculate thresholds at the "
    "correct partition/grain, then classify and aggregate. Do not replace "
    "exact percentiles with NTILE(), APPROX_PERCENTILE, or arbitrary cutoffs."
)


def unavailable_functions(dialect: str) -> frozenset[str]:
    if str(dialect).strip().casefold() == "mariadb":
        # MariaDB provides ordered percentile window functions.
        return frozenset()
    return _KNOWN_UNAVAILABLE.get(resolve_sql_dialect(dialect), frozenset())


def capability_prompt(dialect: str, server_version: str | None = None) -> str:
    """Short, engine-level constraints added only to the active SQL prompt."""
    normalized = resolve_sql_dialect(dialect)
    blocked = sorted(unavailable_functions(dialect))
    lines = [f"SQL ENGINE: {str(dialect).strip().lower()} (parser dialect: {normalized})"]
    if server_version:
        lines.append(f"SERVER VERSION (reported): {server_version}")
    if not _supports_feature(dialect, server_version, _MIN_WINDOW_VERSION):
        lines.append("This server version does not support window functions; do not generate LAG, LEAD, ROW_NUMBER or OVER.")
    if not _supports_feature(dialect, server_version, _MIN_CTE_VERSION):
        lines.append("This server version does not support WITH / common table expressions.")
    if blocked:
        lines.append("Do not call these unavailable built-in functions: " + ", ".join(blocked) + ".")
        if "PERCENTILE_CONT" in blocked:
            lines.append(_PERCENTILE_GUIDANCE)
    lines.append("For all other functions, do not assume availability without engine support.")
    return "\n".join(lines)


def validate_sql_capabilities(
    sql: str,
    dialect: str,
    parameter_style: str = "format",
    server_version: str | None = None,
) -> None:
    """Fail before execution on known incompatible built-in function calls.

    Parses the parameter-masked SQL, so quoted strings and bound values are
    not mistaken for function calls. Unknown UDFs are left to DB validation.
    """
    blocked = unavailable_functions(dialect)
    old_window = not _supports_feature(dialect, server_version, _MIN_WINDOW_VERSION)
    old_cte = not _supports_feature(dialect, server_version, _MIN_CTE_VERSION)
    if not blocked and not old_window and not old_cte:
        return
    # Import lazily: sql_validator already imports sql_identifier_repair.
    from security.sql_validator import parse_one_cached, sql_for_parsing

    try:
        tree = parse_one_cached(sql_for_parsing(sql, parameter_style), resolve_sql_dialect(dialect))
    except errors.ParseError as exc:
        raise ValueError(f"Unable to parse {dialect} SQL for capability checks: {str(exc)[:300]}") from exc
    if tree is None:
        raise ValueError("Unable to parse SQL while validating function capabilities.")

    if old_window and any(isinstance(node, exp.Window) for node in tree.walk()):
        raise ValueError(f"The connected {dialect} {server_version} does not support window functions.")
    if old_cte and any(isinstance(node, exp.With) for node in tree.walk()):
        raise ValueError(f"The connected {dialect} {server_version} does not support WITH / CTE queries.")

    found = set()
    for node in tree.walk():
        if isinstance(node, exp.Anonymous):
            name = node.name
        elif isinstance(node, exp.Func):
            name = node.sql_name()
        else:
            continue
        if str(name).upper() in blocked:
            found.add(str(name).upper())

    if found:
        bad = ", ".join(sorted(found))
        guidance = _PERCENTILE_GUIDANCE if found & {"PERCENTILE_CONT", "PERCENTILE_DISC", "MEDIAN"} else "Choose a supported equivalent."
        raise ValueError(
            f"The connected {resolve_sql_dialect(dialect)} database does not provide "
            f"the following built-in function(s): {bad}. {guidance}"
        )
