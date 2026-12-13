"""Regressions: cross-dialect correction and verified Excel planning.

No dataset-specific logic exists in production; small synthetic names below
only test that live schema keys are obeyed.
"""
import json

import pandas as pd
import pytest

from agent.excel_plan_guard import ExcelPlanValidationError, validate_excel_plan
from agent.schemas import QueryPlan
from execution.excel_executor import ExcelExecutor


EXCEL_SCHEMA = {"excel": {"sample.xlsx::Sheet9": {
    "columns": {"Units Sold": {"type": "int64"},
                "Unit Cost": {"type": "float64"},
                "OrderDate": {"type": "datetime64"},
                "Channel": {"type": "string"}}
}}}


def excel_plan(**kwargs):
    base = {"source": "excel", "sheet": "sample.xlsx::Sheet9", "operation": "total",
            "metric_expression": "[Units Sold] * [Unit Cost]"}
    base.update(kwargs)
    return QueryPlan.model_validate(base)


def test_excel_expression_column_names_with_spaces():
    df = pd.DataFrame({"Units Sold": [2, 3], "Unit Cost": [7, 10]})
    plan = excel_plan()
    validate_excel_plan(plan, EXCEL_SCHEMA, "What is total revenue?")
    assert ExcelExecutor(df).execute(plan)["rows"] == [{"result": 44.0}]


@pytest.mark.parametrize("malicious", [
    '__import__("os").system("whoami")',
    "[Units Sold] ** 3",
    "[Units Sold]; print(5)",
    "[Units Sold] + missing_col",
])
def test_excel_expression_never_executes_python(malicious):
    with pytest.raises(ValueError):
        validate_excel_plan(excel_plan(metric_expression=malicious), EXCEL_SCHEMA)


def test_excel_rejects_unverified_filter():
    with pytest.raises(ExcelPlanValidationError, match="filter column"):
        validate_excel_plan(
            excel_plan(filters={"invented_region": "EMEA"}), EXCEL_SCHEMA)


def test_excel_unsupported_statistical_request_fails_honestly():
    with pytest.raises(ExcelPlanValidationError, match="not supported"):
        validate_excel_plan(
            excel_plan(operation="total", metric="Units Sold", metric_expression=None),
            EXCEL_SCHEMA, "Calculate standard deviation per restaurant")


def test_excel_rejects_missing_metric_and_invalid_operation():
    with pytest.raises(ExcelPlanValidationError, match="aggregation requires"):
        validate_excel_plan(excel_plan(metric_expression=None), EXCEL_SCHEMA)
    with pytest.raises(ExcelPlanValidationError, match="unsupported"):
        validate_excel_plan(excel_plan(operation="invented_aggregation"), EXCEL_SCHEMA)


def test_excel_filter_rows_requires_no_numeric_metric():
    df = pd.DataFrame({"Channel": ["Web", "Store"], "Units Sold": [4, 6]})
    plan = excel_plan(operation="filter", metric=None, metric_expression=None,
                      filters={"Channel": "Web"})
    validate_excel_plan(plan, EXCEL_SCHEMA, "Show web records")
    assert ExcelExecutor(df).execute(plan)["rows"] == [
        {"Channel": "Web", "Units Sold": 4}
    ]


def test_excel_filter_never_ignores_unknown_column():
    df = pd.DataFrame({"Units Sold": [2, 3], "Unit Cost": [7, 10]})
    plan = excel_plan(filters={"invented_region": "x"})
    with pytest.raises(ValueError, match="Unknown Excel filter column"):
        ExcelExecutor(df).execute(plan)


def test_sql_function_guard_all_dialect_aliases():
    from agent.sql_dialect_guard import validate_generated_sql_dialect
    for name in ("mssql", "sqlserver", "sql_server", "tsql", "mysql", "mariadb",
                 "postgres", "postgresql", "sqlite", "oracle", "duckdb"):
        validate_generated_sql_dialect("SELECT 1", name)
    for name in ("mssql", "tsql", "mysql", "postgres", "oracle"):
        with pytest.raises(ValueError, match="strftime"):
            validate_generated_sql_dialect("SELECT strftime('%Y', event_date) FROM obj", name)
    for name in ("sqlite", "duckdb"):
        validate_generated_sql_dialect("SELECT strftime('%Y', event_date) FROM obj", name)


def test_guard_ignores_quotes_and_comments():
    from agent.sql_dialect_guard import validate_generated_sql_dialect
    validate_generated_sql_dialect(
        "SELECT 'strftime(date)' AS phrase FROM t -- strftime('x', y)", "mssql"
    )


# SQLGlot required by the original app; unavailable in this build container.
@pytest.mark.parametrize("target", [
    "mssql", "sqlserver", "sql_server", "tsql", "mysql", "mariadb",
    "postgres", "postgresql", "oracle",
])
def test_sqlite_strftime_is_translated_or_rejected_safely(target):
    pytest.importorskip("sqlglot")
    from agent.sql_dialect import convert_sql_dialect
    try:
        result = convert_sql_dialect(
            "SELECT strftime('%Y-%m', event_date) AS period FROM events", target
        )
    except ValueError as exc:
        assert "cannot safely" in str(exc).lower() or "not supported" in str(exc).lower()
    else:
        from agent.sql_dialect_guard import validate_generated_sql_dialect
        validate_generated_sql_dialect(result, target)
        assert "strftime" not in result.lower()


def test_native_sql_not_changed():
    from agent.sql_dialect import convert_sql_dialect
    for d, stmt in [
        ("mssql", "SELECT YEAR(event_date) FROM events"),
        ("mysql", "SELECT YEAR(event_date) FROM events"),
        ("postgresql", "SELECT DATE_TRUNC('month', event_date) FROM events"),
        ("sqlite", "SELECT strftime('%Y', event_date) FROM events"),
        ("oracle", "SELECT EXTRACT(YEAR FROM event_date) FROM events"),
        ("duckdb", "SELECT STRFTIME(event_date, '%Y') FROM events"),
    ]:
        assert convert_sql_dialect(stmt, d) == stmt


def test_sql_multi_dialect_query_refused():
    from agent.sql_dialect import detect_generated_dialect
    with pytest.raises(ValueError, match="mixes"):
        detect_generated_dialect(
            "SELECT strftime('%Y', date_col), DATE_FORMAT(date_col, '%Y') FROM x", "tsql"
        )


def test_excel_planner_repairs_invalid_json_plan(monkeypatch):
    pytest.importorskip("sqlglot")
    from agent import planner as planner_module
    from agent.planner import QueryPlanner
    monkeypatch.setattr(planner_module, "SQL_REPAIR_ATTEMPTS", 1)
    outputs = iter([
        {"source": "excel", "sheet": "sample.xlsx::Sheet9", "operation": "total",
         "metric": "invented"},
        {"source": "excel", "sheet": "sample.xlsx::Sheet9", "operation": "total",
         "metric": "Units Sold"},
    ])
    class FakeLLM:
        def __init__(self):
            self.prompts = []
        def generate_excel_plan(self, sys_prompt, user_prompt):
            self.prompts.append(user_prompt)
            return json.dumps(next(outputs))
    planner = QueryPlanner.__new__(QueryPlanner)
    planner.llm = FakeLLM()
    plan = planner.generate_excel_plan("total units sold", EXCEL_SCHEMA)
    assert plan.metric == "Units Sold"
    assert len(planner.llm.prompts) == 2
    assert "CORRECTION REQUIRED" in planner.llm.prompts[-1]
