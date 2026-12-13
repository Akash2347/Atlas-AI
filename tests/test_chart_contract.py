from chart_contract import SUPPORTED_CHART_TYPES, validate_chart


def test_supported_recommendation_is_normalized():
    spec, error = validate_chart({"recommended": True, "chart_type": "line", "x_axis": "month", "y_axis": "amount", "series": ["amount"]}, [{"month": "Jan", "amount": 2}], ["month", "amount"])
    assert error is None and spec["chart_type"] == "line"


def test_invalid_chart_falls_back_without_fabricating_data():
    spec, error = validate_chart({"recommended": True, "chart_type": "candlestick", "x_axis": "missing", "y_axis": "fake"}, [{"label": "A", "value": 2}], ["label", "value"])
    assert error is None and spec["chart_type"] == "bar" and spec["y_axis"] == "value"


def test_registry_is_explicit():
    assert "bar" in SUPPORTED_CHART_TYPES and "candlestick" not in SUPPORTED_CHART_TYPES
