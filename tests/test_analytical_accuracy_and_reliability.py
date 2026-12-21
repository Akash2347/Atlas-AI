"""Automated Analytical Accuracy & Reliability Tests for Atlas AI.

Clearly separates:
  - SECTION A: Real Connected Datasource (`RealEstateDB`, strictly read-only)
    verification tests (skipped cleanly with reason if MSSQL is unreachable).
  - SECTION B: Supplementary Synthetic Controlled Edge-Case Tests covering
    join-fanout prevention, CTE relationship verification, SQL safety, NULL
    and ratio handling, weighted averages, chart contract fidelity, and
    truncated-sample interpretation honesty.
"""
from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock

import pytest

from agent.dashboard.sql_guard import validate_analytical_sql
from agent.gemini_qwen_pipeline import (
    AtlasPipeline,
    GeminiSQLGenerator,
    RelationshipVerificationError,
    ResultInterpreter,
    SQLExecutor,
    SQLQuery,
    SQLVerifier,
)
from chart_contract import validate_chart


# =============================================================================
# SECTION A — REAL CONNECTED DATASOURCE TESTS (RealEstateDB, strictly read-only)
# =============================================================================

def _try_connect_realestate():
    """Return (conn_id, connector, schema) for RealEstateDB or None if unavailable."""
    try:
        from metadata.schema_inspector import inspect_sql_database
        from web_api.server import DBS
        rows = DBS.list_connections(1)
        target = next(
            (r for r in rows if "realestate" in str(r.get("label") or r.get("database") or "").lower()),
            rows[0] if rows else None,
        )
        if not target:
            return None
        conn_id = str(target["id"])
        connector = DBS.build_connector(1, conn_id)
        if not connector.test_connection():
            return None
        raw = inspect_sql_database(connector)
        schema = {
            "tables": raw.get("tables") or {},
            "relationships": raw.get("relationships") or [],
            "dialect": raw.get("dialect") or "mssql",
        }
        return conn_id, connector, schema
    except Exception:
        return None


@pytest.fixture(scope="module")
def realestate_env():
    env = _try_connect_realestate()
    if env is None:
        pytest.skip("Real connected datasource (RealEstateDB / MSSQL) is unreachable in this environment")
    return env


def test_real_datasource_cte_antifanout_sql_verifies_and_executes_without_double_counting(realestate_env):
    """RealEstateDB (read-only): CTE pre-aggregated 1:N join passes SQLVerifier,
    passes validate_analytical_sql, and matches exact independent ground truth."""
    conn_id, connector, src_schema = realestate_env
    full_schema = {"sql": {"databases": {conn_id: src_schema}}}

    # 1. Textbook anti-fanout CTE SQL joining booking (1) and booking_charge (N) by project_id
    cte_sql = (
        "WITH project_sales AS ("
        "  SELECT b.project_id, SUM(b.total_sale_value) AS total_sale_value "
        "  FROM booking b GROUP BY b.project_id"
        "), project_charges AS ("
        "  SELECT b.project_id, SUM(bc.amount) AS total_charges "
        "  FROM booking_charge bc JOIN booking b ON bc.booking_id = b.booking_id "
        "  GROUP BY b.project_id"
        ") "
        "SELECT TOP 5 p.project_name, ps.total_sale_value, pc.total_charges "
        "FROM project p "
        "JOIN project_sales ps ON p.project_id = ps.project_id "
        "JOIN project_charges pc ON p.project_id = pc.project_id "
        "ORDER BY ps.total_sale_value DESC"
    )
    verifier = SQLVerifier()
    verification = verifier.verify(SQLQuery(sql=cte_sql, parameters=[], database_id=conn_id), full_schema)
    assert verification.dialect == "mssql"

    check = validate_analytical_sql(verification.sql, verification.schema, verification.dialect, strict_fanout=True)
    assert check.passed, f"Valid anti-fanout CTE should pass sql_guard: {check.errors}"

    result = SQLExecutor(connector).execute(
        SQLQuery(sql=verification.sql, parameters=[], database_id=conn_id),
        schema=verification.schema,
    )
    assert len(result["rows"]) == 5
    top = result["rows"][0]
    assert top["project_name"] == "The Aurelian"
    # Verify no fanout multiplication: total_sale_value must NOT be inflated by ~6x booking_charge rows
    assert float(top["total_sale_value"]) == pytest.approx(104653593600.0, rel=1e-4)
    assert float(top["total_charges"]) == pytest.approx(104653593600.0, rel=1e-4)


def test_real_datasource_naive_fanout_and_chasm_trap_rejected(realestate_env):
    """RealEstateDB (read-only): Naive 1:N fanout and 2-child chasm trap are deterministically rejected."""
    conn_id, _connector, src_schema = realestate_env
    full_schema = {"sql": {"databases": {conn_id: src_schema}}}

    # Naive 1:N fanout: SUM(b.total_sale_value) while joining booking -> booking_charge directly
    naive_fanout = (
        "SELECT p.project_name, SUM(b.total_sale_value) AS inflated_sales, SUM(bc.amount) AS charges "
        "FROM project p "
        "JOIN booking b ON p.project_id = b.project_id "
        "JOIN booking_charge bc ON b.booking_id = bc.booking_id "
        "GROUP BY p.project_name"
    )
    verification = SQLVerifier().verify(SQLQuery(sql=naive_fanout, parameters=[], database_id=conn_id), full_schema)
    check = validate_analytical_sql(verification.sql, verification.schema, verification.dialect, strict_fanout=True)
    assert not check.passed
    assert any("double counting" in e.lower() or "fanout" in e.lower() for e in check.errors)

    # Chasm trap: booking joined to both booking_charge and receipt in one SELECT
    chasm = (
        "SELECT b.project_id, SUM(bc.amount) AS charges, SUM(r.amount) AS receipts "
        "FROM booking b "
        "JOIN booking_charge bc ON b.booking_id = bc.booking_id "
        "JOIN receipt r ON b.booking_id = r.booking_id "
        "GROUP BY b.project_id"
    )
    v2 = SQLVerifier().verify(SQLQuery(sql=chasm, parameters=[], database_id=conn_id), full_schema)
    check2 = validate_analytical_sql(v2.sql, v2.schema, v2.dialect, strict_fanout=True)
    assert not check2.passed
    assert any("chasm trap" in e.lower() for e in check2.errors)


def test_real_datasource_3hop_cte_city_sales_vs_receipts_verifies(realestate_env):
    """RealEstateDB (read-only): 3-hop CTE join (city -> project -> booking + receipt) verifies cleanly."""
    conn_id, _connector, src_schema = realestate_env
    full_schema = {"sql": {"databases": {conn_id: src_schema}}}

    sql = (
        "WITH city_sales AS ("
        "  SELECT c.city_id, c.city_name, SUM(b.total_sale_value) AS total_sales "
        "  FROM city c "
        "  JOIN project p ON c.city_id = p.city_id "
        "  JOIN booking b ON p.project_id = b.project_id "
        "  GROUP BY c.city_id, c.city_name"
        "), city_receipts AS ("
        "  SELECT c.city_id, SUM(r.amount) AS total_receipts "
        "  FROM city c "
        "  JOIN project p ON c.city_id = p.city_id "
        "  JOIN booking b ON p.project_id = b.project_id "
        "  JOIN receipt r ON b.booking_id = r.booking_id "
        "  GROUP BY c.city_id"
        ") "
        "SELECT TOP 5 cs.city_name, cs.total_sales, cr.total_receipts "
        "FROM city_sales cs "
        "LEFT JOIN city_receipts cr ON cs.city_id = cr.city_id "
        "ORDER BY cs.total_sales DESC"
    )
    verification = SQLVerifier().verify(SQLQuery(sql=sql, parameters=[], database_id=conn_id), full_schema)
    check = validate_analytical_sql(verification.sql, verification.schema, verification.dialect, strict_fanout=True)
    assert check.passed, f"Valid 3-hop CTE join should pass: {check.errors}"


def test_real_datasource_q7_cleared_vs_bounced_receipts_reconciliation(realestate_env):
    """RealEstateDB (read-only): Reconciles Q7 Gurugram receipt totals across Cleared vs Bounced
    and confirms Bounced receipts have zero allocations (not collected)."""
    _conn_id, connector, _src_schema = realestate_env
    row = connector.execute_select(
        "SELECT "
        "  SUM(r.amount) AS all_statuses, "
        "  SUM(CASE WHEN r.receipt_status = 'Cleared' THEN r.amount ELSE 0 END) AS cleared_only, "
        "  SUM(CASE WHEN r.receipt_status = 'Bounced' THEN r.amount ELSE 0 END) AS bounced_only "
        "FROM receipt r "
        "JOIN booking b ON b.booking_id = r.booking_id "
        "JOIN project p ON p.project_id = b.project_id "
        "JOIN city c ON c.city_id = p.city_id "
        "WHERE c.city_name = 'Gurugram'",
        params=[],
    )["rows"][0]
    all_amt = float(row["all_statuses"])
    cleared_amt = float(row["cleared_only"])
    bounced_amt = float(row["bounced_only"])
    assert cleared_amt + bounced_amt == pytest.approx(all_amt, abs=0.01)
    assert cleared_amt == pytest.approx(240112027635.87, abs=0.01)
    assert bounced_amt == pytest.approx(802948128.98, abs=0.01)

    bounced_alloc = connector.execute_select(
        "SELECT COUNT(ra.allocation_id) AS alloc_cnt "
        "FROM receipt r LEFT JOIN receipt_allocation ra ON ra.receipt_id = r.receipt_id "
        "WHERE r.receipt_status = 'Bounced'",
        params=[],
    )["rows"][0]
    assert int(bounced_alloc["alloc_cnt"]) == 0


# =============================================================================
# SECTION B — SUPPLEMENTARY SYNTHETIC CONTROLLED EDGE-CASE TESTS
# =============================================================================

SYNTHETIC_SCHEMA = {
    "dialect": "sqlite",
    "tables": {
        "projects": {
            "name": "projects",
            "primary_key": ["project_id"],
            "columns": {
                "project_id": {"type": "INTEGER"},
                "project_name": {"type": "TEXT"},
                "notes": {"type": "TEXT"},
            },
        },
        "orders": {
            "name": "orders",
            "primary_key": ["order_id"],
            "columns": {
                "order_id": {"type": "INTEGER"},
                "project_id": {"type": "INTEGER"},
                "amount": {"type": "REAL"},
                "weight": {"type": "REAL"},
                "status": {"type": "TEXT"},
            },
        },
        "payments": {
            "name": "payments",
            "primary_key": ["payment_id"],
            "columns": {
                "payment_id": {"type": "INTEGER"},
                "order_id": {"type": "INTEGER"},
                "paid_amount": {"type": "REAL"},
            },
        },
    },
    "relationships": [
        {
            "from_table": "orders",
            "from_columns": ["project_id"],
            "to_table": "projects",
            "to_columns": ["project_id"],
            "verified": True,
        },
        {
            "from_table": "payments",
            "from_columns": ["order_id"],
            "to_table": "orders",
            "to_columns": ["order_id"],
            "verified": True,
        },
    ],
}


def test_synthetic_cte_join_on_verified_key_allowed_but_non_key_rejected():
    """Synthetic: CTE-to-CTE join on verified PK/FK key is allowed; joining on non-key column is rejected."""
    full_schema = {"sql": {"databases": {"syn": SYNTHETIC_SCHEMA}}}
    verifier = SQLVerifier()

    valid_cte = (
        "WITH o_agg AS (SELECT project_id, SUM(amount) AS total_amt FROM orders GROUP BY project_id), "
        "p_agg AS (SELECT o.project_id, SUM(p.paid_amount) AS total_paid "
        "          FROM payments p JOIN orders o ON p.order_id = o.order_id GROUP BY o.project_id) "
        "SELECT o_agg.project_id, o_agg.total_amt, p_agg.total_paid "
        "FROM o_agg JOIN p_agg ON o_agg.project_id = p_agg.project_id"
    )
    v = verifier.verify(SQLQuery(sql=valid_cte, parameters=[], database_id="syn"), full_schema)
    assert v.dialect == "sqlite"

    # Joining two CTEs on a non-key column (`status`) must still be rejected
    bad_non_key_cte = (
        "WITH o_agg AS (SELECT status, SUM(amount) AS total_amt FROM orders GROUP BY status), "
        "p_agg AS (SELECT o.status, SUM(p.paid_amount) AS total_paid "
        "          FROM payments p JOIN orders o ON p.order_id = o.order_id GROUP BY o.status) "
        "SELECT o_agg.status, o_agg.total_amt, p_agg.total_paid "
        "FROM o_agg JOIN p_agg ON o_agg.status = p_agg.status"
    )
    with pytest.raises(RelationshipVerificationError):
        verifier.verify(SQLQuery(sql=bad_non_key_cte, parameters=[], database_id="syn"), full_schema)


def test_synthetic_unsafe_sql_operations_blocked():
    """Synthetic: Non-read-only SQL statements are blocked by SQLVerifier."""
    full_schema = {"sql": {"databases": {"syn": SYNTHETIC_SCHEMA}}}
    verifier = SQLVerifier()
    for bad_sql in [
        "DELETE FROM orders WHERE order_id = 1",
        "DROP TABLE orders",
        "UPDATE orders SET amount = 0",
        "INSERT INTO orders (order_id, amount) VALUES (99, 10)",
    ]:
        with pytest.raises(Exception):
            verifier.verify(SQLQuery(sql=bad_sql, parameters=[], database_id="syn"), full_schema)


def test_synthetic_sql_generator_prompt_always_includes_analytical_accuracy_rules():
    """Synthetic: GeminiSQLGenerator includes anti-fanout, NULLIF, weighted avg, and no-unrequested-filter
    instructions even when extra_context is None (standard chat path)."""
    captured = {}

    class StubProvider:
        def generate_json(self, system: str, user: str) -> dict:
            captured["system"] = system
            return {"source_id": "syn", "sql": "SELECT COUNT(*) AS n FROM orders", "parameters": []}

    gen = GeminiSQLGenerator(provider=StubProvider())
    gen.generate("Total order amount by project", {"sql": {"databases": {"syn": SYNTHETIC_SCHEMA}}}, extra_context=None)
    sys_prompt = captured["system"]
    assert "pre-aggregating 1:N child tables in separate CTEs" in sys_prompt
    assert "NULLIF(..., 0)" in sys_prompt
    assert "weighted averages" in sys_prompt
    assert "unrequested status or business filters" in sys_prompt
    assert "half-open date ranges" in sys_prompt


def test_synthetic_chart_contract_suppresses_scalar_rejects_negative_pie_and_preserves_multiseries():
    """Synthetic: validate_chart rejects decorative 1-row charts, negative/oversized pies,
    preserves multi-series arrays, and uses line fallback for temporal dimensions."""
    # 1. Single-row scalar result -> NEVER scatter/line/bar
    spec, err = validate_chart(
        {"recommended": True, "chart_type": "scatter", "x_axis": "total_a", "y_axis": "total_b"},
        [{"total_a": 100, "total_b": 200}],
        ["total_a", "total_b"],
    )
    assert err is None
    assert spec == {"recommended": False}

    # 2. Pie chart with negative values -> falls back to bar
    spec_neg, _ = validate_chart(
        {"recommended": True, "chart_type": "pie", "category_field": "dept", "value_field": "net_profit"},
        [{"dept": "A", "net_profit": 500}, {"dept": "B", "net_profit": -120}],
        ["dept", "net_profit"],
    )
    assert spec_neg["recommended"] is True
    assert spec_neg["chart_type"] == "bar"

    # 3. Pie chart with >12 categories -> falls back to horizontal_bar
    many_rows = [{"dept": f"D{i}", "rev": i * 10} for i in range(1, 16)]
    spec_many, _ = validate_chart(
        {"recommended": True, "chart_type": "doughnut", "category_field": "dept", "value_field": "rev"},
        many_rows,
        ["dept", "rev"],
    )
    assert spec_many["recommended"] is True
    assert spec_many["chart_type"] == "horizontal_bar"

    # 4. Multi-series chart without value_field preserves all series
    spec_ms, _ = validate_chart(
        {"recommended": True, "chart_type": "grouped_bar", "category_field": "project", "series": ["sales", "receipts"]},
        [{"project": "P1", "sales": 100, "receipts": 80}, {"project": "P2", "sales": 200, "receipts": 150}],
        ["project", "sales", "receipts"],
    )
    assert spec_ms["recommended"] is True
    assert spec_ms["chart_type"] == "grouped_bar"
    assert spec_ms["series"] == ["sales", "receipts"]
    assert spec_ms["value_field"] == "sales"

    # 5. Temporal fallback prefers line chart
    spec_time, _ = validate_chart(
        {"recommended": True, "chart_type": "unsupported_type", "category_field": "month_start", "value_field": "rev"},
        [
            {"month_start": "2024-01-01", "rev": 100},
            {"month_start": "2024-02-01", "rev": 120},
            {"month_start": "2024-03-01", "rev": 140},
        ],
        ["month_start", "rev"],
    )
    assert spec_time["recommended"] is True
    assert spec_time["chart_type"] == "line"


def test_synthetic_result_interpreter_flags_sampled_results_honestly():
    """Synthetic: ResultInterpreter injects sample-honesty instruction and metadata when total_row_count > sample."""
    captured = {}

    class StubQwen:
        model = "qwen-stub"

        def generate_json(self, system: str, user: str) -> dict:
            captured["system"] = system
            captured["user"] = json.loads(user)
            return {
                "answer": "Based on the sampled 2 of 500 rows, Project A has 100 sales.",
                "description": "This summary reflects a partial sample of 2 rows out of 500 total rows.",
                "visualization": {"recommended": False},
                "follow_up_suggestions": [],
            }

    interp = ResultInterpreter(qwen=StubQwen())
    result = {
        "columns": ["project", "sales_count"],
        "rows": [{"project": "Project A", "sales_count": 100}, {"project": "Project B", "sales_count": 80}],
        "row_count": 2,
        "total_row_count": 500,
        "truncated": True,
    }
    interp.interpret("Show sales count by project", SQLQuery(sql="SELECT project, sales_count FROM t", parameters=[], database_id="syn"), result)
    assert captured["user"]["is_sampled"] is True
    assert captured["user"]["sampled_row_count"] == 2
    assert captured["user"]["total_result_rows"] == 500
    assert "partial sample" in captured["system"].lower()


def test_synthetic_pipeline_repairs_fanout_sql_in_chat_run(tmp_path):
    """Synthetic: AtlasPipeline.run() rejects naive 1:N fanout SQL via validate_analytical_sql
    and automatically triggers repair to a pre-aggregated CTE query."""
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from metadata.schema_inspector import inspect_sql_database

    db_path = tmp_path / "fanout_repair.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE projects (project_id INTEGER PRIMARY KEY, project_name TEXT, notes TEXT)")
    conn.execute(
        "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, project_id INTEGER REFERENCES projects(project_id), "
        "amount REAL, weight REAL, status TEXT)"
    )
    conn.execute(
        "CREATE TABLE payments (payment_id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(order_id), paid_amount REAL)"
    )
    conn.execute("INSERT INTO projects VALUES (1, 'Alpha', '')")
    conn.execute("INSERT INTO orders VALUES (10, 1, 1000.0, 2.0, 'Active')")
    # 3 payments for the SAME order -> naive join would triple-count order amount (3000 instead of 1000)!
    conn.executemany("INSERT INTO payments VALUES (?, 10, ?)", [(1, 200.0), (2, 300.0), (3, 500.0)])
    conn.commit()
    conn.close()

    connector = SQLAlchemyConnector("", None, "", "", database=str(db_path), connection_id="syn", dialect="sqlite")
    live_schema = inspect_sql_database(connector)
    attempts_seen = []

    class _FanoutThenFixedProvider:
        def generate_json(self, system: str, user: str) -> dict:
            payload = json.loads(user)
            attempts_seen.append(payload.get("repair_context"))
            if len(attempts_seen) == 1:
                # Attempt 1: naive 1:N join that would triple-count orders.amount!
                return {
                    "source_id": "syn",
                    "sql": (
                        "SELECT pr.project_name, SUM(o.amount) AS total_amount, SUM(p.paid_amount) AS total_paid "
                        "FROM projects pr "
                        "JOIN orders o ON pr.project_id = o.project_id "
                        "JOIN payments p ON o.order_id = p.order_id "
                        "GROUP BY pr.project_name"
                    ),
                    "parameters": [],
                }
            # Attempt 2: repaired CTE pre-aggregated query!
            return {
                "source_id": "syn",
                "sql": (
                    "WITH o_agg AS (SELECT project_id, SUM(amount) AS total_amount FROM orders GROUP BY project_id), "
                    "p_agg AS (SELECT o.project_id, SUM(p.paid_amount) AS total_paid "
                    "          FROM payments p JOIN orders o ON p.order_id = o.order_id GROUP BY o.project_id) "
                    "SELECT pr.project_name, o_agg.total_amount, p_agg.total_paid "
                    "FROM projects pr "
                    "JOIN o_agg ON pr.project_id = o_agg.project_id "
                    "JOIN p_agg ON pr.project_id = p_agg.project_id"
                ),
                "parameters": [],
            }

    stub_qwen = MagicMock()
    stub_qwen.model = "qwen-stub"
    stub_qwen.generate_json.return_value = {
        "answer": "Alpha has total order amount 1,000 and total paid amount 1,000.",
        "description": "Pre-aggregated CTE prevented 1:N join double-counting.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }
    pipeline = AtlasPipeline(
        sql_connectors={"syn": connector},
        excel_sources={},
        gemini=_FanoutThenFixedProvider(),
        qwen=stub_qwen,
    )
    try:
        _resp, payload, _timing = pipeline.run(
            "Show each project's total order amount and total paid amount",
            schema={"sql": {"databases": {"syn": live_schema}}, "sql_generation_schema": {"sql": {"databases": {"syn": live_schema}}}},
        )
        assert len(attempts_seen) == 2, "Naive 1:N fanout attempt must be rejected and repaired"
        assert attempts_seen[1]["error_category"] == "analytical_correctness_error"
        assert payload["rows"][0]["total_amount"] == pytest.approx(1000.0)
        assert payload["rows"][0]["total_paid"] == pytest.approx(1000.0)
    finally:
        connector.close()
