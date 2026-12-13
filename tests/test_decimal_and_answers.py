"""Decimal results must stay numeric so summaries, rankings and charts work."""
from decimal import Decimal

from metadata.schema_inspector import make_json_safe
from web_api.formatters import _grounded_numbers, _human_value, format_answer


def test_decimal_becomes_json_number_when_exact():
    assert make_json_safe(Decimal("1254800.50")) == 1254800.5
    assert make_json_safe(Decimal("100")) == 100 and isinstance(make_json_safe(Decimal("100")), int)
    assert make_json_safe(Decimal("NaN")) is None


def test_decimal_too_precise_for_a_float_stays_an_exact_string():
    assert make_json_safe(Decimal("1." + "1" * 20)) == "1." + "1" * 20
    assert make_json_safe(Decimal(2 ** 60)) == str(2 ** 60)


def test_sql_decimal_totals_and_rankings_are_summarised():
    total = {"rows": [{"Total_Revenue": make_json_safe(Decimal("1254800.00"))}], "row_count": 1}
    assert "₹12.55 lakh" in format_answer(total, "What is total revenue?")
    groups = {"rows": [{"Region": "West", "Revenue": make_json_safe(Decimal("20.50"))},
                       {"Region": "East", "Revenue": make_json_safe(Decimal("120.25"))}]}
    answer = format_answer(groups, "Which region has the highest revenue?")
    assert "East" in answer and "120.25" in answer


def test_small_values_are_not_rounded_to_zero():
    assert _human_value(0.001) == "0.001"
    assert _human_value(1234.5) == "1,234.5"
    assert _human_value(100.0) == "100"


def test_scaled_figures_cannot_bypass_number_grounding():
    rows = [{"a": 1200000.0}]
    assert not _grounded_numbers("Revenue was 1.2M", "q", rows)
    assert not _grounded_numbers("Revenue was 3 million", "q", rows)
    assert _grounded_numbers("Revenue was 1,200,000", "q", rows)
