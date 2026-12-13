"""Regressions for previously observed failures; no dataset names are fixed in production."""
import pytest

pytest.importorskip("sqlglot")

from agent.sql_identifier_repair import repair_sql_identifiers
from agent.sql_capabilities import (
    unavailable_functions, capability_prompt, validate_sql_capabilities,
)
from security.sql_validator import validate_select
from security.question_coverage import validate_question_coverage


SCHEMA = {
    "tables": {
        "Example Transactions": {"columns": {
            "List Year": {"type": "int"},
            "Sale Amount": {"type": "decimal"},
            "Group Name": {"type": "text"},
            "Ratio": {"type": "decimal"},
        }}
    }
}


def test_mysql_cte_physical_names_with_existing_bind_are_repaired():
    query = """
    WITH year_totals AS (
        SELECT t.List_Year AS calendar_year,
               SUM(t.Sale_Amount) AS total_sales
        FROM `Example Transactions` t
        WHERE t.Group_Name = %s
        GROUP BY t.List_Year
    )
    SELECT calendar_year, total_sales FROM year_totals
    ORDER BY calendar_year
    """
    fixed = repair_sql_identifiers(query, SCHEMA, "mysql", "format")
    assert "`List Year`" in fixed
    assert "`Sale Amount`" in fixed
    assert "`Group Name`" in fixed
    assert fixed.count("%s") == 1
    assert "total_sales" in fixed
    validate_select(fixed, schema=SCHEMA, parameters=["any value"], dialect="mysql")


def test_named_sqlite_bind_and_output_alias_survive():
    query = ('SELECT "Sale_Amount" AS total, "Group_Name" '
             'FROM "Example Transactions" WHERE "Group_Name" = :p0 ORDER BY total')
    fixed = repair_sql_identifiers(query, SCHEMA, "sqlite", "named")
    assert '"Sale Amount"' in fixed
    assert '"Group Name"' in fixed
    assert fixed.count(":p0") == 1
    assert "ORDER BY total" in fixed
    validate_select(fixed, schema=SCHEMA, parameters=["sample"],
                    dialect="sqlite", parameter_style="named")


def test_derived_columns_use_derived_output_names():
    query = """
    WITH groups AS (
      SELECT `Group Name` AS `Display Name`, SUM(`Sale Amount`) AS `Total Sale`
      FROM `Example Transactions` GROUP BY `Group Name`
    )
    SELECT g.Display_Name, g.Total_Sale FROM groups AS g
    """
    fixed = repair_sql_identifiers(query, SCHEMA, "mysql")
    assert "`Display Name`" in fixed
    assert "`Total Sale`" in fixed
    validate_select(fixed, schema=SCHEMA, parameters=[], dialect="mysql")


def test_existing_string_literal_containing_placeholder_not_modified():
    query = "SELECT Sale_Amount FROM `Example Transactions` WHERE `Group Name` = '%s'"
    fixed = repair_sql_identifiers(query, SCHEMA, "mysql")
    assert "`Sale Amount`" in fixed
    assert "'%s'" in fixed


def test_mysql_rejects_unsupported_percentile_before_execution():
    sql = ('SELECT PERCENTILE_CONT(0.25) WITHIN GROUP '
           '(ORDER BY `Sale Amount`) FROM `Example Transactions`')
    with pytest.raises(ValueError, match="PERCENTILE_CONT"):
        validate_sql_capabilities(sql, "mysql")
    assert "ROW_NUMBER" in capability_prompt("mysql")


def test_engines_are_not_conflated():
    assert "PERCENTILE_CONT" not in unavailable_functions("postgresql")
    assert "PERCENTILE_CONT" not in unavailable_functions("mariadb")
    assert "PERCENTILE_CONT" in unavailable_functions("mysql")


def test_ambiguous_identifier_is_not_guessed():
    schema = {"tables": {"t": {"columns": {
        "Unit Cost": {}, "Unit_Cost": {}, "Quantity": {},
    }}}}
    sql = "SELECT UnitCost FROM t"
    assert repair_sql_identifiers(sql, schema, "mysql") == sql
    with pytest.raises(ValueError, match="Unknown column"):
        validate_select(sql, schema=schema, parameters=[])


def test_cross_database_reference_still_blocked():
    with pytest.raises(ValueError, match="Cross-database"):
        validate_select('SELECT * FROM other_db.`Example Transactions`',
                        schema=SCHEMA, parameters=[])


def test_yoy_lag_without_continuity_rejected():
    sql = """
    SELECT `List Year`, SUM(`Sale Amount`) AS current_sales,
           LAG(SUM(`Sale Amount`)) OVER (ORDER BY `List Year`) AS prior_sales
    FROM `Example Transactions` GROUP BY `List Year`
    """
    with pytest.raises(ValueError, match="consecutive"):
        validate_question_coverage("Give year-over-year growth in sales", sql, [], SCHEMA)


def test_yoy_self_join_is_allowed():
    sql = """
    WITH sales AS (
      SELECT `List Year` AS yr, SUM(`Sale Amount`) AS total
      FROM `Example Transactions` GROUP BY `List Year`
    )
    SELECT curr.yr, curr.total, prev.total
    FROM sales curr LEFT JOIN sales prev ON prev.yr = curr.yr - 1
    """
    validate_question_coverage("Show year-over-year sales", sql, [], SCHEMA)
    validate_select(sql, schema=SCHEMA, parameters=[])


def test_mysql_old_server_rejects_window_functions():
    query = "SELECT ROW_NUMBER() OVER (ORDER BY x) AS rank_no FROM t"
    with pytest.raises(ValueError, match="window functions"):
        validate_sql_capabilities(query, "mysql", server_version="5.7.44")
    assert "does not support window" in capability_prompt("mysql", "5.7.44")


def test_mariadb_percentile_guidance_not_confused_with_mysql():
    assert "Do not call these unavailable" not in capability_prompt("mariadb", "10.11.1")
