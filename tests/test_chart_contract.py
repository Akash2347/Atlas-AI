from chart_contract import SUPPORTED_CHART_TYPES, validate_chart


def test_supported_recommendation_is_normalized():
    rows = [{"month": "Jan", "amount": 2}, {"month": "Feb", "amount": 5}]
    spec, error = validate_chart(
        {"recommended": True, "chart_type": "line", "x_axis": "month", "y_axis": "amount", "series": ["amount"]},
        rows,
        ["month", "amount"],
    )
    assert error is None and spec["chart_type"] == "line"


def test_invalid_chart_falls_back_without_fabricating_data():
    rows = [{"label": "A", "value": 2}, {"label": "B", "value": 4}]
    spec, error = validate_chart(
        {"recommended": True, "chart_type": "candlestick", "x_axis": "missing", "y_axis": "fake"},
        rows,
        ["label", "value"],
    )
    assert error is None and spec["chart_type"] == "bar" and spec["y_axis"] == "value"


def test_single_row_scalar_is_not_recommended_as_chart():
    spec, error = validate_chart(
        {"recommended": True, "chart_type": "bar", "x_axis": "label", "y_axis": "value", "series": ["value"]},
        [{"label": "Only", "value": 2}],
        ["label", "value"],
    )
    assert error is None and spec["recommended"] is False


def test_registry_is_explicit():
    assert "bar" in SUPPORTED_CHART_TYPES and "candlestick" not in SUPPORTED_CHART_TYPES
