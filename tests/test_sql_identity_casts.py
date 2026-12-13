"""A numeric no-op needs exact enforced physical types, not broad affinity."""
from dataclasses import replace

import pytest
from test_atlas_v2 import grouped, sql_schema

from agent.compilation.model_sql import (
    render_native_query,
    SQLMeaningUnresolved,
    verify_generated_sql,
)
from agent.compilation.sql_compiler import SQLCompiler
from agent.schemas import SQLQuery


@pytest.mark.parametrize("source_type,target_type,accepted", [
    ("FLOAT", "FLOAT", True), ("INT", "INTEGER", True),
    ("DECIMAL(12,2)", "NUMERIC(12,2)", True),
    ("FLOAT", "REAL", False), ("REAL", "FLOAT", False),
    ("FLOAT", "FLOAT(24)", False), ("FLOAT(24)", "FLOAT", False),
    ("DECIMAL(12,2)", "FLOAT", False), ("DECIMAL(12,2)", "DECIMAL(12,1)", False),
    ("FLOAT", "INT", False),
])
def test_only_exact_enforced_numeric_identity_casts_can_certify(source_type, target_type, accepted):
    schema = sql_schema("mssql")
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["reading"]["type"] = source_type
    expected = SQLCompiler().compile(grouped(), schema)
    query = SQLQuery(sql=f"SELECT bucket,SUM(CAST(reading AS {target_type})) AS total,COUNT(*) AS records FROM Observations GROUP BY bucket", database_id="synth")
    candidate = replace(expected, query=query, generation="omnisql")
    if accepted: assert verify_generated_sql(candidate, expected, schema)
    else:
        with pytest.raises(SQLMeaningUnresolved): verify_generated_sql(candidate, expected, schema)


def test_projection_ctes_retain_the_physical_identity_cast_proof():
    schema = sql_schema("mssql")
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["reading"]["type"] = "FLOAT"
    expected = SQLCompiler().compile(grouped(), schema)
    query = SQLQuery(sql="WITH values_only AS(SELECT bucket,reading FROM Observations) SELECT bucket,SUM(CAST(reading AS FLOAT)) AS total,COUNT(*) AS records FROM values_only GROUP BY bucket", database_id="synth")
    assert verify_generated_sql(replace(expected, query=query, generation="omnisql"), expected, schema)


def test_unknown_physical_type_does_not_authorize_a_numeric_cast():
    schema = sql_schema("mssql")
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["reading"]["type"] = "FLOAT"
    expected = SQLCompiler().compile(grouped(), schema)
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["reading"]["type"] = "UNKNOWN"
    query = SQLQuery(sql="SELECT bucket,SUM(CAST(reading AS FLOAT)) AS total,COUNT(*) AS records FROM Observations GROUP BY bucket", database_id="synth")
    with pytest.raises(SQLMeaningUnresolved): verify_generated_sql(replace(expected, query=query, generation="omnisql"), expected, schema)


def test_dynamically_typed_backends_do_not_use_the_enforced_type_proof():
    schema = sql_schema("sqlite")
    expected = SQLCompiler().compile(grouped(), schema)
    query = SQLQuery(sql="SELECT bucket,SUM(CAST(reading AS REAL)) AS total,COUNT(*) AS records FROM Observations GROUP BY bucket", database_id="synth")
    with pytest.raises(SQLMeaningUnresolved): verify_generated_sql(replace(expected, query=query, generation="omnisql"), expected, schema)


@pytest.mark.parametrize("value", ["CAST(reading AS REAL)", "TRY_CAST(reading AS REAL)", "CONVERT(REAL,reading)", "TRY_CONVERT(REAL,reading)"])
def test_tsql_native_rendering_does_not_silently_widen_real_casts(value):
    query = SQLQuery(sql="SELECT " + value + " AS value FROM Observations", database_id="synth")
    with pytest.raises(SQLMeaningUnresolved, match="precision"):
        render_native_query(query, "tsql", "named")
