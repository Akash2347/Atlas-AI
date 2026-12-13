"""Schema-grounded validation for Atlas' supported Pandas Excel/CSV operations.

A plan may be syntactically valid JSON yet unsupported or misleading for the
question. Validate it before executing against a user's DataFrame.
"""
from __future__ import annotations

import re

from agent.schemas import QueryPlan

SUPPORTED_OPERATIONS = frozenset({
    "preview", "total", "average", "minimum", "maximum", "count",
    "difference", "compare", "group_by", "top_n", "filter",
    "trend", "percentage_change",
})
AGGREGATE_OPERATIONS = frozenset({
    "total", "average", "minimum", "maximum", "difference", "compare",
    "group_by", "top_n", "trend", "percentage_change",
})
TIME_OPERATIONS = frozenset({"difference", "compare", "trend", "percentage_change"})
GROUP_OPERATIONS = frozenset({"group_by", "top_n"})
FILTER_OPERATORS = frozenset({"=", "!=", "<>", ">", ">=", "<", "<=", "LIKE"})
DATE_FILTERS = frozenset({"year", "years", "month", "months"})
CONTROL_FILTERS = frozenset({"field", "value", "operator"})


class ExcelPlanValidationError(ValueError):
    """Invalid or unsupported plan from the Excel model."""


def unsupported_excel_statistic(question: str) -> bool:
    """True only for analytics the current Pandas executor cannot compute."""
    return bool(re.search(
        r"\b(?:standard deviation|std\.?\s*dev(?:iation)?|variance|"
        r"coefficient of variation|CV|z[ -]?score|correlation|regression)\b",
        question, flags=re.I,
    ))


def validate_excel_plan(plan: QueryPlan, excel_schema: dict, question: str = "") -> None:
    sheets = (excel_schema.get("excel") or {})
    if plan.sheet not in sheets:
        raise ExcelPlanValidationError("Unknown Excel file/sheet; use an exact connected key")
    columns = set((sheets[plan.sheet].get("columns") or {}).keys())
    operation = plan.operation
    if operation not in SUPPORTED_OPERATIONS:
        raise ExcelPlanValidationError(
            f"Excel operation {operation!r} is unsupported; use a listed operation "
            "or explain the limitation instead of inventing an operation"
        )

    # The Pandas executor does not currently implement some multi-stage
    # statistics. Reject unsupported analyses instead of silently mapping to
    # an unrelated sum/mean or pretending to answer the user's question.
    statistical_request = unsupported_excel_statistic(question)
    if statistical_request:
        raise ExcelPlanValidationError(
            "This analytical statistic is not supported by the current "
            "Excel/Pandas operation set; no result was fabricated"
        )

    if plan.metric and plan.metric not in columns:
        raise ExcelPlanValidationError(f"Unknown metric column: {plan.metric}")
    if plan.date_column and plan.date_column not in columns:
        raise ExcelPlanValidationError(f"Unknown date column: {plan.date_column}")
    if any(col not in columns for col in plan.columns):
        raise ExcelPlanValidationError("Unknown column in Excel selection")
    if any(col not in columns for col in plan.group_by):
        raise ExcelPlanValidationError("Unknown Excel grouping column")
    if operation in AGGREGATE_OPERATIONS and not (plan.metric or plan.metric_expression):
        raise ExcelPlanValidationError("An aggregation requires a metric or metric_expression")
    if operation in TIME_OPERATIONS and not plan.date_column:
        raise ExcelPlanValidationError("The requested time analysis needs a verified date column")
    if operation in GROUP_OPERATIONS and not plan.group_by:
        raise ExcelPlanValidationError("Group-by / top-N requires grouping columns")
    if plan.metric_expression:
        from execution.excel_executor import validate_metric_expression
        validate_metric_expression(plan.metric_expression, columns)

    filters = plan.filters or {}
    if not isinstance(filters, dict):
        raise ExcelPlanValidationError("Excel filters must be a JSON object")
    for field, condition in filters.items():
        if field in DATE_FILTERS:
            if not plan.date_column:
                raise ExcelPlanValidationError(f"Date filter {field} requires a date column")
            if field in {"years", "months"} and not isinstance(condition, list):
                raise ExcelPlanValidationError(f"{field} filter must be a list")
            try:
                values = condition if isinstance(condition, list) else [condition]
                for value in values:
                    if isinstance(value, bool):
                        raise ValueError()
                    int(value)
            except (TypeError, ValueError) as exc:
                raise ExcelPlanValidationError(f"Invalid numeric date filter: {field}") from exc
            continue
        if field in CONTROL_FILTERS:
            continue
        if field not in columns:
            raise ExcelPlanValidationError(f"Unknown Excel filter column: {field}")
        if isinstance(condition, dict):
            if condition.get("operator", "=").upper() not in FILTER_OPERATORS:
                raise ExcelPlanValidationError("Unsupported Excel filter operator")
            if "value" not in condition:
                raise ExcelPlanValidationError("Excel filter condition is missing value")
    if operation == "filter" and "field" in filters:
        if filters["field"] not in columns:
            raise ExcelPlanValidationError("Filter field must be an existing column")
        if str(filters.get("operator", "=")).upper() not in FILTER_OPERATORS:
            raise ExcelPlanValidationError("Unsupported filter operation")
    elif operation == "filter" and not any(f in columns for f in filters):
        raise ExcelPlanValidationError("Filter operation requires a real column filter")
    if operation in {"difference", "compare", "percentage_change"}:
        months = filters.get("months")
        if not isinstance(months, list) or len(months) != 2:
            raise ExcelPlanValidationError("Time comparison requires exactly two months")
