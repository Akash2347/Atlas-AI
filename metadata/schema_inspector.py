from datetime import date, datetime
from decimal import Decimal
import math
import threading
import time

import pandas as pd


_SCHEMA_CACHE = {}
_SCHEMA_CACHE_LOCK = threading.Lock()

_SCHEMA_CACHE_TTL = 600


def decimal_to_json(value: Decimal):
    """Return a JSON number for a Decimal, or a string when a number would lose precision.

    SQL SUM/AVG over DECIMAL/MONEY columns returns Decimal. Sending it as a string
    breaks sorting, charts and natural-language summaries; a float would silently
    round very long values, so those (rare) cases remain exact strings.
    """
    if not value.is_finite():
        return None
    if value == value.to_integral_value():
        number = int(value)
        return number if abs(number) <= 2 ** 53 else str(value)
    return float(value) if len(value.as_tuple().digits) <= 15 else str(value)


def make_json_safe(value):

    if value is None:
        return None

    # Pandas NaT is a datetime subclass. Check missingness before isoformat(),
    # otherwise date parsing/window outputs expose the string "NaT" as a date.
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    if isinstance(value, Decimal):
        return decimal_to_json(value)

    if isinstance(value, float):

        if math.isnan(value) or math.isinf(value):
            return None

    if isinstance(value, (str, int, float, bool)):
        return value

    return str(value)


# ============================================================
# EXCEL / CSV
# ============================================================

def _infer_series_type(series) -> str:
    """Infer a concise semantic data type, detecting mixed types in object columns safely."""
    dtype_str = str(series.dtype)
    if dtype_str != "object":
        return dtype_str
    non_null = series.dropna().head(50).tolist()
    if not non_null:
        return "empty"
    kinds: set[str] = set()
    for val in non_null:
        if isinstance(val, bool):
            kinds.add("bool")
        elif isinstance(val, int):
            kinds.add("int")
        elif isinstance(val, (float, Decimal)):
            kinds.add("float")
        elif isinstance(val, (datetime, date, pd.Timestamp)):
            kinds.add("datetime")
        else:
            kinds.add("string")
    if len(kinds) == 1:
        only = next(iter(kinds))
        return "string" if only == "string" else only
    if kinds == {"int", "float"}:
        return "numeric"
    return f"mixed ({', '.join(sorted(kinds))})"


def inspect_dataframe(
    dataframe,
    source_name="excel",
    sample_size=3
):

    columns = {}

    for column in dataframe.columns:

        series = dataframe[column]
        raw_samples = [
            make_json_safe(value)
            for value in (
                series
                .dropna()
                .head(sample_size)
                .tolist()
            )
        ]
        bounded_samples = [
            (s[:80] if isinstance(s, str) else s)
            for s in raw_samples
            if s is not None
        ]

        columns[str(column)] = {

            "type": str(
                series.dtype
            ),
            "inferred_type": _infer_series_type(series),

            "sample_values": bounded_samples,
        }
        # DataFrame attributes are source metadata, separate from advisory model hints.
        columns[str(column)].update({key: value for key, value in
            dataframe.attrs.get("column_metadata", {}).get(str(column), {}).items()
            if key in {"description", "unit", "aggregation", "allowed_aggregations", "computed", "aliases"}})

    sample_rows = []

    for _, row in dataframe.head(
        sample_size
    ).iterrows():

        sample_rows.append({

            str(column): make_json_safe(value)

            for column, value
            in row.items()

        })

    return {

        "source": source_name,
        "path": dataframe.attrs.get("source_path"),
        "mtime_ns": dataframe.attrs.get("source_mtime_ns"),
        "size": dataframe.attrs.get("source_size"),
        "sheet": dataframe.attrs.get("source_sheet"),

        "type": "spreadsheet",

        "row_count": int(
            len(dataframe)
        ),

        "columns": columns,

        "sample_rows": sample_rows
    }


# ============================================================
# LIVE MYSQL SCHEMA AND RELATIONSHIPS
# ============================================================

def inspect_sql_database(connector, sample_size=0, max_tables=None):
    """Discover schema, PKs and foreign-key relationships without reading rows."""
    if hasattr(connector, "get_schema_metadata"):
        from metadata.schema_metadata_cache import get_cached_schema_metadata
        metadata = get_cached_schema_metadata(connector)
        tables = metadata["tables"]
        relationships = metadata.get("relationships", [])
    else:
        # Supports existing custom connectors without an upgraded metadata API.
        tables = {
            table: {"columns": {
                column["name"]: {
                    "type": str(column["type"]),
                    "nullable": column.get("nullable"),
                    "primary_key": column.get("key") == "PRI",
                }
                for column in connector.get_columns(table)
            }}
            for table in connector.get_tables()
        }
        relationships = (connector.get_foreign_keys()
                         if hasattr(connector, "get_foreign_keys") else [])
    return {
        "source": "sql",
        "type": "sql_database",
        "dialect": getattr(connector, "dialect", "mysql"),
        "parameter_style": getattr(connector, "parameter_style", "format"),
        "database_id": connector.connection_id,
        "database_name": connector.database_name,
        "label": connector.label,
        "tables": tables,
        "relationships": relationships,
        "inspection_warnings": metadata.get("inspection_warnings", []) if hasattr(connector, "get_schema_metadata") else [],
        "server_version": metadata.get("server_version") if hasattr(connector, "get_schema_metadata") else None,
    }


def _schema_key(connector):
    return (
        str(getattr(connector, "authorization_context", "local") or "local"),
        id(connector),
        int(getattr(connector, "_config_generation", 0) or 0),
        connector.connection_id,
        connector.database_name,
        connector.host,
        connector.port,
        getattr(connector, "username", ""),
        getattr(connector, "dialect", "mysql"),
    )


def invalidate_cached_sql_schema(connector=None):
    """Force refresh including the underlying 10-minute metadata cache."""
    from metadata.schema_metadata_cache import invalidate_schema_metadata
    invalidate_schema_metadata(connector)
    with _SCHEMA_CACHE_LOCK:
        if connector is None:
            _SCHEMA_CACHE.clear()
        else:
            conn_id = id(connector)
            for k in [key for key in _SCHEMA_CACHE if key[1] == conn_id]:
                _SCHEMA_CACHE.pop(k, None)


def inspect_sql_database_cached(connector, sample_size=0):
    key = _schema_key(connector)
    with _SCHEMA_CACHE_LOCK:
        cached = _SCHEMA_CACHE.get(key)
        if cached and time.time() - cached[0] < _SCHEMA_CACHE_TTL:
            return cached[1]
    schema = inspect_sql_database(connector, sample_size=sample_size)
    with _SCHEMA_CACHE_LOCK:
        _SCHEMA_CACHE[key] = (time.time(), schema)
    return schema


def compact_schema(schema):
    if not schema:
        return schema
    if schema.get("type") in {"mysql_database", "sql_database"}:
        return {
            "source": "sql",
            "dialect": schema.get("dialect", "mysql"),
            "parameter_style": schema.get("parameter_style", "format"),
            "server_version": schema.get("server_version"),
            "database_id": schema.get("database_id"),
            "database_name": schema.get("database_name"),
            "label": schema.get("label"),
            "tables": {
                table: {
                    **({"description": data["description"]} if data.get("description") else {}),
                    **({"row_grain": data["row_grain"]} if data.get("row_grain") else {}),
                    "schema": data.get("schema"),
                    "unique_constraints": data.get("unique_constraints", []),
                    "unique_constraints_status": data.get("unique_constraints_status", "unavailable" if data.get("unique_constraints", []) is None else "verified"),
                    "name": data.get("name", table),
                    "columns": {
                        name: {
                            "type": info.get("type", ""),
                            "pk": bool(info.get("primary_key")),
                            "nullable": info.get("nullable"),
                            **{key: info[key] for key in ("description", "unit", "aggregation", "allowed_aggregations", "computed", "aliases", "grain") if key in info},
                        }
                        for name, info in data.get("columns", {}).items()
                    },
                }
                for table, data in schema.get("tables", {}).items()
            },
            "relationships": schema.get("relationships", []),
            "inspection_warnings": schema.get("inspection_warnings", []),
        }
    if schema.get("type") == "spreadsheet":
        return {
            "source": schema.get("source"),
            **{key: schema[key] for key in ("path", "mtime_ns", "size", "sheet", "row_count") if key in schema},
            **{key: schema[key] for key in ("description", "row_grain") if key in schema},
            "columns": {
                name: (
                    {key: info[key] for key in ("type", "inferred_type", "sample_values", "description", "unit", "aggregation", "allowed_aggregations", "computed", "aliases", "nullable", "primary_key", "pk", "grain") if key in info}
                    if isinstance(info, dict) else {"type": str(info)}
                )
                for name, info in schema.get("columns", {}).items()
            },
            "sample_rows": schema.get("sample_rows", [])[:2],
        }
    return schema
