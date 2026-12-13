"""Tests for analytical SQL correctness: join fanout, chasm traps, double counting, grouping grain, NULL division."""
from __future__ import annotations

from agent.dashboard.sql_guard import validate_analytical_sql, validate_execution_sanity


def _multi_table_schema():
    return {
        "dialect": "sqlite",
        "tables": {
            "projects": {
                "columns": {
                    "project_id": {"type": "INTEGER", "pk": True},
                    "project_name": {"type": "TEXT", "pk": False},
                    "budget": {"type": "REAL", "pk": False},
                }
            },
            "invoices": {
                "columns": {
                    "invoice_id": {"type": "INTEGER", "pk": True},
                    "project_id": {"type": "INTEGER", "pk": False},
                    "billed_amount": {"type": "REAL", "pk": False},
                    "invoice_date": {"type": "DATE", "pk": False},
                }
            },
            "expenses": {
                "columns": {
                    "expense_id": {"type": "INTEGER", "pk": True},
                    "project_id": {"type": "INTEGER", "pk": False},
                    "expense_amount": {"type": "REAL", "pk": False},
                }
            },
        },
        "relationships": [
            {
                "from_table": "invoices",
                "from_columns": ["project_id"],
                "to_table": "projects",
                "to_columns": ["project_id"],
                "verified": True,
            },
            {
                "from_table": "expenses",
                "from_columns": ["project_id"],
                "to_table": "projects",
                "to_columns": ["project_id"],
                "verified": True,
            },
        ],
    }


def test_valid_many_to_one_aggregation_passes():
    schema = _multi_table_schema()
    sql = (
        "SELECT p.project_name, SUM(i.billed_amount) AS total_billed "
        "FROM invoices AS i "
        "JOIN projects AS p ON i.project_id = p.project_id "
        "GROUP BY p.project_name"
    )
    res = validate_analytical_sql(sql, schema, "sqlite")
    assert res.passed is True
    assert not res.errors


def test_parent_measure_double_counting_across_1_to_n_join_is_blocked():
    schema = _multi_table_schema()
    # SUM(p.budget) while joined directly to 1:N invoices multiplies budget per invoice!
    sql = (
        "SELECT p.project_name, SUM(p.budget) AS total_budget, SUM(i.billed_amount) AS total_billed "
        "FROM projects AS p "
        "JOIN invoices AS i ON p.project_id = i.project_id "
        "GROUP BY p.project_name"
    )
    res = validate_analytical_sql(sql, schema, "sqlite")
    assert res.passed is False
    assert any("double counting" in e.lower() or "fanout" in e.lower() for e in res.errors)
    assert res.repair_instructions


def test_chasm_trap_joining_two_child_tables_is_blocked():
    schema = _multi_table_schema()
    sql = (
        "SELECT p.project_name, SUM(i.billed_amount) AS billed, SUM(e.expense_amount) AS spent "
        "FROM projects AS p "
        "JOIN invoices AS i ON p.project_id = i.project_id "
        "JOIN expenses AS e ON p.project_id = e.project_id "
        "GROUP BY p.project_name"
    )
    res = validate_analytical_sql(sql, schema, "sqlite")
    assert res.passed is False
    assert any("chasm trap" in e.lower() for e in res.errors)


def test_cte_pre_aggregated_chasm_resolution_passes():
    schema = _multi_table_schema()
    sql = (
        "WITH inv AS (SELECT project_id, SUM(billed_amount) AS billed FROM invoices GROUP BY project_id), "
        "exp_agg AS (SELECT project_id, SUM(expense_amount) AS spent FROM expenses GROUP BY project_id) "
        "SELECT p.project_name, COALESCE(inv.billed, 0) AS billed, COALESCE(exp_agg.spent, 0) AS spent "
        "FROM projects AS p "
        "LEFT JOIN inv ON p.project_id = inv.project_id "
        "LEFT JOIN exp_agg ON p.project_id = exp_agg.project_id"
    )
    res = validate_analytical_sql(sql, schema, "sqlite")
    assert res.passed is True


def test_grouping_grain_mismatch_is_caught():
    schema = _multi_table_schema()
    sql = (
        "SELECT p.project_name, i.invoice_date, SUM(i.billed_amount) AS billed "
        "FROM invoices AS i "
        "JOIN projects AS p ON i.project_id = p.project_id "
        "GROUP BY p.project_name"
    )
    res = validate_analytical_sql(sql, schema, "sqlite")
    assert res.passed is False
    assert any("grouping grain" in e.lower() for e in res.errors)


def test_unguarded_division_emits_warning_and_nullif_clears_it():
    schema = _multi_table_schema()
    unsafe_sql = "SELECT SUM(billed_amount) / COUNT(invoice_id) AS avg_inv FROM invoices"
    res1 = validate_analytical_sql(unsafe_sql, schema, "sqlite")
    assert res1.passed is True
    assert any("nullif" in w.lower() for w in res1.warnings)

    safe_sql = "SELECT SUM(billed_amount) / NULLIF(COUNT(invoice_id), 0) AS avg_inv FROM invoices"
    res2 = validate_analytical_sql(safe_sql, schema, "sqlite")
    assert res2.passed is True
    assert not any("nullif" in w.lower() for w in res2.warnings)


def test_post_execution_sanity_detects_duplicates_and_non_finite():
    issues = validate_execution_sanity(
        [{"region": "North", "val": 10}, {"region": "North", "val": 20}],
        ["region", "val"],
        widget_type="chart",
        category_field="region",
    )
    assert any("duplicate category" in i.lower() for i in issues)

    issues_inf = validate_execution_sanity(
        [{"region": "North", "val": float("inf")}],
        ["region", "val"],
        widget_type="chart",
    )
    assert any("non-finite" in i.lower() for i in issues_inf)
