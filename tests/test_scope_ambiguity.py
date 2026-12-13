"""Regression tests for SQLGlot selected-source resolution.

Run from project root:
    python -m pytest tests/test_scope_ambiguity.py -q
"""
import pytest

pytest.importorskip("sqlglot")

from agent.sql_identifier_repair import repair_sql_identifiers
from security.sql_validator import validate_select


SCHEMA = {
    "tables": {
        "transactions": {
            "columns": {
                "Transaction ID": {"type": "int"},
                "Sales Ratio": {"type": "double"},
                "Sale Amount": {"type": "decimal"},
            }
        }
    }
}


def test_unused_cte_is_not_an_extra_column_owner():
    sql = """
        WITH unused AS (
            SELECT `Sales Ratio` FROM transactions
        )
        SELECT `Sales Ratio` FROM transactions
    """
    assert validate_select(sql, schema=SCHEMA, dialect="mysql") == sql.strip()


def test_derived_source_qualified_column_is_valid():
    sql = """
        WITH ratios AS (
            SELECT `Sales Ratio` AS ratio FROM transactions
        )
        SELECT r.ratio FROM ratios AS r
    """
    assert validate_select(sql, schema=SCHEMA, dialect="mysql") == sql.strip()


def test_unqualified_column_from_two_joined_sources_is_rejected():
    sql = """
        SELECT `Sales Ratio`
        FROM transactions AS a
        JOIN transactions AS b
          ON a.`Transaction ID` = b.`Transaction ID`
    """
    with pytest.raises(ValueError, match="Ambiguous column"):
        validate_select(sql, schema=SCHEMA, dialect="mysql")


def test_qualified_column_from_two_joined_sources_is_accepted():
    sql = """
        SELECT a.`Sales Ratio`
        FROM transactions AS a
        JOIN transactions AS b
          ON a.`Transaction ID` = b.`Transaction ID`
    """
    assert validate_select(sql, schema=SCHEMA, dialect="mysql") == sql.strip()


def test_cte_repair_preserves_derived_output():
    sql = """
        WITH ratios AS (
            SELECT Sales_Ratio AS ratio FROM transactions
        )
        SELECT r.ratio FROM ratios AS r
    """
    fixed = repair_sql_identifiers(sql, SCHEMA, "mysql")
    assert "`Sales Ratio`" in fixed
    assert "r.ratio" in fixed
    validate_select(fixed, schema=SCHEMA, dialect="mysql")
