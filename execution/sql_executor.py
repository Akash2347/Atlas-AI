from security.sql_validator import validate_select

from agent.schemas import SQLQuery
from agent.sql_capabilities import validate_sql_capabilities


class SchemaChangedError(ValueError):
    """Physical schema changed since analytical verification; execution is refused."""

    def __init__(self, message: str, *, drift_details: dict | None = None):
        super().__init__(message)
        self.drift_details = drift_details or {}


def _normalize_unique_constraints(constraints):
    if constraints is None:
        return None
    normalized = []
    for c in constraints:
        if isinstance(c, dict):
            cols = tuple(str(col) for col in (c.get("column_names") or c.get("columns") or []) if col)
            if cols:
                normalized.append((cols, bool(c.get("is_filtered", False))))
        elif isinstance(c, (list, tuple)):
            cols = tuple(str(col) for col in c if col)
            if cols:
                normalized.append((cols, False))
    return sorted(normalized)


def _signature(schema):
    result = {}
    for name, table in (schema.get("tables") or {}).items():
        if not isinstance(table, dict):
            continue
        table_pks = {str(col).casefold() for col in (table.get("primary_key") or []) if col}
        columns = {}
        for column, value in (table.get("columns") or {}).items():
            info = value if isinstance(value, dict) else {"type": value}
            pk = bool(info.get("pk", info.get("primary_key", False))) or (str(column).casefold() in table_pks)
            columns[column] = (
                str(info.get("type", "")).casefold().replace(" ", ""),
                pk,
                False if pk else info.get("nullable", True) is not False,
            )
        unique = _normalize_unique_constraints(table.get("unique_constraints", []))
        result[name] = (columns, unique, table.get("primary_key_is_unique", True))
    return result


def _relationship_signature(schema) -> frozenset[tuple[str, tuple[str, ...], str, tuple[str, ...]]]:
    rels: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()
    for rel in (schema.get("relationships") or []):
        if not isinstance(rel, dict) or rel.get("verified") is False:
            continue
        ft = str(rel.get("from_table") or "").strip().casefold()
        tt = str(rel.get("to_table") or "").strip().casefold()
        raw_fc = rel.get("from_columns") or ([rel["from_column"]] if rel.get("from_column") else [])
        raw_tc = rel.get("to_columns") or ([rel["to_column"]] if rel.get("to_column") else [])
        fc = tuple(str(c).strip().casefold() for c in raw_fc if c)
        tc = tuple(str(c).strip().casefold() for c in raw_tc if c)
        if ft and tt and fc and tc and len(fc) == len(tc):
            rels.add((ft, fc, tt, tc))
    return frozenset(rels)


def _detect_physical_drift(current: dict, expected_schema: dict) -> dict | None:
    """Compare live physical metadata against the employee's authorized schema.

    Applies any active RBAC/ABAC restrictions (`_restrictions`) to `current` first so
    restricted tables/columns never trigger false-positive SchemaChangedError, while
    genuinely added/removed/renamed tables, columns, types, keys, or FKs are detected.
    Returns None if no drift exists, or a structured drift diagnostic dict.
    """
    restrictions = expected_schema.get("_restrictions") if isinstance(expected_schema, dict) else None
    if isinstance(restrictions, dict) and restrictions:
        from metadata.schema_engine import project_schema_for_restrictions
        effective_current = project_schema_for_restrictions(current, restrictions)
    else:
        effective_current = current

    cur_sig = _signature(effective_current)
    exp_sig = _signature(expected_schema)
    cur_rels = _relationship_signature(effective_current)
    exp_rels = _relationship_signature(expected_schema)

    if cur_sig == exp_sig and cur_rels == exp_rels:
        return None

    missing_tables = sorted(set(exp_sig.keys()) - set(cur_sig.keys()))
    added_tables = sorted(set(cur_sig.keys()) - set(exp_sig.keys()))
    changed_tables: dict[str, dict[str, list[str]]] = {}
    for tname in sorted(set(exp_sig.keys()) & set(cur_sig.keys())):
        if cur_sig[tname] != exp_sig[tname]:
            cur_cols, exp_cols = cur_sig[tname][0], exp_sig[tname][0]
            changed_tables[tname] = {
                "missing_columns": sorted(set(exp_cols.keys()) - set(cur_cols.keys())),
                "added_columns": sorted(set(cur_cols.keys()) - set(exp_cols.keys())),
                "modified_columns": sorted(
                    c for c in (set(cur_cols.keys()) & set(exp_cols.keys())) if cur_cols[c] != exp_cols[c]
                ),
            }
    return {
        "missing_tables": missing_tables,
        "added_tables": added_tables,
        "changed_tables": changed_tables,
        "relationship_drift": cur_rels != exp_rels,
    }


class SQLExecutor:
    def __init__(self, connector):
        self.connector = connector

    def execute(self, query: SQLQuery, schema=None, max_rows=None, result_sink=None, *, verified_current_schema=None):
        from agent.runtime.execution_budget import ExecutionBudget, active_budget
        from config import ATLAS_DB_OPERATION_TIMEOUT_SECONDS
        budget = active_budget.get() or ExecutionBudget.configured()
        token = active_budget.set(budget)
        try:
            with budget.operation("sql_execution", ATLAS_DB_OPERATION_TIMEOUT_SECONDS):
                return self._execute(query, schema, max_rows, result_sink, verified_current_schema=verified_current_schema)
        finally:
            active_budget.reset(token)

    def _execute(self, query, schema, max_rows, result_sink, *, verified_current_schema=None):
        if not isinstance(query, SQLQuery):
            raise TypeError("SQLExecutor expects an SQLQuery object.")

        # Reinspect physical types/names/keys at the execution boundary (or reuse
        # batch snapshot / fingerprint-validated schema metadata cache).
        reader = getattr(self.connector, "get_schema_metadata", None)
        if schema and (verified_current_schema is not None or reader):
            if verified_current_schema is not None:
                current = verified_current_schema
            else:
                from metadata.schema_metadata_cache import get_cached_schema_metadata
                current = get_cached_schema_metadata(self.connector)
            drift = _detect_physical_drift(current, schema)
            if drift is not None:
                from metadata.schema_metadata_cache import invalidate_schema_metadata
                invalidate_schema_metadata(self.connector)
                raise SchemaChangedError(
                    "The physical schema changed; refresh metadata and retry the analysis",
                    drift_details=drift,
                )

        allowed_tables = None
        if schema:
            allowed_tables = (schema.get("tables") or {}).keys()

        dialect = getattr(self.connector, "dialect", "mysql")
        parameter_style = getattr(self.connector, "parameter_style", "format")

        # Shared execution boundary: even callers other than DataAgent cannot
        # execute a known unsupported database builtin/function.
        validate_sql_capabilities(
            query.sql, dialect=dialect, parameter_style=parameter_style,
            server_version=(schema or {}).get("server_version"),
        )
        sql = validate_select(
            query.sql,
            allowed_tables=allowed_tables,
            parameters=query.parameters,
            schema=schema,
            dialect=dialect,
            parameter_style=parameter_style,
        )

        if result_sink and hasattr(self.connector, "iter_select"):
            result = result_sink(self.connector.iter_select(sql, params=query.parameters))
        else:
            result = self.connector.execute_select(sql, params=query.parameters, max_rows=max_rows)
            if result_sink:
                if result.get("truncated"):
                    raise ValueError("This connector cannot stream the complete result")
                result = result_sink(iter([{"rows": result["rows"], "columns": result.get("columns", list(result["rows"][0]) if result["rows"] else [])}]))
        result["sql"] = sql
        result["sql_parameters"] = list(query.parameters or [])
        result["dialect"] = dialect
        result["parameter_style"] = parameter_style
        result["parameters_used"] = len(query.parameters)
        result["database_id"] = self.connector.connection_id
        result["database_name"] = self.connector.database_name
        from agent.sql_dialect import render_executable_sql
        rendered = render_executable_sql(sql, query.parameters, dialect=dialect, parameter_style=parameter_style)
        result["executable_sql"] = rendered["executable_sql"]
        result["sql_is_parameterized"] = rendered["is_parameterized"]
        result["sql_standalone_executable"] = rendered["standalone_executable"]
        if rendered["conversion_note"]:
            result["sql_conversion_note"] = rendered["conversion_note"]
        return result
