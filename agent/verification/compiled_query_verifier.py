"""Supported strategy: independently recompile trusted IR and compare full AST/binds.

This establishes compiler-artifact integrity for this compiler's supported subset;
it deliberately does not assert arbitrary SQL equivalence.
"""
from security.sql_validator import sql_for_parsing, validate_select
import sqlglot

from agent.compilation.dialect_registry import get_adapter
from agent.compilation.sql_compiler import SQLCompiler
from agent.runtime.reasoning_cache import fingerprint


def verify_sql_artifact(artifact, plan, schema, *, question="", history=None):
    if artifact.plan_fingerprint != plan.fingerprint() or artifact.schema_fingerprint != fingerprint(schema):
        raise ValueError("Compiled artifact has stale plan/schema provenance")
    expected = SQLCompiler().compile(plan, schema, parameter_style=artifact.parameter_style,
                                     question=question, history=history)
    if artifact.generation == "omnisql":
        from agent.compilation.model_sql import verify_generated_sql
        verify_generated_sql(artifact, expected, schema)
    dialect = get_adapter(artifact.dialect).sqlglot
    actual_trees = sqlglot.parse(sql_for_parsing(artifact.query.sql, artifact.parameter_style), read=dialect)
    expected_tree = sqlglot.parse_one(sql_for_parsing(expected.query.sql, expected.parameter_style), read=dialect)
    if artifact.generation != "omnisql" and (len(actual_trees) != 1 or actual_trees[0] != expected_tree or
            artifact.query.sql != expected.query.sql or artifact.query.parameters != expected.query.parameters):
        raise ValueError("Compiled SQL differs from the verified graph's supported compilation")
    if artifact.query.database_id != expected.query.database_id:
        raise ValueError("Compiled SQL changed its source")
    # Keep the existing safety/identifier/capability boundary.
    db = schema["sql"]["databases"][artifact.query.database_id]
    validate_select(artifact.query.sql, parameters=artifact.query.parameters, schema=db,
                    allowed_tables=db["tables"], dialect=artifact.dialect, parameter_style=artifact.parameter_style)
    if question:
        from security.question_coverage import validate_question_coverage
        from agent.semantic_sql_guard import validate_semantic_sql
        validate_question_coverage(question, artifact.query.sql, artifact.query.parameters, db,
                                   dialect=artifact.dialect, parameter_style=artifact.parameter_style)
        validate_semantic_sql(question, artifact.query.sql, db, dialect=artifact.dialect,
                              parameter_style=artifact.parameter_style)
    return True


def verify_dataframe_artifact(artifact, plan, schema, *, question="", history=None):
    from agent.compilation.excel_compiler import DataFrameCompiler
    expected = DataFrameCompiler().compile(plan, schema, question=question, history=history)
    if artifact != expected:
        raise ValueError("Dataframe artifact differs from the verified operation graph")
    return True
