"""Tests for Part 1 (Question-driven Result Interpretation) and Part 2 (Persistent sql_generation_schema.json)."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sqlite3

import pytest

from agent.gemini_qwen_pipeline import AtlasPipeline, ResultInterpreter
import agent.gemini_qwen_pipeline as pipeline_module
from agent.schema_understanding import SchemaUnderstanding
from agent.schemas import SQLQuery
from web_api.formatters import deterministic_answer, format_answer, public_schema


# ============================================================
# PART 1 — NATURAL-LANGUAGE INTERPRETATION TESTS
# ============================================================

def test_interp_1_bsp_comparison_ignores_project_ids():
    """1. BSP comparison where project IDs are present (including in profile groups) but not requested."""
    rows = [
        {
            "project_id": 15,
            "project_name": "Hillcrest Gardens",
            "launch_bsp": 4200,
            "current_bsp": 5460,
            "percentage_increase": 30.0,
            "actual_avg_booking_bsp": 5180,
        },
        {
            "project_id": 1,
            "project_name": "Greenwood Enclave",
            "launch_bsp": 3800,
            "current_bsp": 4370,
            "percentage_increase": 15.0,
            "actual_avg_booking_bsp": 4210,
        },
        {
            "project_id": 8,
            "project_name": "Magnolia Crest",
            "launch_bsp": 6000,
            "current_bsp": 7500,
            "percentage_increase": 25.0,
            "actual_avg_booking_bsp": 7320,
        },
    ]
    # Even if an old or raw profile has project_id in groups/sums, deterministic_answer must NEVER pick project_id
    result = {
        "columns": list(rows[0].keys()),
        "rows": rows,
        "row_count": len(rows),
        "total_row_count": len(rows),
        "profile": {
            "columns": {
                "project_id": {"min": 1, "max": 15, "null_count": 0},
                "launch_bsp": {"min": 3800, "max": 6000, "null_count": 0},
                "current_bsp": {"min": 4370, "max": 7500, "null_count": 0},
                "percentage_increase": {"min": 15.0, "max": 30.0, "null_count": 0},
                "actual_avg_booking_bsp": {"min": 4210, "max": 7320, "null_count": 0},
            },
            "groups": {
                "project_name": [
                    {"value": "Hillcrest Gardens", "count": 1, "sums": {"project_id": 15, "launch_bsp": 4200, "current_bsp": 5460, "percentage_increase": 30.0, "actual_avg_booking_bsp": 5180}},
                    {"value": "Greenwood Enclave", "count": 1, "sums": {"project_id": 1, "launch_bsp": 3800, "current_bsp": 4370, "percentage_increase": 15.0, "actual_avg_booking_bsp": 4210}},
                    {"value": "Magnolia Crest", "count": 1, "sums": {"project_id": 8, "launch_bsp": 6000, "current_bsp": 7500, "percentage_increase": 25.0, "actual_avg_booking_bsp": 7320}},
                ]
            },
        },
    }
    question = "Compare launch BSP and current BSP for every project. Calculate percentage increase and compare actual average booking BSP."
    answer = format_answer(result, question)

    assert "project id" not in answer.casefold()
    assert "project_id" not in answer.casefold()
    assert "at 15" not in answer.casefold()
    assert "Hillcrest Gardens" in answer
    assert "Greenwood Enclave" in answer
    assert "Magnolia Crest" in answer
    assert "30%" in answer
    assert "15%" in answer

    # Also verify that if Qwen attempts to return the bad project_id sentence, ResultInterpreter rejects it and falls back to the grounded BSP comparison
    class BadIdQwen:
        model = "qwen-test"
        def generate_json(self, system, user):
            payload = json.loads(user)
            assert "project_id" not in payload["relevant_metrics"]
            assert "launch_bsp" in payload["relevant_metrics"]
            assert "current_bsp" in payload["relevant_metrics"]
            assert "percentage_increase" in payload["relevant_metrics"]
            assert "actual_avg_booking_bsp" in payload["relevant_metrics"]
            return {
                "answer": "Hillcrest Gardens has the highest total project ID at 15, while Greenwood Enclave has the lowest at 1.",
                "description": "Comparison of projects.",
                "visualization": {"recommended": False},
            }

    interp_answer, _, _, _ = ResultInterpreter(BadIdQwen()).interpret(
        question,
        SQLQuery(sql="SELECT project_id, project_name, launch_bsp, current_bsp, percentage_increase, actual_avg_booking_bsp FROM projects", database_id="db1"),
        result,
    )
    assert "project id" not in interp_answer.casefold()
    assert "Hillcrest Gardens" in interp_answer
    assert "30%" in interp_answer


def test_interp_2_revenue_comparison_with_unrelated_id_and_count_columns():
    """2. Revenue comparison with unrelated ID and count columns."""
    rows = [
        {"project_id": 99, "project_name": "Aurelian", "booking_count": 40, "total_revenue": 850000000},
        {"project_id": 12, "project_name": "Cedar Park", "booking_count": 110, "total_revenue": 420000000},
    ]
    result = {"columns": list(rows[0].keys()), "rows": rows, "row_count": 2}
    answer = format_answer(result, "Compare total revenue across projects.")
    assert "project id" not in answer.casefold()
    assert "booking count" not in answer.casefold()
    assert "Aurelian" in answer and "₹85 crore" in answer
    assert "Cedar Park" in answer and "₹42 crore" in answer


def test_interp_3_project_ranking_based_on_requested_monetary_metric():
    """3. Project ranking based on a requested monetary metric when IDs have opposite order."""
    rows = [
        {"project_id": 500, "project_name": "Alpha Residency", "collections_received": 12500000},
        {"project_id": 2, "project_name": "Omega Heights", "collections_received": 95000000},
        {"project_id": 250, "project_name": "Beta Villas", "collections_received": 45000000},
    ]
    result = {"columns": list(rows[0].keys()), "rows": rows, "row_count": 3}
    answer = format_answer(result, "Rank projects by highest collections received.")
    assert "Omega Heights" in answer
    assert "₹9.5 crore" in answer
    assert "project id" not in answer.casefold()
    assert "500" not in answer


def test_interp_4_percentage_increase_derived_when_operands_available():
    """4. Percentage increase where the necessary operands are available in the returned data."""
    rows = [
        {"project_id": 10, "project_name": "Skyline Vista", "launch_bsp": 4000, "current_bsp": 5000},
        {"project_id": 20, "project_name": "Riverfront Enclave", "launch_bsp": 5000, "current_bsp": 5500},
    ]
    result = {"columns": list(rows[0].keys()), "rows": rows, "row_count": 2}
    answer = format_answer(result, "Compare launch BSP and current BSP and calculate percentage increase.")
    assert "Skyline Vista" in answer
    assert "25%" in answer
    assert "Riverfront Enclave" in answer
    assert "10%" in answer
    assert "project id" not in answer.casefold()


def test_interp_5_requested_metric_missing_from_query_results():
    """5. Requested metric missing from the query results is explicitly stated and never fabricated."""
    rows = [
        {"project_id": 15, "project_name": "Hillcrest Gardens"},
        {"project_id": 1, "project_name": "Greenwood Enclave"},
    ]
    result = {"columns": list(rows[0].keys()), "rows": rows, "row_count": 2}
    answer = format_answer(result, "What was the total profit and refund amount for each project?")
    assert "could not be determined" in answer.casefold()
    assert "profit" in answer.casefold()
    assert "project id" not in answer.casefold()


def test_interp_6_empty_query_results():
    """6. Empty query results."""
    result = {"columns": ["project_id", "project_name", "launch_bsp"], "rows": [], "row_count": 0}
    answer = format_answer(result, "Compare launch BSP and current BSP for every project.")
    assert "no matching data" in answer.casefold()


def test_interp_7_multiple_project_rows_with_different_metric_values():
    """7. Multiple project rows (>5 rows) summarize pattern concisely without dumping all rows or picking IDs."""
    rows = [
        {"project_id": 100 - i, "project_name": f"Project {i}", "launch_bsp": 4000 + i * 100, "current_bsp": 5000 + i * 250, "percentage_increase": 25.0 + i * 2.0}
        for i in range(1, 8)
    ]
    result = {"columns": list(rows[0].keys()), "rows": rows, "row_count": len(rows)}
    answer = format_answer(result, "Compare launch BSP, current BSP, and percentage increase across all projects.")
    assert "Project 7" in answer
    assert "Project 1" in answer
    assert "project id" not in answer.casefold()
    assert "99" not in answer


def test_interp_8_questions_explicitly_requesting_project_ids():
    """8. Questions explicitly requesting project IDs include them appropriately."""
    single_res = {"columns": ["project_id", "project_name"], "rows": [{"project_id": 42, "project_name": "The Aurelian"}], "row_count": 1}
    single_ans = format_answer(single_res, "What is the project ID for The Aurelian?")
    assert "42" in single_ans
    assert "The Aurelian" in single_ans


# ============================================================
# PART 2 — JSON PERSISTENCE TESTS (data/sql_generation_schema.json)
# ============================================================

class FakeSchemaOllama:
    def __init__(self, fail: bool = False):
        self.calls = []
        self.fail = fail

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise ConnectionError("Ollama unavailable")
        req = json.loads(kwargs["messages"][1]["content"])
        tables = {}
        for t_name, t_meta in (req.get("tables") or {}).items():
            tables[t_name] = {
                "columns": {
                    c_name: f"AI semantic description for {t_name}.{c_name}"
                    for c_name in (t_meta.get("columns") or {})
                }
            }
        return {"message": {"content": json.dumps({"tables": tables})}}


def _sample_multi_source_schema():
    return {
        "sql": {
            "databases": {
                "mssql_prod": {
                    "label": "Production MSSQL",
                    "dialect": "mssql",
                    "database_name": "real_estate_erp",
                    "password": "SUPER_SECRET_PASSWORD_DO_NOT_PERSIST",
                    "tables": {
                        "projects": {
                            "description": "Master table of real estate development projects.",
                            "schema": "dbo",
                            "columns": {
                                "project_id": {"type": "INT", "primary_key": True, "pk": True, "nullable": False, "sample_values": [1, 2]},
                                "project_name": {"type": "NVARCHAR(255)", "primary_key": False, "nullable": False},
                                "launch_bsp": {"type": "DECIMAL(18,2)", "primary_key": False, "nullable": True},
                                "current_bsp": {"type": "DECIMAL(18,2)", "primary_key": False, "nullable": True},
                            },
                        },
                        "bookings": {
                            "description": "Customer unit bookings and transaction amounts.",
                            "schema": "dbo",
                            "columns": {
                                "booking_id": {"type": "BIGINT", "primary_key": True, "pk": True, "nullable": False},
                                "project_id": {"type": "INT", "primary_key": False, "nullable": False},
                                "booking_bsp": {"type": "DECIMAL(18,2)", "primary_key": False, "nullable": False},
                            },
                        },
                    },
                    "relationships": [
                        {
                            "from_table": "bookings",
                            "from_columns": ["project_id"],
                            "to_table": "projects",
                            "to_columns": ["project_id"],
                            "verified": True,
                            "evidence": "foreign_key",
                        }
                    ],
                },
                "mysql_crm": {
                    "label": "CRM MySQL",
                    "dialect": "mysql",
                    "database_name": "crm_leads",
                    "tables": {
                        "leads": {
                            "description": "Prospective customer inquiries.",
                            "columns": {
                                "lead_id": {"type": "INT UNSIGNED", "primary_key": True, "nullable": False},
                                "status": {"type": "ENUM('new','contacted','closed')", "primary_key": False, "nullable": False},
                            },
                        }
                    },
                    "relationships": [],
                },
            }
        },
        "excel": {
            "budget_2026.xlsx::Sheet1": {
                "source": "budget_2026.xlsx::Sheet1",
                "type": "spreadsheet",
                "row_count": 25,
                "columns": {
                    "Project Name": {"type": "object"},
                    "Target BSP": {"type": "float64"},
                },
                "sample_rows": [{"Project Name": "Secret Project", "Target BSP": 9999.0}],
            }
        },
    }


def test_json_persistence_all_15_requirements(tmp_path):
    """Tests 1 through 15 for data/sql_generation_schema.json persistence."""
    cache_path = tmp_path / "data" / "schema_understanding_cache.jsonl"
    json_path = tmp_path / "data" / "sql_generation_schema.json"
    ollama = FakeSchemaOllama()

    analyzer_u1 = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=cache_path,
        sql_generation_schema_path=json_path,
        ollama_client=ollama,
        authorization_context="user_1",
    )

    schema = _sample_multi_source_schema()
    frontend_before = public_schema(schema)

    # 1. data/sql_generation_schema.json is created automatically (including parent data/ directory)
    enriched_u1 = analyzer_u1.build_sql_generation_schema(schema, authorization_context="user_1")
    assert json_path.is_file()
    # 15. Existing schema-understanding cache continues working
    assert cache_path.is_file()

    persisted_raw = json_path.read_text(encoding="utf-8")
    assert "SUPER_SECRET_PASSWORD_DO_NOT_PERSIST" not in persisted_raw
    assert "Secret Project" not in persisted_raw
    assert "sample_rows" not in persisted_raw
    assert "sample_values" not in persisted_raw

    doc = json.loads(persisted_raw)
    assert doc["version"] == 1
    assert isinstance(doc["updated_at"], str) and doc["updated_at"]
    assert len(doc["sources"]) == 3  # mssql_prod, mysql_crm, budget_2026.xlsx::Sheet1

    # 2, 3, 4, 5, 6, 7. Tables, columns, descriptions, physical types, table descriptions, relationships, provenance, multi-source
    mssql_entry = next(v for v in doc["sources"].values() if v["source_id"] == "mssql_prod")
    assert mssql_entry["source_type"] == "sql"
    assert mssql_entry["dialect"] == "mssql"
    assert mssql_entry["model"] == "qwen2.5-coder:7b"
    assert mssql_entry["authorization_scope"] == "user_1"
    projects_table = mssql_entry["schema"]["tables"]["projects"]
    assert projects_table["description"] == "Master table of real estate development projects."
    assert projects_table["description_provenance"] == "existing_table_description"
    assert projects_table["columns"]["launch_bsp"]["type"] == "DECIMAL(18,2)"
    assert projects_table["columns"]["launch_bsp"]["description"] == "AI semantic description for projects.launch_bsp"
    assert projects_table["columns"]["launch_bsp"]["description_provenance"] == "ai_generated_tentative_hint"
    assert projects_table["columns"]["launch_bsp"]["verified_business_rule"] is False
    assert projects_table["columns"]["project_id"]["primary_key"] is True
    assert projects_table["columns"]["project_id"]["nullable"] is False

    rels = mssql_entry["schema"]["relationships"]
    assert len(rels) == 1
    assert rels[0]["from_table"] == "bookings" and rels[0]["to_table"] == "projects"
    assert rels[0]["verified"] is True
    assert rels[0]["provenance"] == "foreign_key"

    mysql_entry = next(v for v in doc["sources"].values() if v["source_id"] == "mysql_crm")
    assert mysql_entry["dialect"] == "mysql"
    assert mysql_entry["schema"]["tables"]["leads"]["columns"]["status"]["type"] == "ENUM('new','contacted','closed')"

    # 14. JSON representation matches the enriched schema returned for SQL generation
    assert mssql_entry["schema"]["tables"] == enriched_u1["sql"]["databases"]["mssql_prod"]["tables"]
    assert mysql_entry["schema"]["tables"] == enriched_u1["sql"]["databases"]["mysql_crm"]["tables"]
    assert public_schema(schema) == frontend_before

    # 11. Unchanged schemas do not trigger unnecessary writes
    mtime_before = json_path.stat().st_mtime_ns
    calls_before = len(ollama.calls)
    analyzer_u1.build_sql_generation_schema(schema, authorization_context="user_1")
    assert len(ollama.calls) == calls_before  # Loaded from schema_understanding cache
    assert json_path.stat().st_mtime_ns == mtime_before  # File was not rewritten

    # 8 & 9. Different users' schema entries remain isolated; refreshing one source does not erase others
    analyzer_u2 = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=cache_path,
        sql_generation_schema_path=json_path,
        ollama_client=ollama,
        authorization_context="user_2",
    )
    u2_schema = {
        "sql": {
            "databases": {
                "mssql_prod": {
                    "dialect": "mssql",
                    "database_name": "user2_private_db",
                    "tables": {"invoices": {"columns": {"invoice_id": {"type": "INT", "primary_key": True}}}},
                    "relationships": [],
                }
            }
        },
        "excel": {},
    }
    analyzer_u2.build_sql_generation_schema(u2_schema, authorization_context="user_2")

    doc_after_u2 = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(doc_after_u2["sources"]) == 4  # 3 for user_1 + 1 for user_2
    u1_view = analyzer_u1.get_persisted_sql_generation_schema(authorization_context="user_1")
    u2_view = analyzer_u2.get_persisted_sql_generation_schema(authorization_context="user_2")
    assert len(u1_view["sources"]) == 3
    assert len(u2_view["sources"]) == 1
    assert "invoices" not in json.dumps(u1_view)
    assert "real_estate_erp" not in json.dumps(u2_view)

    # 10. Schema changes update the correct entry without erasing other sources
    schema["sql"]["databases"]["mysql_crm"]["tables"]["leads"]["columns"]["created_at"] = {"type": "DATETIME", "nullable": False}
    analyzer_u1.build_sql_generation_schema(schema, authorization_context="user_1")
    doc_updated = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(doc_updated["sources"]) == 4
    updated_mysql = next(v for v in doc_updated["sources"].values() if v["source_id"] == "mysql_crm")
    assert "created_at" in updated_mysql["schema"]["tables"]["leads"]["columns"]
    assert updated_mysql["schema"]["tables"]["leads"]["columns"]["created_at"]["description"] == "AI semantic description for leads.created_at"

    # 13. Failed enrichment does not destroy previously valid persisted data
    offline_analyzer = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=tmp_path / "data" / "empty_cache.jsonl",
        sql_generation_schema_path=json_path,
        ollama_client=FakeSchemaOllama(fail=True),
        authorization_context="user_1",
    )
    offline_analyzer.build_sql_generation_schema(schema, authorization_context="user_1")
    doc_after_failure = json.loads(json_path.read_text(encoding="utf-8"))
    preserved_mssql = next(v for v in doc_after_failure["sources"].values() if v["source_id"] == "mssql_prod" and v["authorization_scope"] == "user_1")
    assert preserved_mssql["schema"]["tables"]["projects"]["columns"]["launch_bsp"]["description"] == "AI semantic description for projects.launch_bsp"

    # 12. Corrupt or missing file is handled safely and recovered atomically
    json_path.write_text("{corrupt_json: [unclosed", encoding="utf-8")
    recovered = analyzer_u1.build_sql_generation_schema(schema, authorization_context="user_1")
    recovered_doc = json.loads(json_path.read_text(encoding="utf-8"))
    assert recovered_doc["version"] == 1
    assert len(recovered_doc["sources"]) == 3
    assert recovered["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]["launch_bsp"]["type"] == "DECIMAL(18,2)"


def test_load_first_startup_cache_and_selective_delta_enrichment(tmp_path):
    """Verify load-first startup lifecycle:
    - Subsequent startups with unchanged structure make ZERO Qwen model calls (even if row counts/samples/timestamps change, or if cache.jsonl is absent).
    - Changing a single table or adding a column selectively queries Qwen ONLY for the affected table/columns while preserving unchanged descriptions.
    - Removing a table or column prunes its stale entry from the enriched schema.
    - Changing the schema-understanding model invalidates old model descriptions while preserving physical metadata.
    - If Qwen is unavailable during a delta change, unchanged descriptions are preserved and newly added columns are marked unavailable/pending_enrichment.
    """
    json_path = tmp_path / "data" / "sql_generation_schema.json"
    first_cache_path = tmp_path / "data" / "cache_run1.jsonl"
    ollama_run1 = FakeSchemaOllama()

    # 1. First connection / startup: discovers physical schema, calls Qwen, and persists sql_generation_schema.json
    startup_1 = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=first_cache_path,
        sql_generation_schema_path=json_path,
        ollama_client=ollama_run1,
        authorization_context="tenant_alpha",
    )
    schema = _sample_multi_source_schema()
    enriched_1 = startup_1.build_sql_generation_schema(schema, authorization_context="tenant_alpha")
    initial_calls = len(ollama_run1.calls)
    assert initial_calls > 0
    assert json_path.is_file()

    # 2. Subsequent application startup (brand-new SchemaUnderstanding instance, even without the intermediate .jsonl cache,
    # and with modified non-structural row_count / sample_rows / sample_values):
    # MUST load directly from data/sql_generation_schema.json with ZERO Qwen calls!
    ollama_run2 = FakeSchemaOllama()
    startup_2 = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=tmp_path / "data" / "fresh_startup_no_jsonl.jsonl",
        sql_generation_schema_path=json_path,
        ollama_client=ollama_run2,
        authorization_context="tenant_alpha",
    )
    schema_with_volatile_changes = copy.deepcopy(schema)
    schema_with_volatile_changes["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]["project_id"]["sample_values"] = [999, 1000]
    schema_with_volatile_changes["excel"]["budget_2026.xlsx::Sheet1"]["row_count"] = 5000
    schema_with_volatile_changes["excel"]["budget_2026.xlsx::Sheet1"]["sample_rows"] = [{"Project Name": "New Row", "Target BSP": 12345.0}]

    enriched_2 = startup_2.build_sql_generation_schema(schema_with_volatile_changes, authorization_context="tenant_alpha")
    assert len(ollama_run2.calls) == 0, "Expected ZERO Qwen calls on subsequent startup when structural fingerprint is unchanged"
    assert startup_2.last_status == "cache_hit"
    assert (
        enriched_2["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]["launch_bsp"]["description"]
        == enriched_1["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]["launch_bsp"]["description"]
    )

    # 3. Selective delta enrichment + stale removal:
    # Add a column to 'bookings', drop 'current_bsp' from 'projects', and leave 'projects' existing columns intact.
    # Qwen must ONLY be called for the new column in 'bookings', NOT for 'projects' or 'mysql_crm'!
    schema_delta = copy.deepcopy(schema)
    del schema_delta["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]["current_bsp"]
    schema_delta["sql"]["databases"]["mssql_prod"]["tables"]["bookings"]["columns"]["discount_amount"] = {
        "type": "DECIMAL(18,2)",
        "primary_key": False,
        "nullable": True,
    }

    ollama_delta = FakeSchemaOllama()
    startup_delta = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=tmp_path / "data" / "delta_cache.jsonl",
        sql_generation_schema_path=json_path,
        ollama_client=ollama_delta,
        authorization_context="tenant_alpha",
    )
    enriched_delta = startup_delta.build_sql_generation_schema(schema_delta, authorization_context="tenant_alpha")

    # Only 1 chunk call for the single new column in 'bookings'
    assert len(ollama_delta.calls) == 1
    delta_payload = json.loads(ollama_delta.calls[0]["messages"][1]["content"])
    assert list(delta_payload["tables"].keys()) == ["bookings"]
    assert list(delta_payload["tables"]["bookings"]["columns"].keys()) == ["discount_amount"]

    # Removed column 'current_bsp' is gone; unchanged column 'launch_bsp' kept its description; new column 'discount_amount' is enriched
    projects_cols = enriched_delta["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]
    assert "current_bsp" not in projects_cols
    assert projects_cols["launch_bsp"]["description"] == "AI semantic description for projects.launch_bsp"
    bookings_cols = enriched_delta["sql"]["databases"]["mssql_prod"]["tables"]["bookings"]["columns"]
    assert bookings_cols["discount_amount"]["description"] == "AI semantic description for bookings.discount_amount"
    assert bookings_cols["booking_bsp"]["description"] == "AI semantic description for bookings.booking_bsp"

    # 4. If Qwen is unavailable when another new column is added:
    # Previously valid descriptions are preserved, and the newly added column is marked unavailable.
    schema_offline_delta = copy.deepcopy(schema_delta)
    schema_offline_delta["sql"]["databases"]["mssql_prod"]["tables"]["bookings"]["columns"]["late_fee"] = {
        "type": "DECIMAL(12,2)",
        "primary_key": False,
        "nullable": True,
    }
    startup_offline = SchemaUnderstanding(
        model="qwen2.5-coder:7b",
        cache_path=tmp_path / "data" / "offline_cache.jsonl",
        sql_generation_schema_path=json_path,
        ollama_client=FakeSchemaOllama(fail=True),
        authorization_context="tenant_alpha",
    )
    enriched_offline = startup_offline.build_sql_generation_schema(schema_offline_delta, authorization_context="tenant_alpha")
    offline_bookings = enriched_offline["sql"]["databases"]["mssql_prod"]["tables"]["bookings"]["columns"]
    assert offline_bookings["discount_amount"]["description"] == "AI semantic description for bookings.discount_amount"
    assert "description" not in offline_bookings["late_fee"]
    assert offline_bookings["late_fee"]["description_status"] == "unavailable"
    assert offline_bookings["late_fee"]["type"] == "DECIMAL(12,2)"

    # 5. Model identity change invalidates old model descriptions while preserving physical metadata
    ollama_new_model = FakeSchemaOllama()
    startup_new_model = SchemaUnderstanding(
        model="qwen2.5-coder:32b",
        cache_path=tmp_path / "data" / "new_model_cache.jsonl",
        sql_generation_schema_path=json_path,
        ollama_client=ollama_new_model,
        authorization_context="tenant_alpha",
    )
    enriched_new_model = startup_new_model.build_sql_generation_schema(schema_delta, authorization_context="tenant_alpha")
    assert len(ollama_new_model.calls) > 0
    doc_new_model = json.loads(json_path.read_text(encoding="utf-8"))
    mssql_persisted = next(
        v for v in doc_new_model["sources"].values()
        if v["source_id"] == "mssql_prod" and v["authorization_scope"] == "tenant_alpha"
    )
    assert mssql_persisted["model"] == "qwen2.5-coder:32b"
    assert enriched_new_model["sql"]["databases"]["mssql_prod"]["tables"]["projects"]["columns"]["launch_bsp"]["type"] == "DECIMAL(18,2)"

