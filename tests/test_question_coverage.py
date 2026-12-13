"""Schema-independent regressions for question-vs-query coverage."""
import pytest

pytest.importorskip("sqlglot")
from security.question_coverage import validate_question_coverage


@pytest.fixture
def schema():
    # Arbitrary fictional identifiers, no production dataset assumptions.
    return {"tables": {
        "events": {"columns": {"Region": {"type": "text"}, "Qty": {"type": "int"}}},
        "capacity": {"columns": {"Region": {"type": "text"}, "Balance": {"type": "int"}}},
    }}


def test_reject_omitted_explicit_table(schema):
    with pytest.raises(ValueError, match="omits table"):
        validate_question_coverage(
            "Show events and capacity by Region",
            "SELECT SUM(`Balance`) FROM `capacity`", [], schema,
        )


def test_reject_inline_user_value(schema):
    with pytest.raises(ValueError, match="string filter"):
        validate_question_coverage(
            "Show capacity in East",
            "SELECT SUM(`Balance`) FROM `capacity` WHERE `Region` = 'East'", [], schema,
        )


def test_reject_missing_breakdown(schema):
    with pytest.raises(ValueError, match="breakdown"):
        validate_question_coverage(
            "Show capacity by Region",
            "SELECT SUM(`Balance`) FROM `capacity`", [], schema,
        )


def test_accept_parameterized_grouped_query(schema):
    validate_question_coverage(
        "Show capacity by Region",
        "SELECT `Region`, SUM(`Balance`) FROM `capacity` WHERE `Region` = %s GROUP BY `Region`",
        ["East"], schema,
    )
