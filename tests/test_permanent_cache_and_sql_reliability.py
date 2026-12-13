"""Comprehensive automated tests for permanent enriched-schema caching,
multi-endpoint schema lifecycle unification, CTE/syntax validation,
scope-aware relationship verification, targeted SQL repair, and performance diagnostics.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time

import pandas as pd
import pytest

from agent.gemini_qwen_pipeline import (
    AtlasPipeline,
    DynamicSchemaBuilder,
    GeminiSQLGenerator,
    RelationshipVerificationError,
    SQLVerifier,
)
import agent.gemini_qwen_pipeline as pipeline_module
from agent.orchestrator import DataAgent
from agent.schema_understanding import (
    SchemaUnderstanding,
    compute_structural_fingerprint,
)
from agent.schemas import SQLQuery
from agent.sql_alias_repair import repair_group_by_aliases
from agent.sql_dialect import (
    SQLSyntaxVerificationError,
    convert_sql_dialect,
    validate_sql_structure,
)
from metadata.schema_inspector import invalidate_cached_sql_schema


class CountingQwen:
    """Deterministic local Qwen test double that tracks table and column schema calls separately from answer interpretation."""

    def __init__(self, *, model: str = "qwen2.5-coder:7b", fail_schema: bool = False):
        self.model = model
        self.fail_schema = fail_schema
        self.lock = threading.Lock()
        self.table_schema_calls: list[dict] = []
        self.column_schema_calls: list[dict] = []
        self.interpretation_calls: list[dict] = []

    @property
    def total_schema_calls(self) -> int:
        with self.lock:
            return len(self.table_schema_calls) + len(self.column_schema_calls)

    def generate_json(self, system: str, user: str) -> dict:
        payload = json.loads(user) if isinstance(user, str) and user.strip().startswith("{") else {}
        if "schema evidence builder" in system:
            if self.fail_schema:
                raise ConnectionError("Qwen unavailable")
            with self.lock:
                self.table_schema_calls.append(payload)
            hints = {}
            for src in payload.get("sources") or []:
                sid = str(src["source_id"])
                hints[sid] = {
                    "tables": {
                        t_name: {"description": f"Table description for {t_name}"}
                        for t_name in (src.get("tables") or {})
                    }
                }
            return {"hints": hints, "unresolved": []}

        if "EXISTING database schema identifiers" in system:
            if self.fail_schema:
                raise ConnectionError("Qwen unavailable")
            with self.lock:
                self.column_schema_calls.append(payload)
            return {
                "tables": {
                    t_name: {
                        "columns": {
                            c_name: f"Semantic role for {t_name}.{c_name}"
                            for c_name in (t_meta.get("columns") or {})
                        }
                    }
                    for t_name, t_meta in (payload.get("tables") or {}).items()
                }
            }

        with self.lock:
            self.interpretation_calls.append(payload)
        return {
            "answer": "Project Alpha achieved the highest realized revenue at 1,500 vs budget 1,200.",
            "description": "Comparison of realized revenue against budget.",
            "visualization": {"recommended": False},
        }


class InMemoryProjectConnector:
    """In-memory SQLite connector with project, booking, and project_budget tables and mutable schema/rows."""

    def __init__(self, connection_id: str = "db_main", database_name: str = "atlas_projects"):
        self.connection_id = connection_id
        self.database_name = database_name
        self.label = "Projects DB"
        self.dialect = "sqlite"
        self.parameter_style = "named"
        self.host = "localhost"
        self.port = 5432
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn_lock = threading.RLock()
        self.executed_queries: list[str] = []
        self._init_db()
        self.schema_meta = self._default_schema_meta()

    def _init_db(self):
        with self.conn_lock:
            self.conn.execute(
                "CREATE TABLE project (project_id INT PRIMARY KEY, project_name TEXT NOT NULL, launch_bsp REAL, current_bsp REAL)"
            )
            self.conn.execute(
                "CREATE TABLE booking (booking_id INT PRIMARY KEY, project_id INT NOT NULL, booking_status TEXT, net_booking_amount REAL, FOREIGN KEY(project_id) REFERENCES project(project_id))"
            )
            self.conn.execute(
                "CREATE TABLE project_budget (budget_id INT PRIMARY KEY, project_id INT NOT NULL, planned_budget REAL, actual_spend REAL, FOREIGN KEY(project_id) REFERENCES project(project_id))"
            )
            self.conn.execute("INSERT INTO project VALUES (1, 'Project Alpha', 5000.0, 6000.0)")
            self.conn.execute("INSERT INTO project VALUES (2, 'Project Beta', 4000.0, 4400.0)")
            self.conn.execute("INSERT INTO booking VALUES (101, 1, 'Confirmed', 1500.0)")
            self.conn.execute("INSERT INTO booking VALUES (102, 2, 'Confirmed', 900.0)")
            self.conn.execute("INSERT INTO project_budget VALUES (201, 1, 1200.0, 1100.0)")
            self.conn.execute("INSERT INTO project_budget VALUES (202, 2, 1000.0, 950.0)")
            self.conn.commit()

    def _default_schema_meta(self) -> dict:
        return {
            "database_name": self.database_name,
            "dialect": "sqlite",
            "parameter_style": "named",
            "tables": {
                "project": {
                    "schema": "main",
                    "row_count": 2,
                    "columns": {
                        "project_id": {"type": "INTEGER", "primary_key": True, "pk": True, "nullable": False, "ordinal_position": 1},
                        "project_name": {"type": "TEXT", "primary_key": False, "nullable": False, "ordinal_position": 2},
                        "launch_bsp": {"type": "REAL", "primary_key": False, "nullable": True, "ordinal_position": 3},
                        "current_bsp": {"type": "REAL", "primary_key": False, "nullable": True, "ordinal_position": 4},
                    },
                },
                "booking": {
                    "schema": "main",
                    "row_count": 2,
                    "columns": {
                        "booking_id": {"type": "INTEGER", "primary_key": True, "pk": True, "nullable": False, "ordinal_position": 1},
                        "project_id": {"type": "INTEGER", "primary_key": False, "nullable": False, "ordinal_position": 2},
                        "booking_status": {"type": "TEXT", "primary_key": False, "nullable": True, "ordinal_position": 3},
                        "net_booking_amount": {"type": "REAL", "primary_key": False, "nullable": True, "ordinal_position": 4},
                    },
                },
                "project_budget": {
                    "schema": "main",
                    "row_count": 2,
                    "columns": {
                        "budget_id": {"type": "INTEGER", "primary_key": True, "pk": True, "nullable": False, "ordinal_position": 1},
                        "project_id": {"type": "INTEGER", "primary_key": False, "nullable": False, "ordinal_position": 2},
                        "planned_budget": {"type": "REAL", "primary_key": False, "nullable": True, "ordinal_position": 3},
                        "actual_spend": {"type": "REAL", "primary_key": False, "nullable": True, "ordinal_position": 4},
                    },
                },
            },
            "relationships": [
                {
                    "from_table": "booking",
                    "from_columns": ["project_id"],
                    "to_table": "project",
                    "to_columns": ["project_id"],
                    "verified": True,
                    "evidence": "foreign_key",
                },
                {
                    "from_table": "project_budget",
                    "from_columns": ["project_id"],
                    "to_table": "project",
                    "to_columns": ["project_id"],
                    "verified": True,
                    "evidence": "foreign_key",
                },
            ],
        }

    def get_schema_metadata(self, sample_size: int = 0) -> dict:
        return copy.deepcopy(self.schema_meta)

    def iter_select(self, sql: str, params=None, *, batch_size=None):
        with self.conn_lock:
            self.executed_queries.append(sql)
            bind = {f"p{i}": v for i, v in enumerate(params or [])} if isinstance(params, list) else (params or {})
            cur = self.conn.execute(sql, bind)
            cols = [d[0] for d in cur.description]
            while rows := cur.fetchmany(batch_size or 100):
                yield {"columns": cols, "rows": [dict(zip(cols, r)) for r in rows]}


def _configure_cache_paths(monkeypatch, tmp_path: Path):
    import config
    import agent.schema_understanding as su_module

    jsonl_path = tmp_path / "schema_understanding_cache.jsonl"
    sql_gen_path = tmp_path / "sql_generation_schema.json"
    monkeypatch.setattr(config, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(jsonl_path))
    monkeypatch.setattr(config, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))
    monkeypatch.setattr(pipeline_module, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(jsonl_path))
    monkeypatch.setattr(pipeline_module, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))
    monkeypatch.setattr(su_module, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(jsonl_path))
    monkeypatch.setattr(su_module, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))
    return jsonl_path, sql_gen_path


def _wire_agent_with_fakes(agent: DataAgent, qwen: CountingQwen, sql_provider) -> DataAgent:
    agent.pipeline = AtlasPipeline(
        agent.sql_connectors,
        agent.excel_sources,
        qwen=qwen,
        gemini=sql_provider,
    )
    return agent


# ==============================================================================
# PART A — 17 PERSISTENT CACHING & LIFECYCLE TESTS
# ==============================================================================


def test_persistent_cache_lifecycle_1_through_7_and_13(monkeypatch, tmp_path):
    """Tests 1-7 & 13:
    1. First connection builds and persists data/sql_generation_schema.json.
    2. Second connection loads persisted schema without calling Qwen.
    3. Application restart with unchanged schema makes zero Qwen schema calls.
    4. Repeated GET /api/schema (build_schema_context) calls make zero Qwen calls.
    5. GET /api/schema?refresh=true (refresh_schema) with unchanged schema makes zero Qwen calls.
    6. Repeated user questions make zero Qwen schema-understanding calls.
    7. Multiple SQL retries make zero Qwen schema-understanding calls.
    13. Ordinary row inserts/updates/row_count changes do not invalidate schema cache.
    """
    _, sql_gen_path = _configure_cache_paths(monkeypatch, tmp_path)
    connector = InMemoryProjectConnector()
    invalidate_cached_sql_schema(connector)

    qwen1 = CountingQwen()
    attempt_counter = {"count": 0}

    class RetryThenSucceedSQLProvider:
        model = "gemini-sql-test"

        def generate_json(self, system, user):
            attempt_counter["count"] += 1
            if attempt_counter["count"] == 1:
                # First attempt intentionally has a malformed CTE boundary to trigger a SQL retry
                return {
                    "source_id": "db_main",
                    "sql": (
                        "WITH rev AS (SELECT b.project_id, SUM(b.net_booking_amount) AS rev_amt "
                        "FROM booking b GROUP BY b.project_id rev), "
                        "budget_agg AS (SELECT pb.project_id, SUM(pb.planned_budget) AS bud_amt "
                        "FROM project_budget pb GROUP BY pb.project_id) "
                        "SELECT p.project_name, r.rev_amt, ba.bud_amt "
                        "FROM project p JOIN rev r ON p.project_id = r.project_id "
                        "JOIN budget_agg ba ON p.project_id = ba.project_id"
                    ),
                    "parameters": [],
                }
            return {
                "source_id": "db_main",
                "sql": (
                    "WITH rev AS (SELECT b.project_id, SUM(b.net_booking_amount) AS rev_amt "
                    "FROM booking b GROUP BY b.project_id), "
                    "budget_agg AS (SELECT pb.project_id, SUM(pb.planned_budget) AS bud_amt "
                    "FROM project_budget pb GROUP BY pb.project_id) "
                    "SELECT p.project_name, r.rev_amt, ba.bud_amt "
                    "FROM project p JOIN rev r ON p.project_id = r.project_id "
                    "JOIN budget_agg ba ON p.project_id = ba.project_id"
                ),
                "parameters": [],
            }

    # 1. First connection builds and persists data/sql_generation_schema.json
    agent1 = _wire_agent_with_fakes(
        DataAgent(sql_connectors={"db_main": connector}, authorization_context="user_1"),
        qwen1,
        RetryThenSucceedSQLProvider(),
    )
    agent1.build_schema_context(enrich=True)
    assert sql_gen_path.is_file()
    initial_qwen_calls = qwen1.total_schema_calls
    assert initial_qwen_calls == 2  # 1 table-level pass + 1 column-level pass

    # 4. Repeated GET /api/schema (build_schema_context) requests make zero Qwen calls
    agent1.build_schema_context(enrich=True)
    agent1.build_schema_context(enrich=True)
    assert qwen1.total_schema_calls == initial_qwen_calls

    # 5. GET /api/schema?refresh=true (refresh_schema) with unchanged schema makes zero Qwen calls
    agent1.refresh_schema(enrich=True)
    assert qwen1.total_schema_calls == initial_qwen_calls

    # 13. Ordinary row inserts/updates and row_count changes do not invalidate schema cache
    connector.conn.execute("INSERT INTO booking VALUES (103, 1, 'Confirmed', 500.0)")
    connector.conn.commit()
    connector.schema_meta["tables"]["booking"]["row_count"] = 999999
    connector.schema_meta["tables"]["booking"]["columns"]["net_booking_amount"]["sample_values"] = [999.99, 1234.56]
    agent1.refresh_schema(enrich=True)
    assert qwen1.total_schema_calls == initial_qwen_calls

    # 6 & 7. User questions AND multiple SQL retries make zero Qwen schema-understanding calls
    _, res1, timing1 = agent1.ask("Compare realized revenue vs planned budget by project", authorization="user_1")
    assert not res1.get("error")
    assert timing1["sql_generation_attempts"] == 2
    assert qwen1.total_schema_calls == initial_qwen_calls

    _, res2, timing2 = agent1.ask("Show realized revenue vs planned budget again", authorization="user_1")
    assert not res2.get("error")
    assert timing2["schema_resolution_mode"] == "in_memory_snapshot"
    assert qwen1.total_schema_calls == initial_qwen_calls

    # 2 & 3. Second connection / simulated application restart with fresh DataAgent & empty in-memory caches makes zero Qwen schema calls
    qwen_restart = CountingQwen()
    agent_restarted = _wire_agent_with_fakes(
        DataAgent(sql_connectors={"db_main": connector}, authorization_context="user_1"),
        qwen_restart,
        RetryThenSucceedSQLProvider(),
    )
    agent_restarted.build_schema_context(enrich=True)
    assert qwen_restart.total_schema_calls == 0
    assert agent_restarted.schema_resolution_mode == "persistent_cache_hit"

    _, res3, _ = agent_restarted.ask("Compare realized revenue vs planned budget by project", authorization="user_1")
    assert not res3.get("error")
    assert qwen_restart.total_schema_calls == 0


def test_persistent_cache_selective_delta_8_through_12(monkeypatch, tmp_path):
    """Tests 8-12:
    8. Adding a new table triggers targeted refresh only for the new table.
    9. Adding a new column triggers targeted refresh only for the new column.
    10. Changing a column data type triggers targeted refresh only for that column.
    11. Changing foreign-key metadata refreshes relationship metadata in sql_generation_schema.json.
    12. Removing a table or column prunes stale entries from sql_generation_schema.json.
    """
    _, sql_gen_path = _configure_cache_paths(monkeypatch, tmp_path)
    connector = InMemoryProjectConnector()
    invalidate_cached_sql_schema(connector)
    qwen = CountingQwen()
    analyzer = SchemaUnderstanding(
        model=qwen.model,
        cache_path=tmp_path / "schema_understanding_cache.jsonl",
        sql_generation_schema_path=sql_gen_path,
        ollama_client=pipeline_module._QwenSchemaClientAdapter(qwen),
        authorization_context="user_1",
    )

    base_schema = {"sql": {"databases": {"db_main": connector.get_schema_metadata()}}, "excel": {}}
    enriched1 = analyzer.build_sql_generation_schema(base_schema, authorization_context="user_1")
    assert len(qwen.column_schema_calls) == 1
    orig_proj_name_desc = enriched1["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["project_name"]["description"]

    # 8. Add a new table -> only the new table is sent to Qwen
    schema_with_table = copy.deepcopy(base_schema)
    schema_with_table["sql"]["databases"]["db_main"]["tables"]["payment_milestone"] = {
        "schema": "main",
        "columns": {
            "milestone_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
            "project_id": {"type": "INTEGER", "primary_key": False, "nullable": False},
        },
    }
    enriched2 = analyzer.build_sql_generation_schema(schema_with_table, authorization_context="user_1")
    assert len(qwen.column_schema_calls) == 2
    assert set(qwen.column_schema_calls[-1]["tables"].keys()) == {"payment_milestone"}
    assert enriched2["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["project_name"]["description"] == orig_proj_name_desc

    # 9. Add a new column to `project` -> only `project.handover_date` is sent to Qwen
    schema_with_col = copy.deepcopy(schema_with_table)
    schema_with_col["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["handover_date"] = {
        "type": "DATE",
        "primary_key": False,
        "nullable": True,
    }
    enriched3 = analyzer.build_sql_generation_schema(schema_with_col, authorization_context="user_1")
    assert len(qwen.column_schema_calls) == 3
    assert set(qwen.column_schema_calls[-1]["tables"].keys()) == {"project"}
    assert set(qwen.column_schema_calls[-1]["tables"]["project"]["columns"].keys()) == {"handover_date"}

    # 10. Change column data type of `project.launch_bsp` from REAL to DECIMAL(18,2) -> only `launch_bsp` sent to Qwen
    schema_type_change = copy.deepcopy(schema_with_col)
    schema_type_change["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["launch_bsp"]["type"] = "DECIMAL(18,2)"
    enriched4 = analyzer.build_sql_generation_schema(schema_type_change, authorization_context="user_1")
    assert len(qwen.column_schema_calls) == 4
    assert set(qwen.column_schema_calls[-1]["tables"]["project"]["columns"].keys()) == {"launch_bsp"}
    assert enriched4["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["launch_bsp"]["type"] == "DECIMAL(18,2)"

    # 11. Change foreign-key relationship metadata -> refreshes relationships without re-generating unchanged column descriptions
    schema_fk_change = copy.deepcopy(schema_type_change)
    schema_fk_change["sql"]["databases"]["db_main"]["relationships"].append({
        "from_table": "payment_milestone",
        "from_columns": ["project_id"],
        "to_table": "project",
        "to_columns": ["project_id"],
        "verified": True,
        "evidence": "foreign_key",
    })
    enriched5 = analyzer.build_sql_generation_schema(schema_fk_change, authorization_context="user_1")
    assert len(qwen.column_schema_calls) == 4  # 0 new Qwen column calls because all column signatures match!
    assert len(enriched5["sql"]["databases"]["db_main"]["relationships"]) == 3

    # 12. Remove `payment_milestone` table and `handover_date` column -> stale entries pruned from schema and persisted JSON
    schema_pruned = copy.deepcopy(schema_fk_change)
    del schema_pruned["sql"]["databases"]["db_main"]["tables"]["payment_milestone"]
    del schema_pruned["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["handover_date"]
    enriched6 = analyzer.build_sql_generation_schema(schema_pruned, authorization_context="user_1")
    assert "payment_milestone" not in enriched6["sql"]["databases"]["db_main"]["tables"]
    assert "handover_date" not in enriched6["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]
    assert all(r["from_table"] != "payment_milestone" for r in enriched6["sql"]["databases"]["db_main"]["relationships"])
    persisted_doc = json.loads(sql_gen_path.read_text(encoding="utf-8"))
    persisted_src = next(iter(persisted_doc["sources"].values()))["schema"]
    assert "payment_milestone" not in persisted_src["tables"]
    assert "handover_date" not in persisted_src["tables"]["project"]["columns"]


def test_persistent_cache_resilience_concurrency_and_isolation_14_through_17(monkeypatch, tmp_path):
    """Tests 14-17:
    14. Failed refresh preserves previous valid cached descriptions.
    15. Corrupt or incompatible cache recovers safely.
    16. Concurrent requests do not trigger duplicate schema builds.
    17. Multi-source and tenant entries remain isolated.
    """
    _, sql_gen_path = _configure_cache_paths(monkeypatch, tmp_path)
    connector = InMemoryProjectConnector()

    # 16. Concurrent requests on cold cache do not trigger duplicate Qwen calls for the same source
    slow_qwen = CountingQwen()
    orig_gen = slow_qwen.generate_json

    def delayed_gen(system, user):
        time.sleep(0.05)
        return orig_gen(system, user)

    slow_qwen.generate_json = delayed_gen
    analyzer = SchemaUnderstanding(
        model=slow_qwen.model,
        cache_path=tmp_path / "schema_understanding_cache.jsonl",
        sql_generation_schema_path=sql_gen_path,
        ollama_client=pipeline_module._QwenSchemaClientAdapter(slow_qwen),
        authorization_context="tenant_a",
    )
    base_schema = {"sql": {"databases": {"db_main": connector.get_schema_metadata()}}, "excel": {}}

    results = []
    errors = []

    def worker():
        try:
            results.append(analyzer.build_sql_generation_schema(base_schema, authorization_context="tenant_a"))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(results) == 4
    # Only the first thread called Qwen; the other 3 waited on the per-source lock and hit persisted cache
    assert len(slow_qwen.column_schema_calls) == 1

    # 17. Multi-source and tenant isolation: tenant_b and Excel source coexist without leaking or overwriting tenant_a
    excel_df = pd.DataFrame({"region": ["North", "South"], "target_revenue": [100.0, 200.0]})
    tenant_b_schema = {
        "sql": {"databases": {}},
        "excel": {"regional_targets": {"columns": {"region": {"type": "object"}, "target_revenue": {"type": "float64"}}}},
    }
    analyzer.build_sql_generation_schema(tenant_b_schema, authorization_context="tenant_b")
    scoped_a = analyzer.get_persisted_sql_generation_schema(authorization_context="tenant_a")
    scoped_b = analyzer.get_persisted_sql_generation_schema(authorization_context="tenant_b")
    assert len(scoped_a["sources"]) == 1
    assert len(scoped_b["sources"]) == 1
    assert next(iter(scoped_a["sources"].values()))["source_id"] == "db_main"
    assert next(iter(scoped_b["sources"].values()))["source_id"] == "regional_targets"

    # 14. Failed refresh when Qwen is offline preserves previous valid cached descriptions and marks new column unavailable
    offline_qwen = CountingQwen(fail_schema=True)
    offline_analyzer = SchemaUnderstanding(
        model=slow_qwen.model,
        cache_path=tmp_path / "offline_cache.jsonl",
        sql_generation_schema_path=sql_gen_path,
        ollama_client=pipeline_module._QwenSchemaClientAdapter(offline_qwen),
        authorization_context="tenant_a",
    )
    schema_with_new_col = copy.deepcopy(base_schema)
    schema_with_new_col["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["new_offline_col"] = {
        "type": "TEXT",
        "primary_key": False,
        "nullable": True,
    }
    offline_result = offline_analyzer.build_sql_generation_schema(schema_with_new_col, authorization_context="tenant_a")
    proj_cols = offline_result["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]
    assert proj_cols["project_name"]["description"] == "Semantic role for project.project_name"
    assert proj_cols["new_offline_col"]["description_status"] == "unavailable"

    # 15. Corrupt cache file recovers safely and rebuilds clean JSON
    sql_gen_path.write_text("{corrupt_json: [unclosed", encoding="utf-8")
    recovery_qwen = CountingQwen()
    recovery_analyzer = SchemaUnderstanding(
        model=recovery_qwen.model,
        cache_path=tmp_path / "recovery_cache.jsonl",
        sql_generation_schema_path=sql_gen_path,
        ollama_client=pipeline_module._QwenSchemaClientAdapter(recovery_qwen),
        authorization_context="tenant_a",
    )
    recovered = recovery_analyzer.build_sql_generation_schema(base_schema, authorization_context="tenant_a")
    assert recovered["sql"]["databases"]["db_main"]["tables"]["project"]["columns"]["project_name"]["description"] == (
        "Semantic role for project.project_name"
    )
    valid_doc = json.loads(sql_gen_path.read_text(encoding="utf-8"))
    assert "sources" in valid_doc


# ==============================================================================
# PART B — 14 SQL GENERATION, PARSING, & RELATIONSHIP VERIFICATION TESTS
# ==============================================================================


def test_sql_parsing_cte_boundaries_truncation_and_alias_repair_1_through_5():
    """Tests 1-5:
    1. Valid multi-CTE SQL parses and verifies cleanly.
    2. Malformed CTE boundaries (`GROUP BY b.project_id rev), budget_agg AS (...)`) rejected with clear diagnostics.
    3. Truncated model output rejected before execution.
    4. SQL normalization (`repair_group_by_aliases`, `convert_sql_dialect`) does not corrupt aliases or CTE definitions.
    5. Dialect-specific syntax is validated against the active source dialect.
    """
    valid_multi_cte = (
        "WITH rev AS ("
        "SELECT b.project_id, SUM(b.net_booking_amount) AS rev_amt "
        "FROM booking b WHERE b.booking_status = 'Confirmed' GROUP BY b.project_id"
        "), budget_agg AS ("
        "SELECT pb.project_id, SUM(pb.planned_budget) AS bud_amt, SUM(pb.actual_spend) AS spend_amt "
        "FROM project_budget pb GROUP BY pb.project_id"
        ") "
        "SELECT p.project_name, COALESCE(r.rev_amt, 0) AS revenue, COALESCE(ba.bud_amt, 0) AS budget "
        "FROM project p "
        "LEFT JOIN rev r ON p.project_id = r.project_id "
        "LEFT JOIN budget_agg ba ON p.project_id = ba.project_id"
    )
    # 1 & 4. Valid multi-CTE SQL validates and survives alias repair + dialect conversion unchanged in structure
    assert validate_sql_structure(valid_multi_cte) == valid_multi_cte
    repaired = repair_group_by_aliases(valid_multi_cte, "mysql")
    converted = convert_sql_dialect(repaired, "mysql")
    assert "GROUP BY b.project_id)," in converted or "GROUP BY b.project_id)" in converted
    assert "GROUP BY b.project_id rev" not in converted

    # 2. Exact malformed CTE boundary from observed logs is caught with category="malformed_cte_boundary" and line/col
    malformed_cte = (
        "WITH rev AS ("
        "SELECT b.project_id, COALESCE(SUM(CASE WHEN b.booking_status != 'Cancelled' THEN b.net_booking_amount ELSE 0 END), 0) AS rev "
        "FROM booking b GROUP BY b.project_id rev), "
        "budget_agg AS (SELECT pb.project_id, SUM(pb.planned_budget) AS budget FROM project_budget pb GROUP BY pb.project_id) "
        "SELECT * FROM rev"
    )
    with pytest.raises(SQLSyntaxVerificationError) as exc_info:
        validate_sql_structure(malformed_cte)
    assert exc_info.value.category == "malformed_cte_boundary"
    assert exc_info.value.col is not None
    assert "rev" in (exc_info.value.excerpt or "")

    # 3. Truncated SQL output (unclosed paren or missing outer SELECT after CTE) is rejected with category="sql_truncated"
    truncated_sql = "WITH rev AS (SELECT b.project_id, SUM(b.net_booking_amount) FROM booking b GROUP BY b.project_id)"
    with pytest.raises(SQLSyntaxVerificationError) as trunc_info:
        validate_sql_structure(truncated_sql)
    assert trunc_info.value.category == "sql_truncated"

    unbalanced_sql = "SELECT p.project_name, SUM(b.net_booking_amount FROM project p JOIN booking b ON p.project_id = b.project_id"
    with pytest.raises(SQLSyntaxVerificationError) as unbal_info:
        validate_sql_structure(unbalanced_sql)
    assert unbal_info.value.category in {"sql_truncated", "sql_parse_error"}

    # 5. Dialect-specific syntax conversion (TOP -> LIMIT for MySQL/SQLite, LIMIT -> TOP for MSSQL)
    mssql_sql = convert_sql_dialect("SELECT project_name FROM project ORDER BY project_name LIMIT 5", "mssql")
    assert "TOP 5" in mssql_sql.upper()


def test_relationship_verification_direct_composite_multihop_and_rejections_6_through_11():
    """Tests 6-11:
    6. Verified direct foreign-key joins pass verification.
    7. Verified composite-key joins pass verification (and partial composite joins fail).
    8. Verified multi-hop joins and multi-CTE projected FK joins pass verification.
    9. Unsupported joins fail verification safely.
    10. Similar column names without verified relationship metadata fail verification.
    11. Alias resolution across CTEs and outer queries works correctly.
    """
    connector = InMemoryProjectConnector()
    base_meta = connector.get_schema_metadata()
    # Add tables for multi-hop, composite-key, and unverified same-named column tests
    base_meta["tables"]["payment_collection"] = {
        "schema": "main",
        "columns": {
            "collection_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
            "booking_id": {"type": "INTEGER", "primary_key": False, "nullable": False},
            "amount_collected": {"type": "REAL", "primary_key": False, "nullable": False},
        },
    }
    base_meta["tables"]["unit_allocation"] = {
        "schema": "main",
        "columns": {
            "project_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
            "tower_code": {"type": "TEXT", "primary_key": True, "nullable": False},
            "unit_count": {"type": "INTEGER", "primary_key": False, "nullable": False},
        },
    }
    base_meta["tables"]["tower_schedule"] = {
        "schema": "main",
        "columns": {
            "project_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
            "tower_code": {"type": "TEXT", "primary_key": True, "nullable": False},
            "completion_pct": {"type": "REAL", "primary_key": False, "nullable": True},
        },
    }
    base_meta["tables"]["marketing_audit"] = {
        "schema": "main",
        "columns": {
            "audit_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
            "project_id": {"type": "INTEGER", "primary_key": False, "nullable": False},
            "notes": {"type": "TEXT", "primary_key": False, "nullable": True},
        },
    }
    base_meta["relationships"].extend([
        {
            "from_table": "payment_collection",
            "from_columns": ["booking_id"],
            "to_table": "booking",
            "to_columns": ["booking_id"],
            "verified": True,
            "evidence": "foreign_key",
        },
        {
            "from_table": "unit_allocation",
            "from_columns": ["project_id", "tower_code"],
            "to_table": "tower_schedule",
            "to_columns": ["project_id", "tower_code"],
            "verified": True,
            "evidence": "composite_foreign_key",
        },
        # Note: marketing_audit intentionally has NO verified relationship despite having a `project_id` column!
    ])
    schema = {"sql": {"databases": {"db_main": base_meta}}, "excel": {}}
    verifier = SQLVerifier()

    # 6. Verified direct FK join passes
    q_direct = SQLQuery(
        database_id="db_main",
        sql="SELECT p.project_name, SUM(b.net_booking_amount) AS total_rev FROM project p JOIN booking b ON p.project_id = b.project_id GROUP BY p.project_name",
        parameters=[],
    )
    v_direct = verifier.verify(q_direct, schema)
    assert v_direct.source_id == "db_main"

    # 7. Verified composite-key join passes when both columns are joined, and fails when only one column is joined
    q_composite_ok = SQLQuery(
        database_id="db_main",
        sql=(
            "SELECT ua.tower_code, ua.unit_count, ts.completion_pct "
            "FROM unit_allocation ua JOIN tower_schedule ts "
            "ON ua.project_id = ts.project_id AND ua.tower_code = ts.tower_code"
        ),
        parameters=[],
    )
    verifier.verify(q_composite_ok, schema)

    q_composite_partial = SQLQuery(
        database_id="db_main",
        sql=(
            "SELECT ua.tower_code, ua.unit_count, ts.completion_pct "
            "FROM unit_allocation ua JOIN tower_schedule ts "
            "ON ua.project_id = ts.project_id"
        ),
        parameters=[],
    )
    with pytest.raises(RelationshipVerificationError):
        verifier.verify(q_composite_partial, schema)

    # 8 & 11. Multi-hop join (project -> booking -> payment_collection) and multi-CTE join reusing alias `b` across CTEs
    q_multihop_cte = SQLQuery(
        database_id="db_main",
        sql=(
            "WITH rev AS ("
            "SELECT b.project_id, SUM(pc.amount_collected) AS collected "
            "FROM booking b JOIN payment_collection pc ON b.booking_id = pc.booking_id "
            "GROUP BY b.project_id"
            "), budget_agg AS ("
            "SELECT b.project_id, SUM(b.planned_budget) AS budget "
            "FROM project_budget b GROUP BY b.project_id"
            ") "
            "SELECT p.project_name, r.collected, ba.budget "
            "FROM project p "
            "JOIN rev r ON p.project_id = r.project_id "
            "JOIN budget_agg ba ON p.project_id = ba.project_id"
        ),
        parameters=[],
    )
    v_cte = verifier.verify(q_multihop_cte, schema)
    assert v_cte.raw_sql == q_multihop_cte.sql

    # 9. Unsupported join on non-FK columns between verified tables fails verification
    q_wrong_cols = SQLQuery(
        database_id="db_main",
        sql="SELECT p.project_name FROM project p JOIN booking b ON p.project_id = b.booking_id",
        parameters=[],
    )
    with pytest.raises(RelationshipVerificationError):
        verifier.verify(q_wrong_cols, schema)

    # 10. Similar column names (`project_id`) on `marketing_audit` without a verified relationship fails verification
    q_unverified_table = SQLQuery(
        database_id="db_main",
        sql="SELECT p.project_name, ma.notes FROM project p JOIN marketing_audit ma ON p.project_id = ma.project_id",
        parameters=[],
    )
    with pytest.raises(RelationshipVerificationError):
        verifier.verify(q_unverified_table, schema)


def test_sql_repair_diagnostics_no_unverified_execution_and_immutable_snapshot_12_through_14(monkeypatch, tmp_path, caplog):
    """Tests 12-14 & Performance Diagnostics:
    12. Repair attempts receive structured information (`repair_context`) about the previous failure and fix it.
    13. Failed verification never executes SQL against the database.
    14. Retries use the exact same immutable schema snapshot (`schema_snapshot_resolved`).
    Also verifies all 20 required `atlas.performance` log events are emitted across the lifecycle.
    """
    _, _ = _configure_cache_paths(monkeypatch, tmp_path)
    connector = InMemoryProjectConnector()
    invalidate_cached_sql_schema(connector)
    qwen = CountingQwen()

    captured_sql_requests: list[dict] = []

    class RepairingSQLProvider:
        model = "gemini-repair-test"

        def generate_json(self, system, user):
            payload = json.loads(user)
            captured_sql_requests.append(payload)
            if len(captured_sql_requests) == 1:
                # Attempt 1: emit unverified join to trigger RelationshipVerificationError
                return {
                    "source_id": "db_main",
                    "sql": "SELECT p.project_name FROM project p JOIN booking b ON p.project_id = b.booking_id",
                    "parameters": [],
                }
            # Attempt 2: inspect repair_context and fix the join condition
            rc = payload.get("repair_context") or {}
            assert rc.get("error_category") == "relationship_verification_error"
            assert "SELECT p.project_name FROM project p JOIN booking b ON p.project_id = b.booking_id" in rc.get("previous_sql", "")
            assert len(rc.get("verified_relationships") or []) >= 2
            return {
                "source_id": "db_main",
                "sql": "SELECT p.project_name, SUM(b.net_booking_amount) AS rev FROM project p JOIN booking b ON p.project_id = b.project_id GROUP BY p.project_name",
                "parameters": [],
            }

    caplog.set_level(logging.INFO, logger="atlas.performance")
    agent = _wire_agent_with_fakes(
        DataAgent(sql_connectors={"db_main": connector}, authorization_context="user_1"),
        qwen,
        RepairingSQLProvider(),
    )

    # First ask: cold cache -> builds & persists schema, runs attempt 1 (fails verification), runs attempt 2 (repairs & executes)
    _, result, timing = agent.ask("Show realized revenue by project", authorization="user_1")
    assert not result.get("error")
    assert len(captured_sql_requests) == 2

    # 13. Failed verification on attempt 1 NEVER executed against the database; only attempt 2 executed
    assert len(connector.executed_queries) == 1
    assert "p.project_id = b.project_id" in connector.executed_queries[0]

    # 14. Both attempts received the exact same immutable sql_generation_schema snapshot
    assert captured_sql_requests[0]["sql_generation_schema"] == captured_sql_requests[1]["sql_generation_schema"]
    # And prompt payload does not duplicate tables inside `sources`
    assert "tables" not in captured_sql_requests[0]["sources"][0]

    # Second ask: hits persisted/in-memory cache; also test that a provider returning identical invalid SQL stops immediately
    class IdenticalInvalidSQLProvider:
        model = "gemini-bad-test"
        calls = 0

        def generate_json(self, system, user):
            self.calls += 1
            return {
                "source_id": "db_main",
                "sql": "SELECT p.project_name FROM project p JOIN booking b ON p.project_id = b.booking_id",
                "parameters": [],
            }

    bad_provider = IdenticalInvalidSQLProvider()
    agent.pipeline.sql_provider = bad_provider
    agent.pipeline.generator = GeminiSQLGenerator(bad_provider)
    _, fail_res, fail_timing = agent.ask("Trigger identical invalid SQL retry guard", authorization="user_1")
    assert fail_res.get("error")
    # Stops at attempt 2 as soon as identical invalid SQL is detected, never executing against DB
    assert bad_provider.calls == 2
    assert len(connector.executed_queries) == 1

    # Refresh once with unchanged schema (logs schema_cache_hit, schema_fingerprint_match, schema_refresh_skipped)
    agent.refresh_schema(enrich=True)

    # Trigger a small structural change so `schema_fingerprint_changed` is also logged in caplog
    connector.schema_meta["tables"]["project"]["columns"]["remarks"] = {"type": "TEXT", "primary_key": False, "nullable": True}
    agent.refresh_schema(enrich=True)

    # Verify all 20 required atlas.performance log events were emitted
    log_text = "\n".join(record.getMessage() for record in caplog.records if record.name == "atlas.performance")
    required_events = [
        "schema_cache_loaded",
        "schema_cache_hit",
        "schema_cache_miss",
        "schema_fingerprint_match",
        "schema_fingerprint_changed",
        "schema_refresh_started",
        "schema_refresh_completed",
        "schema_refresh_skipped",
        "qwen_schema_generation_started",
        "qwen_schema_generation_completed",
        "schema_snapshot_resolved",
        "sql_generation_started",
        "sql_generation_completed",
        "sql_parse_started",
        "sql_parse_completed",
        "sql_verification_started",
        "sql_verification_completed",
        "sql_repair_started",
        "sql_repair_completed",
        "schema_rebuild_reason",
    ]
    for event_name in required_events:
        assert event_name in log_text, f"Missing required atlas.performance log event: {event_name}"


def test_integration_performance_and_call_count_verification(monkeypatch, tmp_path):
    """Repeatable integration benchmark measuring actual wall-clock durations and Qwen schema call counts:
    - Initial schema generation duration vs cached startup/schema load duration
    - GET /api/schema?refresh=true duration when unchanged
    - Question execution duration with cached schema
    - Retry/repair duration and per-attempt metrics
    - Zero Qwen schema-understanding calls across cached startup, refresh, questions, and SQL retries
    """
    _, sql_gen_path = _configure_cache_paths(monkeypatch, tmp_path)
    connector = InMemoryProjectConnector()
    invalidate_cached_sql_schema(connector)

    qwen = CountingQwen()
    orig_gen = qwen.generate_json

    def timed_qwen(system, user):
        if "schema evidence builder" in system or "EXISTING database schema identifiers" in system:
            time.sleep(0.04)  # Simulate local Qwen schema inference cost
        return orig_gen(system, user)

    qwen.generate_json = timed_qwen
    sql_call_idx = {"n": 0}

    class BenchmarkSQLProvider:
        model = "gemini-bench"

        def generate_json(self, system, user):
            sql_call_idx["n"] += 1
            if sql_call_idx["n"] == 3:
                return {
                    "source_id": "db_main",
                    "sql": (
                        "WITH rev AS (SELECT b.project_id, SUM(b.net_booking_amount) AS rev_amt "
                        "FROM booking b GROUP BY b.project_id rev) SELECT * FROM rev"
                    ),
                    "parameters": [],
                }
            return {
                "source_id": "db_main",
                "sql": (
                    "WITH rev AS (SELECT b.project_id, SUM(b.net_booking_amount) AS rev_amt "
                    "FROM booking b GROUP BY b.project_id), "
                    "budget_agg AS (SELECT pb.project_id, SUM(pb.planned_budget) AS bud_amt "
                    "FROM project_budget pb GROUP BY pb.project_id) "
                    "SELECT p.project_name, r.rev_amt, ba.bud_amt "
                    "FROM project p JOIN rev r ON p.project_id = r.project_id "
                    "JOIN budget_agg ba ON p.project_id = ba.project_id"
                ),
                "parameters": [],
            }

    # 1. Initial cold-cache build
    t0 = time.perf_counter()
    agent_cold = _wire_agent_with_fakes(
        DataAgent(sql_connectors={"db_main": connector}, authorization_context="bench_user"),
        qwen,
        BenchmarkSQLProvider(),
    )
    agent_cold.build_schema_context(enrich=True)
    initial_build_ms = (time.perf_counter() - t0) * 1000
    initial_qwen_calls = qwen.total_schema_calls
    assert initial_qwen_calls == 2
    assert sql_gen_path.is_file()

    # 2. Cached startup load (new DataAgent instance)
    t0 = time.perf_counter()
    agent_warm = _wire_agent_with_fakes(
        DataAgent(sql_connectors={"db_main": connector}, authorization_context="bench_user"),
        qwen,
        BenchmarkSQLProvider(),
    )
    agent_warm.build_schema_context(enrich=True)
    cached_startup_ms = (time.perf_counter() - t0) * 1000
    startup_qwen_calls = qwen.total_schema_calls - initial_qwen_calls
    assert startup_qwen_calls == 0
    assert cached_startup_ms < initial_build_ms * 0.25

    # 3. GET /api/schema?refresh=true when physical schema is unchanged
    t0 = time.perf_counter()
    agent_warm.refresh_schema(enrich=True)
    refresh_unchanged_ms = (time.perf_counter() - t0) * 1000
    refresh_qwen_calls = qwen.total_schema_calls - initial_qwen_calls
    assert refresh_qwen_calls == 0

    # 4. Question 1 & Question 2 execution with cached schema
    t0 = time.perf_counter()
    _, res_q1, timing_q1 = agent_warm.ask("Compare realized revenue vs planned budget by project", authorization="bench_user")
    q1_ms = (time.perf_counter() - t0) * 1000
    assert not res_q1.get("error")
    assert (qwen.total_schema_calls - initial_qwen_calls) == 0

    t0 = time.perf_counter()
    _, res_q2, timing_q2 = agent_warm.ask("Show realized revenue and budget comparison again", authorization="bench_user")
    q2_ms = (time.perf_counter() - t0) * 1000
    assert not res_q2.get("error")
    assert timing_q2["schema_resolution_mode"] == "in_memory_snapshot"
    assert (qwen.total_schema_calls - initial_qwen_calls) == 0

    # 5. Question 3 with malformed CTE on attempt 1 -> targeted repair on attempt 2
    t0 = time.perf_counter()
    _, res_retry, timing_retry = agent_warm.ask("Compare revenue and budget with retry repair", authorization="bench_user")
    retry_ms = (time.perf_counter() - t0) * 1000
    assert not res_retry.get("error")
    assert timing_retry["sql_generation_attempts"] == 2
    assert len(timing_retry["sql_attempt_metrics"]) == 2
    assert timing_retry["sql_attempt_metrics"][0]["error_category"] == "malformed_cte_boundary"
    assert timing_retry["sql_attempt_metrics"][1]["status"] == "executed"
    assert (qwen.total_schema_calls - initial_qwen_calls) == 0

    print(
        f"\n[BENCHMARK] initial_build={initial_build_ms:.2f}ms (qwen_calls={initial_qwen_calls}) | "
        f"cached_startup={cached_startup_ms:.2f}ms (qwen_calls=0) | "
        f"refresh_unchanged={refresh_unchanged_ms:.2f}ms (qwen_calls=0) | "
        f"question_1={q1_ms:.2f}ms (qwen_calls=0) | "
        f"question_2={q2_ms:.2f}ms (qwen_calls=0) | "
        f"retry_repair={retry_ms:.2f}ms (qwen_calls=0, attempts={timing_retry['sql_generation_attempts']})"
    )

