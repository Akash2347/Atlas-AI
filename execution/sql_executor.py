from security.sql_validator import validate_select

from agent.schemas import SQLQuery
from agent.sql_capabilities import validate_sql_capabilities


class SchemaChangedError(ValueError):
    """Physical schema changed since analytical verification; execution is refused."""


def _signature(schema):
    result = {}
    for name, table in (schema.get("tables") or {}).items():
        columns = {}
        for column, value in (table.get("columns") or {}).items():
            info = value if isinstance(value, dict) else {"type": value}
            pk = bool(info.get("pk", info.get("primary_key", False)))
            columns[column] = (str(info.get("type", "")).casefold().replace(" ", ""), pk,
                               False if pk else info.get("nullable", True) is not False)
        constraints = table.get("unique_constraints", [])
        unique = None if constraints is None else sorted((tuple(c.get("column_names") or []), bool(c.get("is_filtered"))) for c in constraints)
        result[name] = (columns, unique, table.get("primary_key_is_unique", True))
    return result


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
            if _signature(current) != _signature(schema) or current.get("relationships", []) != schema.get("relationships", []):
                from metadata.schema_metadata_cache import invalidate_schema_metadata
                invalidate_schema_metadata(self.connector)
                raise SchemaChangedError("The physical schema changed; refresh metadata and retry the analysis")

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
