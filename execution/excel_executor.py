import pandas as pd


MONTHS = {
    month.lower(): index

    for index, month
    in enumerate(
        __import__(
            "calendar"
        ).month_name
    )

    if month
}


import ast
import operator


_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY_OPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def _metric_expression_ast(expression: str, columns) -> tuple[ast.AST, dict[str, str]]:
    """Parse only numeric column arithmetic; never evaluate model Python code."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("Empty Excel metric expression")
    # Recognize physical column names, including those containing spaces.
    # A bracketed identifier is handled explicitly; no data names are hardcoded.
    all_columns = sorted((str(c) for c in columns), key=len, reverse=True)
    identifiers = {}
    parts = []
    index = 0
    while index < len(expression):
        c = expression[index]
        if c.isspace() or c in "+-*/().0123456789":
            parts.append(c)
            index += 1
            continue
        matched = None
        if c in '[`':
            close = ']' if c == '[' else '`'
            end = expression.find(close, index + 1)
            if end >= 0:
                value = expression[index + 1:end]
                if value in all_columns:
                    matched = (value, end + 1)
        if matched is None:
            for name in all_columns:
                if not expression.startswith(name, index):
                    continue
                end = index + len(name)
                before = expression[index - 1] if index else ''
                after = expression[end] if end < len(expression) else ''
                if (before and (before.isalnum() or before == '_')) or (after and (after.isalnum() or after == '_')):
                    continue
                matched = (name, end)
                break
        if matched is None:
            raise ValueError("Metric expression contains an unknown column or invalid operator")
        name, end = matched
        alias = f"atlas_col_{len(identifiers)}"
        identifiers[alias] = name
        parts.append(alias)
        index = end
    try:
        tree = ast.parse(''.join(parts), mode='eval')
    except SyntaxError as exc:
        raise ValueError("Malformed Excel metric expression") from exc

    def verify(node):
        if isinstance(node, ast.Expression):
            verify(node.body)
        elif isinstance(node, ast.Name):
            if node.id not in identifiers:
                raise ValueError("Metric expression references an unknown column")
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            verify(node.left)
            verify(node.right)
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            verify(node.operand)
        elif isinstance(node, ast.Constant) and type(node.value) in (int, float):
            pass
        else:
            raise ValueError("Unsupported or unsafe Excel arithmetic expression")
    verify(tree)
    return tree, identifiers


def validate_metric_expression(expression: str, columns) -> None:
    _metric_expression_ast(expression, columns)


def metric(df, plan):
    if plan.metric_expression:
        tree, identifiers = _metric_expression_ast(plan.metric_expression, df.columns)
        def evaluate(node):
            if isinstance(node, ast.Expression):
                return evaluate(node.body)
            if isinstance(node, ast.Name):
                return pd.to_numeric(df[identifiers[node.id]], errors="coerce")
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, ast.UnaryOp):
                return _UNARY_OPS[type(node.op)](evaluate(node.operand))
            if isinstance(node, ast.BinOp):
                return _BINOPS[type(node.op)](evaluate(node.left), evaluate(node.right))
            raise ValueError("Invalid Excel arithmetic expression")
        result = evaluate(tree)
        return pd.to_numeric(result, errors="coerce") if isinstance(result, pd.Series) else pd.Series(result, index=df.index)
    if plan.operation == "count" and not plan.metric:
        return pd.Series(1, index=df.index, dtype="int64")
    if plan.metric not in df.columns:
        raise ValueError(f"Unknown metric: {plan.metric}")
    return pd.to_numeric(df[plan.metric], errors="coerce")


class ExcelExecutor:

    def __init__(
        self,
        df
    ):

        self.df = df.copy()

    # ========================================================
    # FILTERS
    # ========================================================

    def _apply_filters(
        self,
        df,
        plan
    ):

        filters = (
            plan.filters or {}
        )

        output = df.copy()

        # ====================================================
        # DATE FILTERS
        # ====================================================

        if (
            plan.date_column
            and plan.date_column
            in output.columns
        ):

            dates = pd.to_datetime(

                output[
                    plan.date_column
                ],

                errors="coerce"
            )

            if (
                filters.get(
                    "year"
                )
                is not None
            ):

                output = output[
                    dates.dt.year
                    ==
                    int(
                        filters[
                            "year"
                        ]
                    )
                ]

                dates = pd.to_datetime(

                    output[
                        plan.date_column
                    ],

                    errors="coerce"
                )

            if filters.get(
                "years"
            ):

                output = output[
                    dates.dt.year.isin(

                        [
                            int(x)

                            for x
                            in filters[
                                "years"
                            ]
                        ]
                    )
                ]

                dates = pd.to_datetime(

                    output[
                        plan.date_column
                    ],

                    errors="coerce"
                )

            if (
                filters.get(
                    "month"
                )
                is not None
            ):

                output = output[
                    dates.dt.month
                    ==
                    int(
                        filters[
                            "month"
                        ]
                    )
                ]

                dates = pd.to_datetime(

                    output[
                        plan.date_column
                    ],

                    errors="coerce"
                )

            if filters.get(
                "months"
            ):

                output = output[
                    dates.dt.month.isin(

                        [
                            int(x)

                            for x
                            in filters[
                                "months"
                            ]
                        ]
                    )
                ]

        # ====================================================
        # NORMAL FILTERS
        # ====================================================

        reserved = {

            "year",
            "years",
            "month",
            "months",
            "field",
            "value",
            "operator"
        }

        for (
            field,
            condition
        ) in filters.items():

            if field in reserved:
                continue

            if field not in output.columns:
                raise ValueError(f"Unknown Excel filter column: {field}")

            if isinstance(
                condition,
                dict
            ):

                operator = (
                    condition.get(
                        "operator",
                        "="
                    )
                )

                value = (
                    condition.get(
                        "value"
                    )
                )

            else:

                operator = "="
                value = condition

            # --------------------------------------------
            # EQUAL
            # --------------------------------------------

            if operator == "=":

                output = output[
                    output[field]
                    .astype(str)
                    ==
                    str(value)
                ]

            # --------------------------------------------
            # NOT EQUAL
            # --------------------------------------------

            elif operator in {
                "!=",
                "<>"
            }:

                output = output[
                    output[field]
                    .astype(str)
                    !=
                    str(value)
                ]

            # --------------------------------------------
            # NUMERIC OPERATORS
            # --------------------------------------------

            elif operator in {

                ">",
                ">=",
                "<",
                "<="
            }:

                numeric = pd.to_numeric(

                    output[field],

                    errors="coerce"
                )

                number = float(
                    value
                )

                if operator == ">":
                    output = output[
                        numeric > number
                    ]

                elif operator == ">=":
                    output = output[
                        numeric >= number
                    ]

                elif operator == "<":
                    output = output[
                        numeric < number
                    ]

                elif operator == "<=":
                    output = output[
                        numeric <= number
                    ]

            # --------------------------------------------
            # LIKE
            # --------------------------------------------

            elif operator == "LIKE":

                output = output[

                    output[field]
                    .astype(str)
                    .str.contains(

                        str(value),

                        case=False,

                        na=False,

                        regex=False
                    )
                ]

            else:

                raise ValueError(

                    f"Unsupported filter "
                    f"operator: "
                    f"{operator}"
                )

        # ====================================================
        # FILTER OPERATION
        # ====================================================

        if plan.operation == "filter" and "field" in filters:

            field = filters.get(
                "field"
            )

            if field not in output.columns:

                raise ValueError(

                    "Filter field is "
                    "missing or invalid."
                )

            value = filters.get(
                "value"
            )

            operator = filters.get(
                "operator",
                "="
            )

            if operator == "=":

                output = output[
                    output[field]
                    .astype(str)
                    ==
                    str(value)
                ]

            elif operator in {
                "!=",
                "<>"
            }:

                output = output[
                    output[field]
                    .astype(str)
                    !=
                    str(value)
                ]

            else:

                raise ValueError(

                    f"Unsupported filter "
                    f"operator: "
                    f"{operator}"
                )

        return output

    # ========================================================
    # EXECUTE
    # ========================================================

    def _frame_result(self, frame, *, max_rows=None):
        from agent.runtime.result_store import ResultStore
        from config import RESULT_BATCH_SIZE
        from metadata.schema_inspector import make_json_safe
        if max_rows is not None:
            return {"rows": [{str(k): make_json_safe(v) for k, v in row.items()} for row in frame.iloc[:max_rows].to_dict("records")]}
        def batches():
            for start in range(0, max(len(frame), 1), RESULT_BATCH_SIZE):
                yield {"columns": list(frame.columns), "rows": [{str(k): make_json_safe(v) for k, v in row.items()}
                    for row in frame.iloc[start:start + RESULT_BATCH_SIZE].to_dict("records")]}
        return ResultStore().materialize(batches())

    def execute(
        self,
        plan,
        max_rows=None
    ):

        # ========================================================
        # PREVIEW EXCEL DATA
        # ========================================================

        if plan.operation == "preview":
            return self._frame_result(self.df.iloc[:plan.limit], max_rows=max_rows)

        if plan.date_column and plan.date_column in self.df.columns:
            # Silently converting an entirely invalid date column to NaT
            # produces fabricated zero totals and misleading time trends.
            present = self.df[plan.date_column].notna()
            converted = pd.to_datetime(self.df[plan.date_column], errors="coerce")
            if present.any() and not converted[present].notna().all():
                raise ValueError(
                    "The selected date column contains unparseable dates; "
                    "time-based analysis would be unreliable"
                )

        df = self._apply_filters(
            self.df,
            plan
        )

        filters = (
            plan.filters or {}
        )

        # Filtering records is not a numeric aggregation. Avoid requiring
        # an invented metric merely to display matching spreadsheet rows.
        if plan.operation == "filter":
            return self._frame_result(df.iloc[:max_rows], max_rows=max_rows)

        metric_values = metric(
            df,
            plan
        )
        if plan.operation != "count" and not df.empty and metric_values.notna().sum() == 0:
            raise ValueError(
                "The requested Excel metric contains no valid numeric values"
            )

        operation = (
            plan.operation
        )

        # ====================================================
        # TOTAL
        # ====================================================

        if operation == "total":

            return {

                "rows": [

                    {
                        "result":
                            float(
                                metric_values.sum()
                            )
                    }
                ]
            }

        # ====================================================
        # AVERAGE
        # ====================================================

        if operation == "average":

            return {

                "rows": [

                    {
                        "result":
                            float(
                                metric_values.mean()
                            )
                    }
                ]
            }

        # ====================================================
        # MINIMUM
        # ====================================================

        if operation == "minimum":

            return {

                "rows": [

                    {
                        "result":
                            float(
                                metric_values.min()
                            )
                    }
                ]
            }

        # ====================================================
        # MAXIMUM
        # ====================================================

        if operation == "maximum":

            return {

                "rows": [

                    {
                        "result":
                            float(
                                metric_values.max()
                            )
                    }
                ]
            }

        # ====================================================
        # COUNT
        # ====================================================

        if operation == "count":

            return {

                "rows": [

                    {
                        "result":
                            int(
                                metric_values
                                .notna()
                                .sum()
                            )
                    }
                ]
            }

        # ====================================================
        # DIFFERENCE / COMPARE
        # ====================================================

        if operation in {

            "difference",
            "compare"
        }:

            if not plan.date_column:

                raise ValueError(
                    "A date column is required."
                )

            months = filters.get(
                "months",
                []
            )

            if len(months) != 2:

                raise ValueError(

                    "Exactly two months "
                    "are required."
                )

            dates = pd.to_datetime(

                df[
                    plan.date_column
                ],

                errors="coerce"
            )

            first = float(

                metric_values[
                    dates.dt.month
                    ==
                    int(months[0])
                ].sum()
            )

            second = float(

                metric_values[
                    dates.dt.month
                    ==
                    int(months[1])
                ].sum()
            )

            return {

                "rows": [

                    {
                        "month":
                            int(months[0]),

                        "total":
                            first
                    },

                    {
                        "month":
                            int(months[1]),

                        "total":
                            second
                    },

                    {
                        "difference":
                            second - first
                    }
                ]
            }

        # ====================================================
        # PERCENTAGE CHANGE
        # ====================================================

        if (
            operation
            == "percentage_change"
        ):

            if not plan.date_column:

                raise ValueError(
                    "A date column is required."
                )

            months = filters.get(
                "months",
                []
            )

            if len(months) != 2:

                raise ValueError(

                    "Exactly two months "
                    "are required."
                )

            dates = pd.to_datetime(

                df[
                    plan.date_column
                ],

                errors="coerce"
            )

            first = float(

                metric_values[
                    dates.dt.month
                    ==
                    int(months[0])
                ].sum()
            )

            second = float(

                metric_values[
                    dates.dt.month
                    ==
                    int(months[1])
                ].sum()
            )

            percentage = (

                None

                if first == 0

                else (

                    (
                        second - first
                    )
                    / abs(first)
                )
                * 100
            )

            return {

                "rows": [

                    {

                        "first_value":
                            first,

                        "second_value":
                            second,

                        "percentage_change":
                            percentage
                    }
                ]
            }

        # ====================================================
        # GROUP BY / TOP N / TREND
        # ====================================================

        if operation in {

            "group_by",
            "top_n",
            "trend"
        }:

            # ------------------------------------------------
            # TREND
            # ------------------------------------------------

            if operation == "trend":

                if not plan.date_column:

                    raise ValueError(
                        "A date column is "
                        "required."
                    )

                dates = pd.to_datetime(

                    df[
                        plan.date_column
                    ],

                    errors="coerce"
                )

                temp = pd.DataFrame({

                    "year":
                        dates.dt.year,

                    "month":
                        dates.dt.month,

                    "value":
                        metric_values.values
                }).dropna()

                output = (

                    temp
                    .groupby(
                        [
                            "year",
                            "month"
                        ],
                        as_index=False
                    )
                    .value
                    .sum()
                )

                output = output.rename(

                    columns={
                        "value":
                            "total"
                    }
                )

            # ------------------------------------------------
            # GROUP BY
            # ------------------------------------------------

            else:

                if not plan.group_by:

                    raise ValueError(
                        "No grouping column "
                        "specified."
                    )

                for group in (
                    plan.group_by
                ):

                    if group not in df.columns:

                        raise ValueError(

                            f"Unknown grouping "
                            f"column: {group}"
                        )

                temp = (
                    df[
                        plan.group_by
                    ].copy()
                )

                temp[
                    "_metric"
                ] = metric_values.values

                output = (

                    temp
                    .groupby(
                        plan.group_by,
                        dropna=False
                    )[
                        "_metric"
                    ]
                    .sum()
                    .reset_index(
                        name="total"
                    )
                )

                if operation == "top_n":

                    output = (
                        output
                        .sort_values(
                            "total",
                            ascending=False
                        )
                    )

            if plan.limit is None:
                raise ValueError("Specify the requested ranking count; an analytical limit is never supplied automatically")
            limit = int(plan.limit)

            output = (
                output
                .head(limit)
            )

            return self._frame_result(output, max_rows=max_rows)

        # ====================================================
        # FILTER
        # ====================================================

        if operation == "filter":

            return self._frame_result(df
                    .iloc[:max_rows], max_rows=max_rows)

        raise ValueError(

            f"Unsupported operation: "
            f"{operation}"
        )
