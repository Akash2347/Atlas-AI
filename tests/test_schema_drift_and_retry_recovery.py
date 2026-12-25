"""Regression tests for SchemaChangedError recovery, false-positive drift prevention,
exact authorized repair identifiers, targeted retry expansion, and RBAC preservation
across MSSQL and SQLite dialects.
"""
from __future__ import annotations

import copy
import json
import sqlite3
import unittest
from typing import Any

from agent.gemini_qwen_pipeline import AtlasPipeline, _classify_sql_failure
from agent.schema_selector import MODE_FILTERED
from execution.sql_executor import SQLExecutor, SchemaChangedError, _detect_physical_drift
from agent.schemas import SQLQuery
from metadata.schema_engine import project_schema_for_restrictions


def _make_mssql_30_table_schema(
    *,
    booking_table: str = "bookings",
    extra_booking_col: bool = False,
    drop_legacy_fee: bool = False,
    enriched: bool = True,
) -> dict[str, Any]:
    """Build a realistic 30-table MSSQL schema (matching the reported 6-of-30 scenario)."""
    booking_cols: dict[str, Any] = {
        "booking_id": {"type": "INT", "pk": True, "nullable": False},
        "customer_id": {"type": "INT", "nullable": False},
        "booking_date": {"type": "DATE", "nullable": False},
        "amount": {"type": "DECIMAL(18,2)", "nullable": False},
        "cost_amount": {"type": "DECIMAL(18,2)", "nullable": False},
    }
    if not drop_legacy_fee:
        booking_cols["legacy_fee"] = {"type": "DECIMAL(18,2)", "nullable": True}
    if extra_booking_col:
        booking_cols["channel"] = {"type": "NVARCHAR(50)", "nullable": True}

    tables: dict[str, Any] = {
        booking_table: {
            "description": "Customer bookings and transaction revenue" if enriched else "",
            "primary_key": ["booking_id"],
            "unique_constraints": [{"column_names": ["booking_id"], "is_filtered": False}],
            "columns": booking_cols,
        },
        "customers": {
            "description": "Customer master accounts" if enriched else "",
            "primary_key": ["customer_id"],
            "unique_constraints": [],
            "columns": {
                "customer_id": {"type": "INT", "pk": True, "nullable": False},
                "customer_name": {"type": "NVARCHAR(200)", "nullable": False},
                "region_id": {"type": "INT", "nullable": False},
                "tax_id": {"type": "NVARCHAR(50)", "nullable": True},
            },
        },
        "regions": {
            "description": "Sales regions" if enriched else "",
            "primary_key": ["region_id"],
            "unique_constraints": [],
            "columns": {
                "region_id": {"type": "INT", "pk": True, "nullable": False},
                "region_name": {"type": "NVARCHAR(100)", "nullable": False},
            },
        },
        "hr_payroll": {
            "description": "Restricted payroll records" if enriched else "",
            "primary_key": ["payroll_id"],
            "unique_constraints": [],
            "columns": {
                "payroll_id": {"type": "INT", "pk": True, "nullable": False},
                "employee_code": {"type": "NVARCHAR(50)", "nullable": False},
                "base_salary": {"type": "DECIMAL(18,2)", "nullable": False},
            },
        },
    }
    # Add 26 additional domain tables to reach 30 tables
    for i in range(1, 27):
        tname = f"ops_module_{i:02d}"
        tables[tname] = {
            "description": f"Operational module {i}" if enriched else "",
            "primary_key": [f"mod_{i}_id"],
            "unique_constraints": [],
            "columns": {
                f"mod_{i}_id": {"type": "INT", "pk": True, "nullable": False},
                f"metric_{i}": {"type": "INT", "nullable": True},
                "updated_at": {"type": "DATETIME", "nullable": True},
            },
        }

    relationships = [
        {
            "from_table": booking_table,
            "from_columns": ["customer_id"],
            "to_table": "customers",
            "to_columns": ["customer_id"],
            **({"cardinality": "N:1", "verified": True} if enriched else {}),
        },
        {
            "from_table": "customers",
            "from_columns": ["region_id"],
            "to_table": "regions",
            "to_columns": ["region_id"],
            **({"cardinality": "N:1", "verified": True} if enriched else {}),
        },
    ]
    return {
        "dialect": "mssql",
        "parameter_style": "named",
        "database_id": "mssql_prod",
        "database_name": "BookingDB",
        "label": "BookingDB",
        "tables": tables,
        "relationships": relationships,
    }


class _MockMSSQLConnector:
    """In-memory MSSQL-dialect connector backed by live mutable metadata and deterministic rows."""

    def __init__(self, live_meta: dict[str, Any], rows_by_hint: dict[str, list[dict[str, Any]]] | None = None):
        self.dialect = "mssql"
        self.parameter_style = "named"
        self.connection_id = "mssql_prod"
        self.database_name = "BookingDB"
        self.label = "BookingDB"
        self.host = "mssql.internal"
        self.port = 1433
        self.username = "atlas_ro"
        self._config_generation = 1
        self.live_meta = copy.deepcopy(live_meta)
        self.rows_by_hint = rows_by_hint or {}
        self.reflect_calls = 0

    def get_schema_metadata(self) -> dict[str, Any]:
        self.reflect_calls += 1
        return copy.deepcopy(self.live_meta)

    def execute_select(self, sql: str, params=None, *, max_rows=None, fetch_size=None):
        rows = [{"total_amount": 4200.0}]
        for hint, candidate in self.rows_by_hint.items():
            if hint.casefold() in sql.casefold():
                rows = candidate
                break
        cols = list(rows[0].keys()) if rows else []
        return {"columns": cols, "rows": rows, "row_count": len(rows)}


class _LiveSQLiteConnector:
    """Real SQLite connector supporting live DDL changes (rename, add/drop column)."""

    def __init__(self, conn: sqlite3.Connection, connection_id: str = "sqlite_live"):
        self.conn = conn
        self.dialect = "sqlite"
        self.parameter_style = "named"
        self.connection_id = connection_id
        self.database_name = connection_id
        self.label = connection_id
        self.host = ""
        self.port = 0
        self.username = ""
        self._config_generation = 1

    def get_schema_metadata(self) -> dict[str, Any]:
        cur = self.conn.cursor()
        tables: dict[str, Any] = {}
        tbl_rows = cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for (tname,) in tbl_rows:
            cols = {}
            pks = []
            for cid, cname, ctype, notnull, _dflt, pk in cur.execute(f'PRAGMA table_info("{tname}")').fetchall():
                is_pk = bool(pk)
                if is_pk:
                    pks.append(cname)
                cols[cname] = {"type": str(ctype or "TEXT"), "pk": is_pk, "nullable": not bool(notnull)}
            tables[tname] = {"columns": cols, "primary_key": pks, "unique_constraints": []}
        return {
            "dialect": "sqlite",
            "parameter_style": "named",
            "database_id": self.connection_id,
            "database_name": self.database_name,
            "label": self.label,
            "tables": tables,
            "relationships": [],
        }

    def execute_select(self, sql: str, params=None, *, max_rows=None, fetch_size=None):
        cur = self.conn.cursor()
        cur.execute(sql, list(params or []))
        cols = [d[0] for d in (cur.description or [])]
        raw = cur.fetchall()
        if max_rows is not None:
            raw = raw[:max_rows]
        rows = [dict(zip(cols, r)) for r in raw]
        return {"columns": cols, "rows": rows, "row_count": len(rows)}


class _FastQwen:
    model = "qwen-test"

    def generate_json(self, system, user):
        return {"answer": "4200.0 verified.", "description": "Verified.", "visualization": {"recommended": False}}


class _ScriptedProvider:
    model = "test-sql"

    def __init__(self, responses: list[dict[str, Any]]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_json(self, system: str, user: str) -> dict[str, Any]:
        payload = json.loads(user)
        self.calls.append({"system": system, "payload": payload})
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return dict(self._responses[idx])


class TestSchemaDriftAndRetryRecovery(unittest.TestCase):
    def test_false_positive_drift_eliminated_for_enriched_and_rbac_projected_mssql_schema(self):
        # Raw live MSSQL metadata (no enrichment fields, all 30 tables including hr_payroll & cost_amount)
        raw_live = _make_mssql_30_table_schema(enriched=False)
        # Reordered relationships on enriched snapshot + RBAC restrictions removing hr_payroll & bookings.cost_amount
        enriched = _make_mssql_30_table_schema(enriched=True)
        enriched["relationships"] = list(reversed(enriched["relationships"]))
        projected = project_schema_for_restrictions(
            enriched,
            {"denied_tables": ["hr_payroll"], "denied_columns": {"bookings": ["cost_amount"]}},
        )

        # Must NOT report false-positive drift!
        self.assertIsNone(_detect_physical_drift(raw_live, projected))

        # Execution must succeed on Attempt 1 with ZERO SchemaChangedError!
        conn = _MockMSSQLConnector(raw_live)
        provider = _ScriptedProvider([
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM bookings", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": projected}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, timing = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(timing["schema_drift_refreshes"], 0)
        self.assertEqual(result["rows"][0]["total_amount"], 4200.0)

    def test_genuine_mssql_table_rename_refreshes_and_reruns_filtered_selection_not_full_30_tables(self):
        # Stale snapshot still has 'bookings'; live MSSQL renamed it to 'booking_records'
        stale_snap = _make_mssql_30_table_schema(booking_table="bookings", enriched=True)
        live_meta = _make_mssql_30_table_schema(booking_table="booking_records", enriched=False)
        stale_before = copy.deepcopy(stale_snap)

        conn = _MockMSSQLConnector(live_meta)
        provider = _ScriptedProvider([
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM bookings", "parameters": []},
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM booking_records", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": stale_snap}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, timing = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)

        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(timing["schema_drift_refreshes"], 1)
        self.assertGreater(timing["schema_refresh_ms"], 0.0)
        self.assertEqual(result["rows"][0]["total_amount"], 4200.0)

        # Attempt 2 MUST use refreshed query-specific selection (NOT blind 30-table full fallback!)
        call2_payload = provider.calls[1]["payload"]
        call2_tables = set(call2_payload["sql_generation_schema"]["sql"]["databases"]["mssql_prod"]["tables"].keys())
        self.assertIn("booking_records", call2_tables)
        self.assertNotIn("bookings", call2_tables)
        self.assertLess(len(call2_tables), 10)
        self.assertEqual(timing["schema_selection"]["mode"], MODE_FILTERED)

        # Repair context must expose exact refreshed identifiers & drift details
        rc = call2_payload["repair_context"]
        self.assertEqual(rc["error_category"], "schema_drift_error")
        self.assertIn("booking_records", rc["available_tables"])
        self.assertIn("bookings", rc["drift_details"]["missing_tables"])
        self.assertIn("booking_records", rc["drift_details"]["added_tables"])

        # Original immutable snapshot input must NOT be mutated
        self.assertEqual(stale_snap, stale_before)

    def test_removed_column_and_added_column_detected_and_recovered_in_live_sqlite(self):
        sq = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            sq.execute("CREATE TABLE bookings (booking_id INTEGER PRIMARY KEY, amount REAL, legacy_fee REAL)")
            sq.execute("INSERT INTO bookings VALUES (1, 100.0, 5.0), (2, 250.0, 10.0)")
            sq.commit()
            conn = _LiveSQLiteConnector(sq)
            stale_meta = conn.get_schema_metadata()

            # Mutate live DB: add a column (genuine drift: added_columns)
            sq.execute("ALTER TABLE bookings ADD COLUMN channel TEXT")
            sq.commit()
            drift = _detect_physical_drift(conn.get_schema_metadata(), stale_meta)
            self.assertIsNotNone(drift)
            self.assertIn("channel", drift["changed_tables"]["bookings"]["added_columns"])

            # Mutate live DB: drop legacy_fee (genuine drift: missing_columns)
            sq.execute("ALTER TABLE bookings DROP COLUMN legacy_fee")
            sq.commit()
            drift2 = _detect_physical_drift(conn.get_schema_metadata(), stale_meta)
            self.assertIsNotNone(drift2)
            self.assertIn("legacy_fee", drift2["changed_tables"]["bookings"]["missing_columns"])
            self.assertIn("channel", drift2["changed_tables"]["bookings"]["added_columns"])

            # Pipeline recovers automatically on Attempt 2
            provider = _ScriptedProvider([
                {"source_id": "sqlite_live", "sql": "SELECT SUM(amount) AS total_amt FROM bookings", "parameters": []},
                {"source_id": "sqlite_live", "sql": "SELECT SUM(amount) AS total_amt FROM bookings", "parameters": []},
            ])
            auth_schema = {"sql": {"databases": {"sqlite_live": stale_meta}}, "excel": {}}
            pipe = AtlasPipeline(sql_connectors={"sqlite_live": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
            _, result, timing = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)
            self.assertEqual(timing["schema_drift_refreshes"], 1)
            self.assertEqual(result["rows"][0]["total_amt"], 350.0)
        finally:
            sq.close()

    def test_invalid_schema_qualified_dbo_booking_repair_supplies_exact_available_tables(self):
        live_meta = _make_mssql_30_table_schema(booking_table="bookings", enriched=True)
        conn = _MockMSSQLConnector(live_meta)
        provider = _ScriptedProvider([
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM dbo.booking", "parameters": []},
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM bookings", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": live_meta}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, _ = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)

        self.assertEqual(len(provider.calls), 2)
        rc = provider.calls[1]["payload"]["repair_context"]
        self.assertEqual(rc["error_category"], "schema_reference_error")
        self.assertIn("bookings", rc["available_tables"])
        self.assertNotIn("dbo.booking", rc["available_tables"])
        self.assertIn("dbo.booking", rc["previous_sql"])
        self.assertEqual(result["rows"][0]["total_amount"], 4200.0)

    def test_invalid_column_reference_supplies_exact_columns_and_recovers(self):
        live_meta = _make_mssql_30_table_schema(booking_table="bookings", enriched=True)
        conn = _MockMSSQLConnector(live_meta)
        provider = _ScriptedProvider([
            {"source_id": "mssql_prod", "sql": "SELECT SUM(nonexistent_amt) AS total_amount FROM bookings", "parameters": []},
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM bookings", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": live_meta}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, _ = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)

        rc = provider.calls[1]["payload"]["repair_context"]
        self.assertEqual(rc["error_category"], "schema_reference_error")
        self.assertIn("amount", rc["available_columns_by_table"]["bookings"])
        self.assertEqual(result["rows"][0]["total_amount"], 4200.0)

    def test_missing_relationship_expands_verified_paths_and_recovers(self):
        live_meta = _make_mssql_30_table_schema(booking_table="bookings", enriched=True)
        conn = _MockMSSQLConnector(live_meta, rows_by_hint={"regions": [{"region_name": "NA", "total_amount": 4200.0}]})
        provider = _ScriptedProvider([
            # Attempt 1 tries unverified direct join bookings -> regions (missing intermediate customers)
            {"source_id": "mssql_prod", "sql": "SELECT r.region_name, SUM(b.amount) AS total_amount FROM bookings b JOIN regions r ON b.customer_id = r.region_id GROUP BY r.region_name", "parameters": []},
            # Attempt 2 uses verified path bookings -> customers -> regions
            {"source_id": "mssql_prod", "sql": "SELECT r.region_name, SUM(b.amount) AS total_amount FROM bookings b JOIN customers c ON b.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id GROUP BY r.region_name", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": live_meta}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, _ = pipe.run("Show total booking amount by region_name", auth_schema, sql_generation_schema=auth_schema)

        rc = provider.calls[1]["payload"]["repair_context"]
        self.assertEqual(rc["error_category"], "relationship_verification_error")
        self.assertTrue(rc["verified_relationships"])
        self.assertEqual(result["rows"][0]["total_amount"], 4200.0)

    def test_restricted_table_and_column_never_leak_during_drift_refresh_or_expansion(self):
        stale_raw = _make_mssql_30_table_schema(booking_table="bookings", enriched=True)
        live_raw = _make_mssql_30_table_schema(booking_table="booking_records", enriched=False)
        restrictions = {"denied_tables": ["hr_payroll"], "denied_columns": {"bookings": ["cost_amount"], "booking_records": ["cost_amount"]}}
        projected_stale = project_schema_for_restrictions(stale_raw, restrictions)

        conn = _MockMSSQLConnector(live_raw)
        provider = _ScriptedProvider([
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM bookings", "parameters": []},
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) AS total_amount FROM booking_records", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": projected_stale}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, timing = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)

        self.assertEqual(timing["schema_drift_refreshes"], 1)
        self.assertEqual(result["rows"][0]["total_amount"], 4200.0)
        for call in provider.calls:
            sgs_tables = call["payload"]["sql_generation_schema"]["sql"]["databases"]["mssql_prod"]["tables"]
            self.assertNotIn("hr_payroll", sgs_tables)
            for t in ("bookings", "booking_records"):
                if t in sgs_tables:
                    self.assertNotIn("cost_amount", sgs_tables[t]["columns"])
            rc = call["payload"].get("repair_context") or {}
            self.assertNotIn("hr_payroll", rc.get("available_tables") or [])
            # _restrictions internal metadata must NEVER be sent to LLM
            self.assertNotIn("_restrictions", json.dumps(call["payload"]))

    def test_syntax_error_does_not_unnecessarily_expand_schema(self):
        self.assertEqual(AtlasPipeline._next_expansion_stage(0, "sql_parse_error", 2, 2), 0)
        self.assertEqual(AtlasPipeline._next_expansion_stage(0, "dialect_error", 2, 2), 0)
        self.assertEqual(AtlasPipeline._next_expansion_stage(0, "schema_drift_error", 2, 2), 0)
        self.assertEqual(AtlasPipeline._next_expansion_stage(0, "relationship_verification_error", 2, 3), 2)
        self.assertEqual(AtlasPipeline._next_expansion_stage(0, "schema_reference_error", 2, 2), 3)

    def test_retry_exhaustion_fails_safely_with_clear_diagnostic(self):
        live_meta = _make_mssql_30_table_schema(booking_table="bookings", enriched=True)
        conn = _MockMSSQLConnector(live_meta)
        provider = _ScriptedProvider([
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) FROM dbo.booking", "parameters": []},
            {"source_id": "mssql_prod", "sql": "SELECT SUM(amount) FROM dbo.booking_v2", "parameters": []},
        ])
        auth_schema = {"sql": {"databases": {"mssql_prod": live_meta}}, "excel": {}}
        pipe = AtlasPipeline(sql_connectors={"mssql_prod": conn}, excel_sources={}, qwen=_FastQwen(), gemini=provider)
        _, result, _ = pipe.run("Show total booking amount", auth_schema, sql_generation_schema=auth_schema)
        self.assertEqual(len(provider.calls), 2)
        self.assertTrue(result.get("error"))
        self.assertEqual(result.get("rows") or [], [])


if __name__ == "__main__":
    unittest.main()
