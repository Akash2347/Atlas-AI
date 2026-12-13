"""Tests for Part 1 (Backend Schema Enrichment Layer) and Part 2 (Functional SQL Viewer)."""
from __future__ import annotations

import copy
from datetime import date, datetime
from decimal import Decimal
import json
import sqlite3

import pandas as pd
import pytest

from agent.compilation.model_sql import generate_verified_sql
from agent.gemini_qwen_pipeline import (
    AtlasPipeline,
    DynamicSchemaBuilder,
    GeminiSQLGenerator,
    build_sql_generation_schema,
)
import agent.gemini_qwen_pipeline as pipeline_module
from agent.schema_understanding import SchemaUnderstanding
from agent.sql_dialect import render_executable_sql
from execution.sql_executor import SQLExecutor
from agent.schemas import SQLQuery
from web_api.formatters import public_result, public_schema


class EnrichingOllama:
    def __init__(self, descriptions_by_col: dict[str, str] | None = None):
        self.calls = []
        self.descriptions_by_col = descriptions_by_col or {}

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        request = json.loads(kwargs["messages"][1]["content"])
        tables = {}
        for table_name, meta in (request.get("tables") or {}).items():
            cols = {}
            for col_name in (meta.get("columns") or {}):
                cols[col_name] = self.descriptions_by_col.get(
                    col_name, f"tentative semantic role for {col_name}"
                )
            cols["invented_column_xyz"] = "should be rejected"
            tables[table_name] = {"columns": cols}
        tables["invented_table_xyz"] = {"columns": {"fake_id": "should be rejected"}}
        return {"message": {"content": json.dumps({"tables": tables})}}


def _booking_schema():
    return {
        "sql": {
            "databases": {
                "mssql_source": {
                    "label": "Bookings DB",
                    "dialect": "mssql",
                    "parameter_style": "named",
                    "tables": {
                        "bookings": {
                            "description": "Existing table description for bookings.",
                            "schema": "dbo",
                            "columns": {
                                "booking_id": {
                                    "type": "INT",
                                    "primary_key": True,
                                    "pk": True,
                                    "nullable": False,
                                    "sample_values": [101, 102],
                                },
                                "total_booking_value": {
                                    "type": "DECIMAL(18,2)",
                                    "primary_key": False,
                                    "nullable": False,
                                },
                                "amount_received": {
                                    "type": "DECIMAL(18,2)",
                                    "primary_key": False,
                                    "nullable": True,
                                },
                                "amount_outstanding": {
                                    "type": "DECIMAL(18,2)",
                                    "primary_key": False,
                                    "nullable": True,
                                },
                                "refund_amount": {
                                    "type": "DECIMAL(18,2)",
                                    "primary_key": False,
                                    "nullable": True,
                                },
                                "cancellation_amount": {
                                    "type": "DECIMAL(18,2)",
                                    "primary_key": False,
                                    "nullable": True,
                                },
                                "customer_id": {
                                    "type": "INT",
                                    "primary_key": False,
                                    "nullable": False,
                                },
                            },
                        },
                        "customers": {
                            "description": "Customer master records.",
                            "schema": "dbo",
                            "columns": {
                                "customer_id": {
                                    "type": "INT",
                                    "primary_key": True,
                                    "pk": True,
                                    "nullable": False,
                                    "sample_values": ["PRIVATE_CUSTOMER"],
                                },
                            },
                        },
                    },
                    "relationships": [
                        {
                            "from_table": "bookings",
                            "from_columns": ["customer_id"],
                            "to_table": "customers",
                            "to_columns": ["customer_id"],
                            "verified": True,
                            "evidence": "foreign_key",
                        }
                    ],
                }
            }
        },
        "excel": {},
    }


def test_part1_frontend_schema_unchanged_and_enriched_schema_separate(tmp_path):
    """Tests 1, 2, 3, 4, 5: Frontend schema unchanged; backend enriched schema has column descriptions,
    exact physical types, table descriptions, relationships, and rejects invented identifiers."""
    schema = _booking_schema()
    original_snapshot = copy.deepcopy(schema)
    public_before = public_schema(schema)

    fake_ollama = EnrichingOllama({
        "booking_id": "Unique identifier for the booking record",
        "total_booking_value": "Total contracted value of the booking",
        "amount_received": "Payment amount actually received from the customer",
        "amount_outstanding": "Remaining balance still outstanding on the booking",
        "refund_amount": "Amount refunded to the customer",
        "cancellation_amount": "Charge or value associated with booking cancellation",
        "customer_id": "Foreign key identifier referencing the customer",
    })
    analyzer = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        ollama_client=fake_ollama,
        cache_path=tmp_path / "schema.jsonl",
        sql_generation_schema_path=tmp_path / "sql_generation_schema.json",
    )

    sql_generation_schema = analyzer.build_sql_generation_schema(schema)

    # 1. Existing frontend schema and original schema dict remain completely unchanged
    assert schema == original_snapshot
    public_after = public_schema(schema)
    assert public_after == public_before
    for col_meta in public_after["sql"]["mssql_source"]["tables"]["bookings"]["columns"].values():
        assert "description" not in col_meta
        assert "hint" not in col_meta

    # 2 & 3. Enriched schema contains column descriptions AND preserves actual physical types/constraints
    enriched_bookings = sql_generation_schema["sql"]["databases"]["mssql_source"]["tables"]["bookings"]
    assert enriched_bookings["description"] == "Existing table description for bookings."
    assert enriched_bookings["columns"]["booking_id"]["type"] == "INT"
    assert enriched_bookings["columns"]["booking_id"]["primary_key"] is True
    assert enriched_bookings["columns"]["booking_id"]["nullable"] is False
    assert enriched_bookings["columns"]["booking_id"]["description"] == "Unique identifier for the booking record"

    assert enriched_bookings["columns"]["total_booking_value"]["type"] == "DECIMAL(18,2)"
    assert enriched_bookings["columns"]["total_booking_value"]["description"] == "Total contracted value of the booking"
    assert enriched_bookings["columns"]["amount_received"]["description"] == "Payment amount actually received from the customer"
    assert enriched_bookings["columns"]["amount_outstanding"]["description"] == "Remaining balance still outstanding on the booking"
    assert enriched_bookings["columns"]["refund_amount"]["description"] == "Amount refunded to the customer"
    assert enriched_bookings["columns"]["cancellation_amount"]["description"] == "Charge or value associated with booking cancellation"

    # 4 & 5. Invented tables/columns rejected; relationships & evidence preserved; no sample values leaked
    assert "invented_table_xyz" not in sql_generation_schema["sql"]["databases"]["mssql_source"]["tables"]
    assert "invented_column_xyz" not in enriched_bookings["columns"]
    assert "sample_values" not in json.dumps(sql_generation_schema)
    assert "PRIVATE_CUSTOMER" not in json.dumps(fake_ollama.calls)

    rels = sql_generation_schema["sql"]["databases"]["mssql_source"]["relationships"]
    assert len(rels) == 1
    assert rels[0]["from_table"] == "bookings"
    assert rels[0]["to_table"] == "customers"
    assert rels[0]["verified"] is True
    assert rels[0]["evidence"] == "foreign_key"


def test_part1_caching_invalidation_and_dynamic_sources(tmp_path):
    """Tests 6, 7, 8, 9: Cache reuse, schema/model change invalidation, multi-source (MSSQL, MySQL, Excel),
    and graceful fallback when descriptions are missing."""
    cache_file = tmp_path / "cache.jsonl"
    json_file = tmp_path / "sql_generation_schema.json"
    fake = EnrichingOllama({"col_a": "Tentative metric A"})
    analyzer = SchemaUnderstanding(model="qwen-v1", ollama_client=fake, cache_path=cache_file, sql_generation_schema_path=json_file)

    multi_schema = {
        "sql": {
            "databases": {
                "mssql_db": {
                    "dialect": "mssql",
                    "tables": {"t1": {"description": "MSSQL Table", "columns": {"col_a": {"type": "MONEY", "nullable": True}}}},
                    "relationships": [],
                },
                "mysql_db": {
                    "dialect": "mysql",
                    "tables": {"t2": {"description": "MySQL Table", "columns": {"col_b": {"type": "VARCHAR(64)", "nullable": False}}}},
                    "relationships": [],
                },
            }
        },
        "excel": {
            "sheet_1": {
                "columns": {"Sheet Revenue": {"type": "float64"}},
                "sample_rows": [{"Sheet Revenue": 99999}],
            }
        },
    }

    first = analyzer.build_sql_generation_schema(multi_schema)
    assert len(fake.calls) == 3  # mssql_db, mysql_db, excel sheet_1
    assert first["sql"]["databases"]["mssql_db"]["tables"]["t1"]["columns"]["col_a"]["description"] == "Tentative metric A"
    assert first["sql"]["databases"]["mysql_db"]["tables"]["t2"]["columns"]["col_b"]["type"] == "VARCHAR(64)"
    assert first["excel"]["sheet_1"]["columns"]["Sheet Revenue"]["description"] == "tentative semantic role for Sheet Revenue"
    assert "99999" not in json.dumps(fake.calls)

    # 6. Cached descriptions are reused without re-calling model
    second = analyzer.build_sql_generation_schema(multi_schema)
    assert len(fake.calls) == 3
    assert second == first

    # 7. Schema change invalidates stale descriptions for the modified source
    multi_schema["sql"]["databases"]["mysql_db"]["tables"]["t2"]["columns"]["new_col"] = {"type": "INT"}
    third = analyzer.build_sql_generation_schema(multi_schema)
    assert len(fake.calls) == 4
    assert "description" in third["sql"]["databases"]["mysql_db"]["tables"]["t2"]["columns"]["new_col"]

    # 9. Missing descriptions / model unavailability falls back safely to physical schema
    class OfflineOllama:
        def chat(self, **kwargs):
            raise ConnectionError("Ollama unavailable")

    fallback_analyzer = SchemaUnderstanding(
        model="qwen-offline",
        ollama_client=OfflineOllama(),
        cache_path=tmp_path / "empty.jsonl",
        sql_generation_schema_path=tmp_path / "empty_sql_gen.json",
    )
    fallback_schema = fallback_analyzer.build_sql_generation_schema(multi_schema)
    assert fallback_schema["sql"]["databases"]["mssql_db"]["tables"]["t1"]["columns"]["col_a"]["type"] == "MONEY"
    assert "description" not in fallback_schema["sql"]["databases"]["mssql_db"]["tables"]["t1"]["columns"]["col_a"]


def test_part1_sql_generation_receives_enriched_schema_not_frontend_schema(monkeypatch, tmp_path):
    """Test 10: Verify SQL generation receives sql_generation_schema with column descriptions,
    while public_schema (frontend representation) does not."""
    monkeypatch.setattr(pipeline_module, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "cache.json"))
    monkeypatch.setattr(pipeline_module, "SQL_GENERATION_SCHEMA_PATH", str(tmp_path / "sql_generation_schema.json"))

    class DualQwen:
        model = "qwen-local"
        def generate_json(self, system, user):
            if "schema evidence builder" in system:
                return {"hints": {"mssql_source": {"tables": {"bookings": {"description": "Advisory table summary."}}}}, "unresolved": []}
            if "EXISTING database schema identifiers" in system:
                chunk = json.loads(user)
                return {
                    "tables": {
                        t: {
                            "columns": {
                                c: f"Semantic hint for {c}" for c in meta["columns"]
                            }
                        }
                        for t, meta in chunk["tables"].items()
                    }
                }
            return {"answer": "Total received is 500.", "description": "Summary.", "visualization": {"recommended": False}}

    captured_prompts = []

    class CapturingSQLProvider:
        model = "sql-gen-test"
        def generate_json(self, system, user):
            payload = json.loads(user)
            captured_prompts.append(payload)
            return {
                "source_id": "mssql_source",
                "sql": "SELECT SUM(amount_received) AS received FROM bookings",
                "parameters": [],
            }

    class BookingConnector:
        connection_id = "mssql_source"
        database_name = "bookings_db"
        label = "Bookings DB"
        dialect = "sqlite"
        parameter_style = "named"

        def __init__(self):
            self.conn = sqlite3.connect(":memory:")
            self.conn.execute(
                "CREATE TABLE bookings (booking_id INT PRIMARY KEY, total_booking_value REAL, amount_received REAL, amount_outstanding REAL, refund_amount REAL, cancellation_amount REAL, customer_id INT)"
            )
            self.conn.execute("CREATE TABLE customers (customer_id INT PRIMARY KEY)")
            self.conn.execute("INSERT INTO customers VALUES (1)")
            self.conn.execute("INSERT INTO bookings VALUES (1, 1000, 500, 500, 0, 0, 1)")
            self.conn.commit()

        def get_schema_metadata(self):
            return _booking_schema()["sql"]["databases"]["mssql_source"] | {"dialect": "sqlite"}

        def iter_select(self, sql, params=None, *, batch_size=None):
            cur = self.conn.execute(sql, {f"p{i}": v for i, v in enumerate(params or [])})
            cols = [d[0] for d in cur.description]
            while rows := cur.fetchmany(batch_size or 100):
                yield {"columns": cols, "rows": [dict(zip(cols, r)) for r in rows]}

    connector = BookingConnector()
    schema = _booking_schema()
    schema["sql"]["databases"]["mssql_source"]["dialect"] = "sqlite"

    pipeline = AtlasPipeline({"mssql_source": connector}, {}, qwen=DualQwen(), gemini=CapturingSQLProvider())
    _, result, _ = pipeline.run("How much payment was actually received?", schema, owner="u1", scope="c1")

    assert len(captured_prompts) == 1
    sent_payload = captured_prompts[0]
    assert "sql_generation_schema" in sent_payload
    sent_cols = sent_payload["sql_generation_schema"]["sql"]["databases"]["mssql_source"]["tables"]["bookings"]["columns"]
    assert sent_cols["amount_received"]["description"] == "Semantic hint for amount_received"
    assert sent_cols["total_booking_value"]["description"] == "Semantic hint for total_booking_value"

    # Frontend public_schema must NOT contain column descriptions
    frontend_schema = public_schema(schema)
    assert "description" not in frontend_schema["sql"]["mssql_source"]["tables"]["bookings"]["columns"]["amount_received"]


def test_part2_executable_sql_rendering_dialects_and_parameters():
    """Tests 4, 5, 6, 7: Executable SQL rendering for SQL Server (T-SQL) and MySQL, type-aware escaping,
    quotes, numbers, dates, booleans, NULLs, and safe fallback when conversion is not possible."""
    # SQL Server (T-SQL) with strings (including single quotes), ints, decimals, dates, booleans, NULL
    tsql_query = (
        "SELECT TOP 10 project_name, SUM(amount_received) AS total_received\n"
        "FROM [dbo].[bookings]\n"
        "WHERE project_name = :p0\n"
        "  AND booking_date >= :p1\n"
        "  AND is_active = :p2\n"
        "  AND min_amount >= :p3\n"
        "  AND deleted_at IS :p4\n"
        "GROUP BY project_name\n"
        "ORDER BY total_received DESC"
    )
    params = ["O'Reilly's Tower", date(2026, 1, 15), True, Decimal("12500.75"), None]
    rendered_tsql = render_executable_sql(tsql_query, params, dialect="mssql", parameter_style="named")
    assert rendered_tsql["is_parameterized"] is True
    assert rendered_tsql["standalone_executable"] is True
    exec_sql = rendered_tsql["executable_sql"]
    assert "'O''Reilly''s Tower'" in exec_sql
    assert "'2026-01-15'" in exec_sql
    assert "is_active = 1" in exec_sql
    assert "12500.75" in exec_sql
    assert "deleted_at IS NULL" in exec_sql
    assert ":p0" not in exec_sql

    # Never corrupt placeholder-like text inside quoted string literals
    literal_with_placeholder = "SELECT * FROM bookings WHERE note = ':p0 literal' AND status = :p0"
    rendered_literal = render_executable_sql(literal_with_placeholder, ["Confirmed"], dialect="mssql", parameter_style="named")
    assert rendered_literal["standalone_executable"] is True
    assert "note = ':p0 literal'" in rendered_literal["executable_sql"]
    assert "status = 'Confirmed'" in rendered_literal["executable_sql"]

    # MySQL syntax and escaping (backslashes, quotes, booleans, LIMIT)
    mysql_query = "SELECT `customer_name`, `total` FROM `orders` WHERE `customer_name` = :p0 AND `paid` = :p1 LIMIT 5"
    rendered_mysql = render_executable_sql(mysql_query, [r"A\B 'Quote'", False], dialect="mysql", parameter_style="named")
    assert rendered_mysql["standalone_executable"] is True
    assert "`customer_name`" in rendered_mysql["executable_sql"]
    assert "LIMIT 5" in rendered_mysql["executable_sql"]
    assert "'A\\\\B ''Quote'''" in rendered_mysql["executable_sql"]
    assert "`paid` = FALSE" in rendered_mysql["executable_sql"]

    # Unsafe / unconvertible parameter falls back cleanly with conversion_note
    unconvertible = render_executable_sql("SELECT * FROM orders WHERE id = :p0", [float("nan")], dialect="mssql")
    assert unconvertible["standalone_executable"] is False
    assert unconvertible["executable_sql"] is None
    assert unconvertible["is_parameterized"] is True
    assert "parameter values" in (unconvertible["conversion_note"] or "").lower()


def test_part2_pipeline_retains_final_verified_sql_and_rejects_failed_or_excel_sql(monkeypatch, tmp_path):
    """Tests 2, 8, 10: Pipeline returns final verified SQL (after repair), never exposes failed SQL,
    and does not fabricate SQL for Excel/CSV results."""
    monkeypatch.setattr(pipeline_module, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "cache.json"))
    monkeypatch.setattr(pipeline_module, "SQL_GENERATION_SCHEMA_PATH", str(tmp_path / "sql_generation_schema.json"))
    class RepairingSQLProvider:
        def __init__(self):
            self.attempt = 0

        def generate_json(self, system, user):
            self.attempt += 1
            if self.attempt == 1:
                # First attempt references nonexistent column -> fails verification
                return {
                    "source_id": "db1",
                    "sql": "SELECT unverified_first_attempt_col FROM sales WHERE region = :p0",
                    "parameters": ["South"],
                }
            return {
                "source_id": "db1",
                "sql": "SELECT region, SUM(revenue) AS total_revenue FROM sales WHERE region = :p0 GROUP BY region",
                "parameters": ["South"],
            }

    class DummyQwen:
        def generate_json(self, system, user):
            if "schema evidence" in system:
                return {"hints": {}, "unresolved": []}
            if "EXISTING database schema identifiers" in system:
                return {"tables": {}}
            return {"answer": "South revenue is 300.", "description": "Grouped by region.", "visualization": {"recommended": False}}

    class SalesConnector:
        connection_id = "db1"
        database_name = "sales_db"
        label = "Sales DB"
        dialect = "sqlite"
        parameter_style = "named"

        def __init__(self):
            self.conn = sqlite3.connect(":memory:")
            self.conn.execute("CREATE TABLE sales (region TEXT, revenue INTEGER)")
            self.conn.executemany("INSERT INTO sales VALUES (?, ?)", [("South", 100), ("South", 200), ("North", 50)])
            self.conn.commit()

        def get_schema_metadata(self):
            return {
                "tables": {"sales": {"columns": {"region": {"type": "TEXT"}, "revenue": {"type": "INTEGER"}}}},
                "relationships": [],
                "dialect": "sqlite",
                "parameter_style": "named",
            }

        def iter_select(self, sql, params=None, *, batch_size=None):
            cur = self.conn.execute(sql, {f"p{i}": v for i, v in enumerate(params or [])})
            cols = [d[0] for d in cur.description]
            while rows := cur.fetchmany(batch_size or 100):
                yield {"columns": cols, "rows": [dict(zip(cols, r)) for r in rows]}

    conn = SalesConnector()
    schema = {"sql": {"databases": {"db1": conn.get_schema_metadata()}}, "excel": {}}
    pipeline = AtlasPipeline({"db1": conn}, {}, qwen=DummyQwen(), gemini=RepairingSQLProvider())
    _, result, _ = pipeline.run("Revenue for South", schema)
    pub = public_result(result)

    assert "unverified_first_attempt_col" not in (pub["sql"] or "")
    assert "SELECT region, SUM(revenue) AS total_revenue FROM sales" in (pub["sql"] or "")
    assert pub["executable_sql"] == "SELECT region, SUM(revenue) AS total_revenue FROM sales WHERE region = 'South' GROUP BY region"
    assert pub["sql_parameters"] == ["South"]
    assert pub["sql_is_parameterized"] is True
    assert pub["sql_standalone_executable"] is True

    # Failed workflow never exposes failed SQL in public_result
    class AlwaysInvalidProvider:
        def generate_json(self, system, user):
            return {"source_id": "db1", "sql": "SELECT nonexistent_col FROM sales", "parameters": []}

    failed_pipeline = AtlasPipeline({"db1": conn}, {}, qwen=DummyQwen(), gemini=AlwaysInvalidProvider())
    _, failed_result, _ = failed_pipeline.run("Bad query", schema)
    failed_pub = public_result(failed_result)
    assert failed_pub["sql"] is None
    assert failed_pub["executable_sql"] is None

    # Excel/CSV operation does not fabricate or expose SQL
    class ExcelProvider:
        def generate_json(self, system, user):
            return {"source_id": "sheet1", "sql": 'SELECT region, SUM(revenue) AS total FROM "sheet1" GROUP BY region', "parameters": []}

    df = pd.DataFrame({"region": ["South", "North"], "revenue": [300, 150]})
    excel_schema = {"sql": {"databases": {}}, "excel": {"sheet1": {"source": "sheet1", "type": "spreadsheet", "columns": {"region": {"type": "str"}, "revenue": {"type": "int64"}}}}}
    excel_pipeline = AtlasPipeline({}, {"sheet1": df}, qwen=DummyQwen(), gemini=ExcelProvider())
    _, excel_result, _ = excel_pipeline.run("Revenue by region", excel_schema)
    excel_pub = public_result(excel_result)
    assert excel_pub["source_kind"] == "spreadsheet"
    assert excel_pub["sql"] is None
    assert excel_pub["executable_sql"] is None
