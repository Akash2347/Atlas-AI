"""Comprehensive tests for query-specific schema retrieval, RBAC isolation,
multi-hop/bridge relationship expansion, Excel/CSV selection, payload optimization,
and controlled expansion in AtlasPipeline.
"""
from __future__ import annotations

import copy
import json
import logging
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from agent.gemini_qwen_pipeline import AtlasPipeline, GeminiSQLGenerator
from agent.schema_selector import (
    MODE_EXPANDED,
    MODE_FILTERED,
    MODE_FULL_FALLBACK,
    QuerySchemaSelector,
    optimize_sql_generation_schema,
)
from metadata.schema_catalog import project_schema_for_restrictions


def _enterprise_sql_schema() -> dict:
    """Realistic 10-table multi-hop + bridge-table analytical schema with internal metadata."""
    return {
        "sql": {
            "databases": {
                "analytics_db": {
                    "dialect": "sqlite",
                    "database_name": "analytics_db",
                    "host": "10.0.0.42",
                    "port": 5432,
                    "parameter_style": "qmark",
                    "server_version": "3.45.0",
                    "_snapshot_id": "snap-001",
                    "_snapshot_version": 7,
                    "_instance_id": "inst-99",
                    "_instance_version": 3,
                    "_org_id": "org-default",
                    "_canonical_db_id": "canon-db-1",
                    "semantic_hints": {"duplicate_noise": "should_be_stripped"},
                    "tables": {
                        "regions": {
                            "description": "Geographic sales regions",
                            "description_provenance": "qwen_enrichment",
                            "description_status": "enriched",
                            "primary_key": ["region_id"],
                            "columns": {
                                "region_id": {"type": "INTEGER", "nullable": False, "description": "Primary key for region"},
                                "region_name": {"type": "TEXT", "nullable": False, "description": "Name of geographic region"},
                                "country_code": {"type": "TEXT", "nullable": False, "description": "ISO country code"},
                                "regional_manager": {"type": "TEXT", "nullable": True, "description": "Manager overseeing region"},
                            },
                        },
                        "customers": {
                            "description": "Enterprise customer accounts",
                            "description_provenance": "qwen_enrichment",
                            "description_status": "enriched",
                            "primary_key": ["customer_id"],
                            "columns": {
                                "customer_id": {"type": "INTEGER", "nullable": False, "description": "Customer primary key"},
                                "customer_name": {"type": "TEXT", "nullable": False, "description": "Legal account name"},
                                "region_id": {"type": "INTEGER", "nullable": False, "description": "FK to regions"},
                                "tier": {"type": "TEXT", "nullable": True, "description": "Account tier"},
                                "tax_id": {"type": "TEXT", "nullable": True, "description": "Sensitive customer tax identifier"},
                            },
                        },
                        "orders": {
                            "description": "Customer purchase orders and revenue transactions",
                            "description_provenance": "qwen_enrichment",
                            "description_status": "enriched",
                            "primary_key": ["order_id"],
                            "columns": {
                                "order_id": {"type": "INTEGER", "nullable": False, "description": "Order primary key"},
                                "customer_id": {"type": "INTEGER", "nullable": False, "description": "FK to customers"},
                                "order_date": {"type": "DATE", "nullable": False, "description": "Date order was placed"},
                                "revenue_amount": {"type": "REAL", "nullable": False, "description": "Total net revenue in USD"},
                                "cost_amount": {"type": "REAL", "nullable": False, "description": "Total fulfillment cost in USD"},
                                "status": {"type": "TEXT", "nullable": False, "description": "Order fulfillment status"},
                            },
                        },
                        "order_items": {
                            "description": "Line items linking orders to products",
                            "primary_key": ["order_item_id"],
                            "columns": {
                                "order_item_id": {"type": "INTEGER", "nullable": False, "description": "Line item ID"},
                                "order_id": {"type": "INTEGER", "nullable": False, "description": "FK to orders"},
                                "product_id": {"type": "INTEGER", "nullable": False, "description": "FK to products"},
                                "quantity": {"type": "INTEGER", "nullable": False, "description": "Units purchased"},
                                "unit_price": {"type": "REAL", "nullable": False, "description": "Price per unit"},
                            },
                        },
                        "products": {
                            "description": "Product catalog items",
                            "primary_key": ["product_id"],
                            "columns": {
                                "product_id": {"type": "INTEGER", "nullable": False, "description": "Product primary key"},
                                "product_name": {"type": "TEXT", "nullable": False, "description": "Catalog product name"},
                                "category_id": {"type": "INTEGER", "nullable": False, "description": "FK to categories"},
                                "sku": {"type": "TEXT", "nullable": False, "description": "Stock keeping unit"},
                            },
                        },
                        "categories": {
                            "description": "Product category hierarchy",
                            "primary_key": ["category_id"],
                            "columns": {
                                "category_id": {"type": "INTEGER", "nullable": False, "description": "Category ID"},
                                "category_name": {"type": "TEXT", "nullable": False, "description": "Product category label"},
                            },
                        },
                        "projects": {
                            "description": "Internal delivery projects",
                            "primary_key": ["project_id"],
                            "columns": {
                                "project_id": {"type": "INTEGER", "nullable": False, "description": "Project primary key"},
                                "project_name": {"type": "TEXT", "nullable": False, "description": "Delivery project title"},
                                "customer_id": {"type": "INTEGER", "nullable": False, "description": "FK to customers"},
                                "budget": {"type": "REAL", "nullable": True, "description": "Approved project budget"},
                            },
                        },
                        "project_skills": {
                            "description": "Bridge table mapping projects to required skills",
                            "primary_key": ["project_id", "skill_id"],
                            "columns": {
                                "project_id": {"type": "INTEGER", "nullable": False, "description": "FK to projects"},
                                "skill_id": {"type": "INTEGER", "nullable": False, "description": "FK to skills"},
                            },
                        },
                        "skills": {
                            "description": "Technical capability catalog",
                            "primary_key": ["skill_id"],
                            "columns": {
                                "skill_id": {"type": "INTEGER", "nullable": False, "description": "Skill primary key"},
                                "skill_name": {"type": "TEXT", "nullable": False, "description": "Name of technical skill"},
                            },
                        },
                        "hr_payroll": {
                            "description": "Confidential employee salary and compensation records",
                            "primary_key": ["payroll_id"],
                            "columns": {
                                "payroll_id": {"type": "INTEGER", "nullable": False, "description": "Payroll record ID"},
                                "employee_code": {"type": "TEXT", "nullable": False, "description": "Employee identifier"},
                                "base_salary": {"type": "REAL", "nullable": False, "description": "Annual base compensation"},
                                "bonus": {"type": "REAL", "nullable": True, "description": "Annual bonus payout"},
                            },
                        },
                    },
                    "relationships": [
                        {"from_table": "customers", "from_column": "region_id", "to_table": "regions", "to_column": "region_id", "cardinality": "N:1"},
                        {"from_table": "orders", "from_column": "customer_id", "to_table": "customers", "to_column": "customer_id", "cardinality": "N:1"},
                        {"from_table": "order_items", "from_column": "order_id", "to_table": "orders", "to_column": "order_id", "cardinality": "N:1"},
                        {"from_table": "order_items", "from_column": "product_id", "to_table": "products", "to_column": "product_id", "cardinality": "N:1"},
                        {"from_table": "products", "from_column": "category_id", "to_table": "categories", "to_column": "category_id", "cardinality": "N:1"},
                        {"from_table": "projects", "from_column": "customer_id", "to_table": "customers", "to_column": "customer_id", "cardinality": "N:1"},
                        {"from_table": "project_skills", "from_column": "project_id", "to_table": "projects", "to_column": "project_id", "cardinality": "N:1"},
                        {"from_table": "project_skills", "from_column": "skill_id", "to_table": "skills", "to_column": "skill_id", "cardinality": "N:1"},
                    ],
                }
            }
        },
        "excel": {},
    }


def _build_sqlite_db():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.executescript(
        """
        CREATE TABLE regions (region_id INTEGER PRIMARY KEY, region_name TEXT, country_code TEXT, regional_manager TEXT);
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name TEXT, region_id INTEGER, tier TEXT, tax_id TEXT);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER, order_date TEXT, revenue_amount REAL, cost_amount REAL, status TEXT);
        CREATE TABLE order_items (order_item_id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price REAL);
        CREATE TABLE products (product_id INTEGER PRIMARY KEY, product_name TEXT, category_id INTEGER, sku TEXT);
        CREATE TABLE categories (category_id INTEGER PRIMARY KEY, category_name TEXT);
        CREATE TABLE projects (project_id INTEGER PRIMARY KEY, project_name TEXT, customer_id INTEGER, budget REAL);
        CREATE TABLE project_skills (project_id INTEGER, skill_id INTEGER, PRIMARY KEY (project_id, skill_id));
        CREATE TABLE skills (skill_id INTEGER PRIMARY KEY, skill_name TEXT);
        CREATE TABLE hr_payroll (payroll_id INTEGER PRIMARY KEY, employee_code TEXT, base_salary REAL, bonus REAL);

        INSERT INTO regions VALUES (1, 'North America', 'US', 'Alice'), (2, 'EMEA', 'DE', 'Bob');
        INSERT INTO customers VALUES (10, 'Acme Corp', 1, 'Enterprise', 'TAX-10'), (20, 'EuroTech', 2, 'MidMarket', 'TAX-20');
        INSERT INTO orders VALUES
            (100, 10, '2025-01-15', 1200.0, 500.0, 'completed'),
            (101, 20, '2025-02-20', 800.0, 300.0, 'completed');
        INSERT INTO categories VALUES (1, 'Cloud'), (2, 'Hardware');
        INSERT INTO products VALUES (1, 'Atlas Pro', 1, 'SKU-1'), (2, 'Edge Box', 2, 'SKU-2');
        INSERT INTO order_items VALUES (1, 100, 1, 2, 600.0), (2, 101, 2, 4, 200.0);
        INSERT INTO projects VALUES (1, 'Alpha Migration', 10, 50000.0), (2, 'Beta Rollout', 20, 30000.0);
        INSERT INTO skills VALUES (1, 'Kubernetes'), (2, 'PostgreSQL');
        INSERT INTO project_skills VALUES (1, 1), (1, 2), (2, 2);
        INSERT INTO hr_payroll VALUES (1, 'E001', 150000.0, 20000.0);
        """
    )
    return conn


class _SQLiteConnector:
    def __init__(self, conn: sqlite3.Connection, connection_id: str = "analytics_db"):
        self.conn = conn
        self.dialect = "sqlite"
        self.connection_id = connection_id
        self.database_name = connection_id

    def execute_select(self, sql: str, params=None, *, max_rows=None, fetch_size=None):
        cur = self.conn.cursor()
        cur.execute(sql, list(params or []))
        cols = [d[0] for d in (cur.description or [])]
        raw_rows = cur.fetchall()
        if max_rows is not None:
            raw_rows = raw_rows[:max_rows]
        rows = [dict(zip(cols, r)) for r in raw_rows]
        return {"columns": cols, "rows": rows, "row_count": len(rows)}

    def execute_select_stream(self, sql: str, params=None, *, fetch_size=500):
        res = self.execute_select(sql, params=params)
        if res["rows"]:
            yield res["rows"]
        else:
            return


class _FakeQwen:
    model = "qwen-test"

    def generate_json(self, system, user):
        return {"answer": "Verified answer.", "description": "Verified.", "visualization": {"recommended": False}}


class _CapturingSQLProvider:
    model = "test-sql-model"

    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def generate_json(self, system: str, user: str) -> dict:
        payload = json.loads(user)
        self.calls.append({"system": system, "user_raw": user, "payload": payload})
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return dict(self._responses[idx])


class TestQuerySchemaSelector(unittest.TestCase):
    def setUp(self):
        self.selector = QuerySchemaSelector()
        self.full_schema = _enterprise_sql_schema()

    def test_single_table_filters_irrelevant_tables_and_reduces_payload(self):
        res = self.selector.select("Show total revenue_amount and cost_amount from orders", self.full_schema)
        self.assertEqual(res.mode, MODE_FILTERED)
        selected_tables = set(res.schema["sql"]["databases"]["analytics_db"]["tables"].keys())
        self.assertIn("orders", selected_tables)
        self.assertNotIn("hr_payroll", selected_tables)
        self.assertNotIn("skills", selected_tables)
        self.assertLess(res.selected_table_count, res.original_table_count)
        self.assertLess(res.selected_column_count, res.original_column_count)

    def test_multi_hop_relationship_path_and_join_keys_preserved(self):
        # regions -> customers -> orders -> order_items -> products -> categories (5-hop or 3-hop)
        res = self.selector.select(
            "Show total revenue_amount by region_name",
            self.full_schema,
        )
        tables = res.schema["sql"]["databases"]["analytics_db"]["tables"]
        # Must include orders, regions, AND intermediate customers with join keys
        self.assertIn("orders", tables)
        self.assertIn("regions", tables)
        self.assertIn("customers", tables)
        self.assertIn("customer_id", tables["orders"]["columns"])
        self.assertIn("customer_id", tables["customers"]["columns"])
        self.assertIn("region_id", tables["customers"]["columns"])
        self.assertIn("region_id", tables["regions"]["columns"])
        self.assertGreaterEqual(res.relationship_paths_expanded, 1)
        rels = res.schema["sql"]["databases"]["analytics_db"]["relationships"]
        rel_pairs = {(r["from_table"], r["to_table"]) for r in rels}
        self.assertIn(("orders", "customers"), rel_pairs)
        self.assertIn(("customers", "regions"), rel_pairs)

    def test_bridge_table_selected_automatically_for_many_to_many(self):
        res = self.selector.select(
            "Which skills are required for each project_name?",
            self.full_schema,
        )
        tables = res.schema["sql"]["databases"]["analytics_db"]["tables"]
        self.assertIn("projects", tables)
        self.assertIn("skills", tables)
        self.assertIn("project_skills", tables)
        self.assertIn("project_id", tables["project_skills"]["columns"])
        self.assertIn("skill_id", tables["project_skills"]["columns"])
        self.assertNotIn("hr_payroll", tables)

    def test_rbac_unauthorized_tables_and_columns_never_leak_even_through_relationship_expansion(self):
        # Restrict 'customers' (intermediate table!) and 'hr_payroll', plus column 'orders.cost_amount'
        restricted = project_schema_for_restrictions(
            self.full_schema["sql"]["databases"]["analytics_db"],
            {"denied_tables": ["customers", "hr_payroll"], "denied_columns": {"orders": ["cost_amount"]}},
        )
        authorized_schema = {"sql": {"databases": {"analytics_db": restricted}}, "excel": {}}
        for stage in (0, 1, 2, 3):
            res = self.selector.select(
                "Show revenue_amount, cost_amount, and base_salary by region_name and customer_name",
                authorized_schema,
                expansion_stage=stage,
            )
            tables = res.schema["sql"]["databases"]["analytics_db"]["tables"]
            self.assertNotIn("customers", tables)
            self.assertNotIn("hr_payroll", tables)
            if "orders" in tables:
                self.assertNotIn("cost_amount", tables["orders"]["columns"])
            for rel in res.schema["sql"]["databases"]["analytics_db"].get("relationships", []):
                self.assertNotEqual(rel["from_table"], "customers")
                self.assertNotEqual(rel["to_table"], "customers")

    def test_ambiguous_question_triggers_safe_full_fallback(self):
        res = self.selector.select("Give me an overview of everything in the database", self.full_schema)
        self.assertEqual(res.mode, MODE_FULL_FALLBACK)
        self.assertEqual(res.selected_table_count, res.original_table_count)

    def test_follow_up_preserves_prior_context_and_expands_to_new_dimension(self):
        conversation = [
            {
                "role": "assistant",
                "analysis_context": {
                    "question": "Show revenue by region",
                    "source_id": "analytics_db",
                    "sql": "SELECT r.region_name, SUM(o.revenue_amount) FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id GROUP BY r.region_name",
                },
            }
        ]
        res = self.selector.select("Break this down by project_name", self.full_schema, conversation=conversation)
        tables = res.schema["sql"]["databases"]["analytics_db"]["tables"]
        self.assertIn("projects", tables)
        self.assertIn("orders", tables)
        self.assertIn("customers", tables)

    def test_excel_multisheet_and_csv_selection_without_invented_relationships(self):
        file_schema = {
            "sql": {"databases": {}},
            "excel": {
                "workbook_1": {
                    "kind": "excel",
                    "label": "Q1 Workbook.xlsx",
                    "dialect": "sqlite",
                    "sheets": {
                        "Sales": {
                            "description": "Monthly sales figures",
                            "columns": {
                                "month": {"type": "TEXT", "description": "Month"},
                                "revenue": {"type": "REAL", "description": "Sales revenue"},
                                "notes": {"type": "TEXT", "description": "Free text notes"},
                                "internal_tag": {"type": "TEXT", "description": "Internal code"},
                                "extra_a": {"type": "TEXT"},
                                "extra_b": {"type": "TEXT"},
                                "extra_c": {"type": "TEXT"},
                                "extra_d": {"type": "TEXT"},
                                "extra_e": {"type": "TEXT"},
                            },
                        },
                        "Inventory": {
                            "description": "Warehouse stock counts",
                            "columns": {
                                "warehouse": {"type": "TEXT"},
                                "units_on_hand": {"type": "INTEGER"},
                            },
                        },
                        "Staff": {
                            "description": "Store staff roster",
                            "columns": {
                                "staff_id": {"type": "INTEGER"},
                                "staff_name": {"type": "TEXT"},
                            },
                        },
                        "AuditLog": {
                            "description": "Upload history",
                            "columns": {
                                "event_id": {"type": "INTEGER"},
                                "event_time": {"type": "TEXT"},
                            },
                        },
                    },
                },
                "csv_1": {
                    "kind": "csv",
                    "label": "expenses.csv",
                    "dialect": "sqlite",
                    "columns": {
                        "expense_id": {"type": "INTEGER"},
                        "department": {"type": "TEXT"},
                        "amount": {"type": "REAL"},
                        "vendor": {"type": "TEXT"},
                        "approved_by": {"type": "TEXT"},
                        "receipt_url": {"type": "TEXT"},
                        "memo": {"type": "TEXT"},
                        "cost_center": {"type": "TEXT"},
                        "currency": {"type": "TEXT"},
                        "created_at": {"type": "TEXT"},
                    },
                },
            },
        }
        res = self.selector.select("Show monthly revenue from Sales", file_schema)
        wb = res.schema["excel"]["workbook_1"]
        self.assertIn("Sales", wb["sheets"])
        self.assertNotIn("relationships", wb)
        self.assertLess(res.selected_column_count, res.original_column_count)

    def test_payload_optimization_strips_internal_fields_and_uses_compact_json(self):
        optimized = optimize_sql_generation_schema(self.full_schema)
        db = optimized["sql"]["databases"]["analytics_db"]
        for forbidden in (
            "host", "port", "parameter_style", "server_version",
            "_snapshot_id", "_snapshot_version", "_instance_id", "_instance_version",
            "_org_id", "_canonical_db_id", "semantic_hints",
        ):
            self.assertNotIn(forbidden, db)
        for tbl in db["tables"].values():
            self.assertNotIn("description_provenance", tbl)
            self.assertNotIn("description_status", tbl)
        self.assertEqual(db["dialect"], "sqlite")
        self.assertIn("primary_key", db["tables"]["orders"])

        provider = _CapturingSQLProvider([{"source_id": "analytics_db", "sql": "SELECT COUNT(*) FROM orders", "parameters": []}])
        gen = GeminiSQLGenerator(provider)
        gen.generate("Count orders", self.full_schema)
        raw_user = provider.calls[0]["user_raw"]
        self.assertNotIn('": ', raw_user)
        self.assertNotIn('", "', raw_user)
        self.assertNotIn("_snapshot_id", raw_user)
        self.assertNotIn("10.0.0.42", raw_user)
        self.assertGreater(gen.last_prompt_chars, 0)
        self.assertGreater(gen.last_estimated_tokens, 0)

    def test_shared_schema_snapshot_remains_immutable(self):
        before = copy.deepcopy(self.full_schema)
        self.selector.select("Show revenue by region", self.full_schema)
        self.selector.select("Show everything", self.full_schema, expansion_stage=3)
        optimize_sql_generation_schema(self.full_schema)
        self.assertEqual(self.full_schema, before)

    def test_concurrent_employees_with_different_rbac_projections_isolated(self):
        emp_a_db = project_schema_for_restrictions(
            self.full_schema["sql"]["databases"]["analytics_db"],
            {"denied_tables": ["hr_payroll"], "denied_columns": {"orders": ["cost_amount"]}},
        )
        emp_b_db = project_schema_for_restrictions(
            self.full_schema["sql"]["databases"]["analytics_db"],
            {"denied_tables": ["orders", "order_items"], "denied_columns": {}},
        )
        schema_a = {"sql": {"databases": {"analytics_db": emp_a_db}}, "excel": {}}
        schema_b = {"sql": {"databases": {"analytics_db": emp_b_db}}, "excel": {}}

        def run_emp(which: str):
            for _ in range(15):
                if which == "A":
                    r = self.selector.select("Show orders revenue and payroll", schema_a)
                    tbls = r.schema["sql"]["databases"]["analytics_db"]["tables"]
                    assert "hr_payroll" not in tbls
                    if "orders" in tbls:
                        assert "cost_amount" not in tbls["orders"]["columns"]
                else:
                    r = self.selector.select("Show hr_payroll base_salary and orders", schema_b)
                    tbls = r.schema["sql"]["databases"]["analytics_db"]["tables"]
                    assert "orders" not in tbls
                    assert "order_items" not in tbls
                    assert "hr_payroll" in tbls

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(run_emp, "A" if i % 2 == 0 else "B") for i in range(8)]
            for f in futs:
                f.result()

    def test_pipeline_repair_expands_schema_and_enforces_rbac_on_provider_failure(self):
        conn = _build_sqlite_db()
        try:
            # Attempt 1 intentionally fails verification with unknown column/table, triggering expansion to stage 3
            provider = _CapturingSQLProvider([
                {"source_id": "analytics_db", "sql": "SELECT missing_col FROM orders", "parameters": []},
                {"source_id": "analytics_db", "sql": "SELECT SUM(revenue_amount) AS total_rev FROM orders", "parameters": []},
            ])
            restricted_db = project_schema_for_restrictions(
                self.full_schema["sql"]["databases"]["analytics_db"],
                {"denied_tables": ["hr_payroll"], "denied_columns": {"orders": ["cost_amount"]}},
            )
            auth_schema = {"sql": {"databases": {"analytics_db": restricted_db}}, "excel": {}}
            pipe = AtlasPipeline(
                sql_connectors={"analytics_db": _SQLiteConnector(conn)},
                excel_sources={},
                qwen=_FakeQwen(),
                gemini=provider,
            )
            _, result, timing = pipe.run(
                "Show total revenue_amount from orders",
                auth_schema,
                sql_generation_schema=auth_schema,
            )
            self.assertEqual(len(provider.calls), 2)
            # First call was filtered, second call expanded/fell back after schema_reference_error
            call1_tables = set(provider.calls[0]["payload"]["sql_generation_schema"]["sql"]["databases"]["analytics_db"]["tables"].keys())
            call2_tables = set(provider.calls[1]["payload"]["sql_generation_schema"]["sql"]["databases"]["analytics_db"]["tables"].keys())
            self.assertLess(len(call1_tables), len(call2_tables))
            # RBAC still strictly enforced on expanded retry!
            self.assertNotIn("hr_payroll", call2_tables)
            self.assertNotIn("cost_amount", provider.calls[1]["payload"]["sql_generation_schema"]["sql"]["databases"]["analytics_db"]["tables"]["orders"]["columns"])
            self.assertEqual(result["rows"][0]["total_rev"], 2000.0)
            self.assertIn("schema_selection", timing)
            self.assertEqual(timing["schema_selection"]["mode"], MODE_FULL_FALLBACK)
            self.assertGreaterEqual(timing["schema_selection"]["expansion_attempts"], 1)
        finally:
            conn.close()

    def test_provider_cannot_bypass_verifier_for_restricted_table(self):
        conn = _build_sqlite_db()
        try:
            # Malicious/hallucinating provider tries to query restricted hr_payroll table
            provider = _CapturingSQLProvider([
                {"source_id": "analytics_db", "sql": "SELECT base_salary FROM hr_payroll", "parameters": []},
            ])
            restricted_db = project_schema_for_restrictions(
                self.full_schema["sql"]["databases"]["analytics_db"],
                {"denied_tables": ["hr_payroll"], "denied_columns": {}},
            )
            auth_schema = {"sql": {"databases": {"analytics_db": restricted_db}}, "excel": {}}
            pipe = AtlasPipeline(
                sql_connectors={"analytics_db": _SQLiteConnector(conn)},
                excel_sources={},
                qwen=_FakeQwen(),
                gemini=provider,
            )
            _, result, _ = pipe.run(
                "Show total revenue_amount from orders",
                auth_schema,
                sql_generation_schema=auth_schema,
            )
            self.assertTrue(result.get("error") or not result.get("rows"))
            self.assertEqual(result.get("rows") or [], [])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
