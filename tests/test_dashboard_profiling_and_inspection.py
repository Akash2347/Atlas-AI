"""Tests for selective dynamic data profiling, caching, invalidation, and safe targeted inspection."""
from __future__ import annotations

import sqlite3
from pathlib import Path
import time

import pytest

from agent.dashboard.inspector import TargetedDataInspector, redact_rows
from agent.dashboard.profiler import DynamicDataProfiler, compact_profile_for_llm, is_sensitive_column
from memory.dashboard_store import DashboardStore


class _SQLiteTestConnector:
    def __init__(self, db_path: Path, connection_id: str = "test_db"):
        self.connection_id = connection_id
        self.database_name = db_path.name
        self.label = connection_id
        self.dialect = "sqlite"
        self.parameter_style = "named"
        self.host = ""
        self.port = 0
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row

    def execute_select(self, sql: str, params=None, max_rows=500):
        cur = self.conn.cursor()
        values = {f"p{i}": v for i, v in enumerate(params or [])}
        cur.execute(sql, values)
        cols = [d[0] for d in (cur.description or [])]
        rows = [dict(zip(cols, r)) for r in cur.fetchmany(max_rows or 500)]
        cur.close()
        return {"columns": cols, "rows": rows, "row_count": len(rows), "truncated": False}

    def close(self):
        self.conn.close()


def _create_sample_sqlite(tmp_path: Path):
    db_file = tmp_path / "logistics.sqlite3"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE carriers (
            carrier_id INTEGER PRIMARY KEY,
            carrier_name TEXT NOT NULL,
            contact_email TEXT
        );
        CREATE TABLE shipments (
            shipment_id INTEGER PRIMARY KEY,
            carrier_id INTEGER,
            region TEXT,
            weight_kg REAL,
            freight_cost REAL,
            shipped_date TEXT,
            customer_phone TEXT,
            FOREIGN KEY (carrier_id) REFERENCES carriers(carrier_id)
        );
        INSERT INTO carriers VALUES (1, 'Apex Freight', 'ops@apex.example.com');
        INSERT INTO carriers VALUES (2, 'Swift Cargo', 'dispatch@swift.example.com');
        INSERT INTO shipments VALUES (101, 1, 'North', 120.5, 450.0, '2026-01-10', '555-123-4567');
        INSERT INTO shipments VALUES (102, 1, 'North', 80.0, 320.0, '2026-01-22', '555-234-5678');
        INSERT INTO shipments VALUES (103, 2, 'South', NULL, 610.0, '2026-03-14', '555-345-6789');
        INSERT INTO shipments VALUES (104, 999, 'West', 50.0, -25.0, '2026-03-20', NULL);
        """
    )
    conn.commit()
    conn.close()

    schema = {
        "database_id": "log_db",
        "dialect": "sqlite",
        "tables": {
            "carriers": {
                "columns": {
                    "carrier_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "carrier_name": {"type": "TEXT", "pk": False, "nullable": False},
                    "contact_email": {"type": "TEXT", "pk": False, "nullable": True},
                }
            },
            "shipments": {
                "columns": {
                    "shipment_id": {"type": "INTEGER", "pk": True, "nullable": False},
                    "carrier_id": {"type": "INTEGER", "pk": False, "nullable": True},
                    "region": {"type": "TEXT", "pk": False, "nullable": True},
                    "weight_kg": {"type": "REAL", "pk": False, "nullable": True},
                    "freight_cost": {"type": "REAL", "pk": False, "nullable": True},
                    "shipped_date": {"type": "DATE", "pk": False, "nullable": True},
                    "customer_phone": {"type": "TEXT", "pk": False, "nullable": True},
                }
            },
        },
        "relationships": [
            {
                "from_table": "shipments",
                "from_columns": ["carrier_id"],
                "to_table": "carriers",
                "to_columns": ["carrier_id"],
                "verified": True,
            }
        ],
    }
    return _SQLiteTestConnector(db_file, "log_db"), schema


def test_dynamic_profiling_metrics_relationships_and_sensitive_exclusion(tmp_path):
    connector, schema = _create_sample_sqlite(tmp_path)
    store = DashboardStore(tmp_path / "app.db")
    profiler = DynamicDataProfiler(store=store, ttl_seconds=600)
    try:
        prof = profiler.profile_source(
            connector, schema, question="Create a monthly freight cost dashboard", owner_scope="user_1", source_key="src_1"
        )
        assert prof["cache_misses"] == 2
        assert prof["cache_hits"] == 0

        ship = prof["tables"]["shipments"]
        assert ship["row_count"] == 4
        assert ship["pk_is_unique"] is True

        weight = ship["columns"]["weight_kg"]
        assert weight["role"] == "numeric_measure"
        assert weight["null_count"] == 1
        assert weight["null_pct"] == 25.0
        assert weight["min"] == 50.0
        assert weight["max"] == 120.5

        cost = ship["columns"]["freight_cost"]
        assert cost["negative_count"] == 1
        assert cost["sum"] == pytest.approx(1355.0)

        ship_date = ship["columns"]["shipped_date"]
        assert ship_date["role"] == "temporal"
        assert ship_date["earliest"] == "2026-01-10"
        assert ship_date["latest"] == "2026-03-20"
        assert ship_date["observed_months"] == 2
        assert ship_date["missing_months_estimate"] == 1  # Feb 2026 missing!
        assert ship_date["time_series_suitable"] is True

        region = ship["columns"]["region"]
        assert region["role"] == "categorical"
        assert region["distinct_count"] == 3
        assert region["filter_candidate"] is True
        assert any(v["value"] == "North" and v["count"] == 2 for v in region["top_values"])

        # Sensitive columns must NEVER expose top_values
        assert is_sensitive_column("customer_phone") is True
        assert is_sensitive_column("contact_email") is True
        assert "top_values" not in ship["columns"]["customer_phone"]
        assert "top_values" not in prof["tables"]["carriers"]["columns"]["contact_email"]

        # Relationship profiling detects orphan key (carrier_id=999) and N:1 cardinality
        assert len(prof["relationships"]) == 1
        rel = prof["relationships"][0]
        assert rel["cardinality"] == "N:1"
        assert rel["pk_unique"] is True
        assert rel["orphan_count"] == 1

        # Compact LLM payload must also omit sensitive sample values
        compact = compact_profile_for_llm(prof)
        assert "ops@apex.example.com" not in str(compact)
        assert "555-123-4567" not in str(compact)

        # Second call reuses cache
        prof2 = profiler.profile_source(
            connector, schema, question="Create a monthly freight cost dashboard", owner_scope="user_1", source_key="src_1"
        )
        assert prof2["cache_hits"] == 2
        assert prof2["cache_misses"] == 0

        # Different user scope MUST NOT read user_1's cached profile
        prof_other_user = profiler.profile_source(
            connector, schema, question="Create a monthly freight cost dashboard", owner_scope="user_2", source_key="src_1"
        )
        assert prof_other_user["cache_hits"] == 0
        assert prof_other_user["cache_misses"] == 2

        # Schema change invalidates cache automatically via structural fingerprint
        schema["tables"]["shipments"]["columns"]["extra_flag"] = {"type": "INTEGER", "pk": False, "nullable": True}
        prof3 = profiler.profile_source(
            connector, schema, question="Create a monthly freight cost dashboard", owner_scope="user_1", source_key="src_1"
        )
        assert prof3["cache_hits"] == 1  # carriers hit
        assert prof3["cache_misses"] == 1  # shipments invalidated
    finally:
        connector.close()


def test_targeted_inspector_respects_limits_redacts_pii_and_clarifies_empty(tmp_path):
    connector, schema = _create_sample_sqlite(tmp_path)
    profiler = DynamicDataProfiler()
    inspector = TargetedDataInspector(row_limit=10)
    try:
        prof = profiler.profile_source(connector, schema, question="Monthly freight cost trend dashboard")
        report = inspector.inspect_if_needed(connector, schema, prof, "Monthly freight cost trend dashboard")
        assert report["clarification"] is None
        assert any(p["kind"] == "monthly_rollup_check" for p in report["probes"])
        assert "ops@apex.example.com" not in str(report)
        assert "555-123-4567" not in str(report)

        # Redaction helper strips sensitive columns and PII strings
        cleaned = redact_rows([
            {"region": "North", "customer_phone": "555-111-2222", "note": "Reach bob@example.com or 123456789012"}
        ])
        assert "customer_phone" not in cleaned[0]
        assert "bob@example.com" not in cleaned[0]["note"]
        assert "123456789012" not in cleaned[0]["note"]

        # Empty table profile triggers clarification instead of inventing metrics
        empty_prof = {"tables": {"shipments": {"row_count": 0, "columns": {}}}, "relationships": []}
        clar_report = inspector.inspect_if_needed(connector, schema, empty_prof, "Build a dashboard")
        assert clar_report["clarification"] is not None
        assert clar_report["clarification"]["needed"] is True
    finally:
        connector.close()
