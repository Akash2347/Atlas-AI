"""Regression tests for multi-table join verification, scalar-CTE comparisons, and SQL repair guidance."""
from __future__ import annotations

import pytest

from agent.gemini_qwen_pipeline import (
    RelationshipVerificationError,
    SQLVerifier,
    _classify_sql_failure,
)


def _real_estate_source_schema() -> dict:
    return {
        "dialect": "mssql",
        "tables": {
            "project": {
                "columns": {
                    "project_id": {"type": "INT", "primary_key": True},
                    "project_name": {"type": "NVARCHAR(200)"},
                }
            },
            "booking": {
                "columns": {
                    "booking_id": {"type": "INT", "primary_key": True},
                    "booking_no": {"type": "NVARCHAR(50)"},
                    "project_id": {"type": "INT"},
                    "total_sale_value": {"type": "DECIMAL(18,2)"},
                }
            },
            "project_budget": {
                "columns": {
                    "budget_id": {"type": "INT", "primary_key": True},
                    "project_id": {"type": "INT"},
                    "total_estimated_cost": {"type": "DECIMAL(18,2)"},
                }
            },
        },
        "relationships": [
            {
                "from_table": "booking",
                "from_columns": ["project_id"],
                "to_table": "project",
                "to_columns": ["project_id"],
                "verified": True,
            },
            {
                "from_table": "project_budget",
                "from_columns": ["project_id"],
                "to_table": "project",
                "to_columns": ["project_id"],
                "verified": True,
            },
        ],
    }


def test_greenwood_enclave_comparison_cross_join_with_scalar_cte_is_verified():
    """Reproduces: Compare Greenwood Enclave's total sales with other booking nos."""
    schema = _real_estate_source_schema()
    sql = """
    WITH greenwood_sales AS (
        SELECT SUM(b.total_sale_value) AS greenwood_total_sales
        FROM booking b
        INNER JOIN project p ON p.project_id = b.project_id
        WHERE p.project_name = :p0
    ),
    other_bookings AS (
        SELECT b.booking_no, SUM(b.total_sale_value) AS booking_sales
        FROM booking b
        INNER JOIN project p ON p.project_id = b.project_id
        WHERE p.project_name <> :p1
        GROUP BY b.booking_no
    )
    SELECT o.booking_no, o.booking_sales, g.greenwood_total_sales,
           o.booking_sales - g.greenwood_total_sales AS diff_vs_greenwood
    FROM other_bookings o
    CROSS JOIN greenwood_sales g
    """
    SQLVerifier._verify_relationships(sql, schema, dialect="tsql")

    # Also allow reversed order (scalar CTE on left) and ON 1=1 comparison join
    sql_on_true = sql.replace("CROSS JOIN greenwood_sales g", "INNER JOIN greenwood_sales g ON 1 = 1")
    SQLVerifier._verify_relationships(sql_on_true, schema, dialect="tsql")


def test_raw_cross_join_between_physical_tables_is_still_strictly_rejected():
    schema = _real_estate_source_schema()
    sql = "SELECT b.booking_no, p.project_name FROM booking b CROSS JOIN project p"
    with pytest.raises(RelationshipVerificationError, match="missing an ON condition"):
        SQLVerifier._verify_relationships(sql, schema, dialect="tsql")


def test_cross_join_between_two_non_scalar_ctes_is_still_strictly_rejected():
    schema = _real_estate_source_schema()
    sql = """
    WITH bookings_cte AS (
        SELECT project_id, SUM(total_sale_value) AS sales
        FROM booking
        GROUP BY project_id
    ),
    budgets_cte AS (
        SELECT project_id, SUM(total_estimated_cost) AS cost
        FROM project_budget
        GROUP BY project_id
    )
    SELECT b.project_id, b.sales, bu.cost
    FROM bookings_cte b
    CROSS JOIN budgets_cte bu
    """
    with pytest.raises(RelationshipVerificationError, match="missing an ON condition"):
        SQLVerifier._verify_relationships(sql, schema, dialect="tsql")


def test_unverified_join_inside_scalar_cte_is_still_strictly_rejected():
    schema = _real_estate_source_schema()
    sql = """
    WITH bad_scalar AS (
        SELECT SUM(b.total_sale_value) AS total_sales
        FROM booking b
        INNER JOIN project p ON b.booking_no = p.project_name
    ),
    other_bookings AS (
        SELECT b.booking_no, b.total_sale_value
        FROM booking b
    )
    SELECT o.booking_no, o.total_sale_value, s.total_sales
    FROM other_bookings o
    CROSS JOIN bad_scalar s
    """
    with pytest.raises(RelationshipVerificationError):
        SQLVerifier._verify_relationships(sql, schema, dialect="tsql")


def test_multi_hop_verified_join_succeeds():
    schema = _real_estate_source_schema()
    sql = """
    SELECT p.project_name, SUM(b.total_sale_value) AS sales, pb.total_estimated_cost
    FROM booking b
    INNER JOIN project p ON p.project_id = b.project_id
    INNER JOIN project_budget pb ON pb.project_id = p.project_id
    GROUP BY p.project_name, pb.total_estimated_cost
    """
    SQLVerifier._verify_relationships(sql, schema, dialect="tsql")


def test_missing_on_condition_repair_instruction_is_actionable():
    schema = _real_estate_source_schema()
    exc = RelationshipVerificationError(
        "A join is missing an ON condition backed by verified relationship metadata",
        category="unverified_join",
        joined_tables=("booking", "project"),
        verified_relationships=schema["relationships"],
    )
    diag = _classify_sql_failure(exc, "SELECT * FROM booking CROSS JOIN project", schema)
    assert diag["error_category"] == "relationship_verification_error"
    assert "CROSS JOIN" in diag["repair_instruction"]
    assert "Do NOT return `previous_sql` unchanged" in diag["repair_instruction"]
    assert len(diag["verified_relationships"]) == 2
