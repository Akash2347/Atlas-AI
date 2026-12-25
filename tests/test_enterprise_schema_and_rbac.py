"""Comprehensive enterprise schema intelligence, reuse, RBAC/ABAC & knowledge tests.

Covers all Section 15 test categories:
  A. Schema construction (multi-dialect, Excel/CSV, parallel table builders, bounded concurrency,
     assembly, relationship validation, partial failure isolation, retries, schema drift).
  B. Multi-user schema reuse (snapshot reuse, permission projections, copy-on-write overlays,
     account/connection deletion safety, concurrent lease deduplication, lease recovery,
     cross-org and unverified-identity isolation).
  C. Enterprise permissions (Tier 1-4 + 7 customer DBs + Technical Admin, pre-credential rejection,
     SSRF/endpoint guard, direct API enforcement, revocation, CEO != system admin, org isolation).
  D. Document knowledge (private isolation, admin-only org approval, org query-time retrieval,
     schema compatibility check, deletion/revocation cache invalidation).
  E. Query history ownership & isolation.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from agent.query_history import list_user_query_history, record_query
from connectors.database_store import DatabaseStore
from connectors.excel_connector import ExcelConnector
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from db.engine import ensure_schema
from knowledge.retrieval import clear_retrieval_cache, retrieve_for_datasource
from knowledge.store import KnowledgeStore, compute_schema_fingerprint
from metadata.schema_catalog import EnterpriseSchemaService, SchemaBuildCoordinator
from metadata.schema_engine import (
    DatasourceSchemaAssembler,
    ParallelTableSchemaBuilder,
    compute_visibility_fingerprint,
    project_schema_for_restrictions,
)
from metadata.schema_inspector import inspect_sql_database
from auth.user_store import UserStore
from security.endpoint_guard import (
    EndpointSecurityError,
    compute_canonical_db_id,
    validate_database_endpoint,
)
from security.enterprise_auth import (
    AdminAuthorizationError,
    DatabaseAuthorizationError,
    EnterpriseAuthService,
    GENERIC_DB_PERMISSION_DENIED,
)


def _sample_physical_schema(
    db_name: str = "real_estate_db",
    *,
    dialect: str = "postgresql",
    extra_table: bool = False,
    with_invalid_fk: bool = False,
) -> dict[str, Any]:
    tables: dict[str, Any] = {
        "customers": {
            "row_count": 250,
            "columns": {
                "customer_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "full_name": {"type": "VARCHAR(120)", "nullable": False},
                "email": {"type": "VARCHAR(180)", "nullable": True},
                "ssn": {"type": "VARCHAR(20)", "nullable": True},
            },
            "primary_keys": ["customer_id"],
            "foreign_keys": [],
            "indexes": [{"name": "idx_customers_email", "columns": ["email"], "unique": True}],
        },
        "projects": {
            "row_count": 40,
            "columns": {
                "project_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "project_name": {"type": "VARCHAR(150)", "nullable": False},
                "city": {"type": "VARCHAR(80)", "nullable": True},
            },
            "primary_keys": ["project_id"],
            "foreign_keys": [],
            "indexes": [],
        },
        "bookings": {
            "row_count": 1200,
            "columns": {
                "booking_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "customer_id": {"type": "INTEGER", "nullable": False},
                "project_id": {"type": "INTEGER", "nullable": False},
                "sale_amount": {"type": "DECIMAL(14,2)", "nullable": False},
                "booking_date": {"type": "DATE", "nullable": False},
            },
            "primary_keys": ["booking_id"],
            "foreign_keys": [
                {"column": "customer_id", "referred_table": "customers", "referred_column": "customer_id"},
                {"column": "project_id", "referred_table": "projects", "referred_column": "project_id"},
            ],
            "indexes": [],
        },
        "payments": {
            "row_count": 3100,
            "columns": {
                "payment_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "booking_id": {"type": "INTEGER", "nullable": False},
                "paid_amount": {"type": "DECIMAL(14,2)", "nullable": False},
                "paid_on": {"type": "DATE", "nullable": False},
            },
            "primary_keys": ["payment_id"],
            "foreign_keys": [
                {"column": "booking_id", "referred_table": "bookings", "referred_column": "booking_id"},
            ],
            "indexes": [],
        },
        "executive_compensation": {
            "row_count": 15,
            "columns": {
                "exec_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "annual_bonus": {"type": "DECIMAL(14,2)", "nullable": False},
            },
            "primary_keys": ["exec_id"],
            "foreign_keys": [],
            "indexes": [],
        },
    }
    if with_invalid_fk:
        tables["payments"]["foreign_keys"].append(
            {"column": "nonexistent_col", "referred_table": "ghost_table", "referred_column": "id"}
        )
    if extra_table:
        tables["commissions"] = {
            "row_count": 400,
            "columns": {
                "commission_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "booking_id": {"type": "INTEGER", "nullable": False},
                "rate_pct": {"type": "DECIMAL(5,2)", "nullable": False},
            },
            "primary_keys": ["commission_id"],
            "foreign_keys": [
                {"column": "booking_id", "referred_table": "bookings", "referred_column": "booking_id"},
            ],
            "indexes": [],
        }
    return {"dialect": dialect, "database": db_name, "tables": tables}


@pytest.fixture()
def isolated_db(tmp_path: Path) -> str:
    db_file = str(tmp_path / "enterprise_test.db")
    ensure_schema(db_file)
    return db_file


# =============================================================================
# A. SCHEMA CONSTRUCTION, PARALLEL BUILDERS, ASSEMBLY & DRIFT TESTS
# =============================================================================


class TestSchemaConstructionAndParallelBuilders:
    def test_sqlite_and_spreadsheet_discovery(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
        # Real SQLite physical inspection
        sqlite_path = tmp_path / "analytics.sqlite"
        conn = sqlite3.connect(sqlite_path)
        conn.execute("CREATE TABLE projects (project_id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE bookings (booking_id INTEGER PRIMARY KEY, project_id INTEGER REFERENCES projects(project_id), amount REAL)"
        )
        conn.execute("INSERT INTO projects VALUES (1, 'Greenwood Enclave')")
        conn.execute("INSERT INTO bookings VALUES (10, 1, 250000.0)")
        conn.commit()
        conn.close()

        sql_conn = SQLAlchemyConnector("", 0, "", "", str(sqlite_path), dialect="sqlite")
        try:
            phys = inspect_sql_database(sql_conn, sample_size=2)
        finally:
            sql_conn.close()
        assert set(phys["tables"].keys()) == {"projects", "bookings"}
        assert any(
            rel.get("from_table") == "bookings" and rel.get("to_table") == "projects"
            for rel in (phys.get("relationships") or [])
        )

        # Real CSV and multi-sheet Excel discovery
        csv_path = tmp_path / "sales.csv"
        pd.DataFrame({"order_id": [1, 2], "revenue": [100.5, 250.0]}).to_csv(csv_path, index=False)
        csv_sheets = ExcelConnector(csv_path).load_all()
        assert len(csv_sheets) == 1
        assert list(next(iter(csv_sheets.values())).columns) == ["order_id", "revenue"]

        xlsx_path = tmp_path / "workbook.xlsx"
        with pd.ExcelWriter(xlsx_path) as writer:
            pd.DataFrame({"id": [1], "city": ["Austin"]}).to_excel(writer, sheet_name="Cities", index=False)
            pd.DataFrame({"id": [1], "total": [99.0]}).to_excel(writer, sheet_name="Totals", index=False)
        xl_sheets = ExcelConnector(xlsx_path).load_all()
        assert len(xl_sheets) == 2

    def test_parallel_table_builders_respect_bounded_concurrency(self, isolated_db: str):
        active = 0
        peak = 0
        lock = threading.Lock()
        call_count = 0

        def fake_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal active, peak, call_count
            with lock:
                active += 1
                call_count += 1
                peak = max(peak, active)
            time.sleep(0.04)
            with lock:
                active -= 1
            return {
                "table_description": f"AI summary for {table_name}",
                "column_descriptions": {c: f"Semantic {c}" for c in payload["columns"]},
            }

        phys = _sample_physical_schema()
        builder = ParallelTableSchemaBuilder(
            db_path=isolated_db,
            max_concurrency=4,
            model_concurrency=2,
            model_fn=fake_model,
            ai_enabled=True,
        )
        results_list = builder.build_all_tables(
            phys,
            org_id="org_1",
            canonical_db_id="db_abc",
        )
        results = {r.table_name: r for r in results_list}
        assert len(results) == len(phys["tables"])
        assert all(r.status == "completed" for r in results.values())
        assert call_count == len(phys["tables"])
        # Bounded model semaphore must strictly cap concurrent model calls at 2
        assert peak <= 2
        assert peak == 2

    def test_assembler_validates_relationships_and_rejects_invented_fks(self):
        phys = _sample_physical_schema(with_invalid_fk=True)
        builder = ParallelTableSchemaBuilder(ai_enabled=False)
        table_results = builder.build_all_tables(
            phys,
            org_id="org_1",
            canonical_db_id="db_rel",
        )
        assembled = DatasourceSchemaAssembler.assemble(
            org_id="org_1",
            canonical_db_id="db_rel",
            physical_schema=phys,
            table_results=table_results,
        )
        assert assembled.is_complete is True
        rels = assembled.schema.get("relationships") or []
        # Valid 3 physical FKs kept; ghost_table/nonexistent_col FK rejected!
        assert len(rels) == 3
        assert len(assembled.validation_report["rejected_relationships"]) == 1
        assert all(r["to_table"] != "ghost_table" for r in rels)

    def test_partial_failure_isolation_retries_and_no_incomplete_publish(self, isolated_db: str):
        attempts: dict[str, int] = {}

        def flaky_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
            attempts[table_name] = attempts.get(table_name, 0) + 1
            if table_name == "bookings" and attempts[table_name] == 1:
                raise RuntimeError("transient provider timeout")
            if table_name == "payments":
                raise RuntimeError("permanent error for payments")
            return {"description": f"Desc {table_name}", "columns": {}}

        phys = _sample_physical_schema()
        builder = ParallelTableSchemaBuilder(
            db_path=isolated_db,
            max_concurrency=3,
            model_concurrency=2,
            max_retries=1,
            model_fn=flaky_model,
            ai_enabled=True,
        )
        results_list = builder.build_all_tables(
            phys,
            org_id="org_1",
            canonical_db_id="db_partial",
        )
        results = {r.table_name: r for r in results_list}
        # bookings succeeded on retry; payments failed cleanly without breaking sibling tables
        assert results["bookings"].status == "completed"
        assert results["bookings"].attempts == 2
        assert results["payments"].status == "failed"
        assert results["customers"].status == "completed"

        assembled = DatasourceSchemaAssembler.assemble(
            org_id="org_1",
            canonical_db_id="db_partial",
            physical_schema=phys,
            table_results=results_list,
        )
        assert assembled.is_complete is False
        assert "payments" in assembled.failed_tables

        # Service must mark partial snapshot FAILED and NEVER publish it as validated!
        svc = EnterpriseSchemaService(
            db_path=isolated_db,
            model_fn=flaky_model,
            ai_enabled=True,
            max_concurrency=2,
            model_concurrency=2,
        )
        attempts.clear()
        partial_res = svc.resolve_or_build_schema(
            org_id="org_1",
            user_id=1,
            datasource_id="ds_1",
            canonical_db_id="db_partial",
            verified_identity=True,
            physical_schema=phys,
        )
        assert partial_res.get("partial") is True
        assert partial_res["snapshot_version"] is None
        assert "payments" in (partial_res.get("failed_tables") or [])
        failed_snap = svc.catalog.get_snapshot(partial_res["snapshot_id"])
        assert failed_snap["status"] == "failed"

    def test_schema_drift_creates_new_version_and_supersedes_old(self, isolated_db: str):
        calls = 0

        def counting_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return {"table_description": f"AI {table_name}", "column_descriptions": {}}

        svc = EnterpriseSchemaService(db_path=isolated_db, model_fn=counting_model, ai_enabled=True)
        phys_v1 = _sample_physical_schema(extra_table=False)
        res1 = svc.resolve_or_build_schema(
            org_id="org_drift",
            user_id=10,
            datasource_id="ds_10",
            canonical_db_id="db_drift",
            verified_identity=True,
            physical_schema=phys_v1,
        )
        assert res1["reused"] is False
        assert res1["snapshot_version"] == 1
        assert calls == 5

        # Database adds a new table -> drift detected -> v2 published, v1 superseded, incremental reuse!
        phys_v2 = _sample_physical_schema(extra_table=True)
        res2 = svc.resolve_or_build_schema(
            org_id="org_drift",
            user_id=10,
            datasource_id="ds_10",
            canonical_db_id="db_drift",
            verified_identity=True,
            physical_schema=phys_v2,
        )
        assert res2["reused"] is False
        assert res2["snapshot_version"] == 2
        # Only the 1 newly added table (`commissions`) should require a model call via incremental reuse!
        assert res2["model_calls"] == 1
        assert calls == 6

        v1_snap = svc.catalog.get_snapshot(res1["snapshot_id"])
        v2_snap = svc.catalog.get_snapshot(res2["snapshot_id"])
        assert v1_snap["status"] == "superseded"
        assert v2_snap["status"] == "published"
        assert "commissions" not in v1_snap["schema"]["tables"]
        assert "commissions" in v2_snap["schema"]["tables"]


# =============================================================================
# B. MULTI-USER SCHEMA REUSE, PROJECTIONS, OVERLAYS & LEASE DEDUP TESTS
# =============================================================================


class TestMultiUserSchemaReuseAndIsolation:
    def test_snapshot_reuse_overlays_projections_and_account_deletion(self, isolated_db: str):
        model_calls = 0

        def model_fn(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal model_calls
            model_calls += 1
            return {
                "table_description": f"Shared base description for {table_name}",
                "column_descriptions": {c: f"Shared col {c}" for c in payload["columns"]},
            }

        svc = EnterpriseSchemaService(db_path=isolated_db, model_fn=model_fn, ai_enabled=True)
        phys = _sample_physical_schema()

        # 1. Employee A builds and publishes shared immutable snapshot
        res_a = svc.resolve_or_build_schema(
            org_id="org_acme",
            user_id=101,
            datasource_id="conn_a",
            canonical_db_id="db_realestate_01",
            verified_identity=True,
            physical_schema=phys,
        )
        assert res_a["reused"] is False
        assert res_a["model_calls"] == 5
        assert model_calls == 5

        # 2. Employee B connects to the same database -> reuses snapshot with ZERO model calls
        res_b = svc.resolve_or_build_schema(
            org_id="org_acme",
            user_id=102,
            datasource_id="conn_b",
            canonical_db_id="db_realestate_01",
            verified_identity=True,
            physical_schema=phys,
        )
        assert res_b["reused"] is True
        assert res_b["model_calls"] == 0
        assert res_b["snapshot_id"] == res_a["snapshot_id"]
        assert model_calls == 5

        # 3. Employee C has restricted visibility (denied `executive_compensation` table and `customers.ssn` column)
        restrictions_c = {
            "denied_tables": ["executive_compensation"],
            "denied_columns": {"customers": ["ssn"]},
        }
        res_c = svc.resolve_or_build_schema(
            org_id="org_acme",
            user_id=103,
            datasource_id="conn_c",
            canonical_db_id="db_realestate_01",
            verified_identity=True,
            physical_schema=phys,
            restrictions=restrictions_c,
        )
        assert res_c["reused"] is True
        assert res_c.get("projected_from_superset") is True
        assert res_c["model_calls"] == 0
        assert "executive_compensation" not in res_c["schema"]["tables"]
        assert "ssn" not in res_c["schema"]["tables"]["customers"]["columns"]

        # 4. Copy-on-write: Employee B edits descriptions -> Employee A & shared snapshot remain unchanged
        svc.instances.update_private_overlay(
            org_id="org_acme",
            user_id=102,
            datasource_id="conn_b",
            table_descriptions={"bookings": "Employee B private bookings note"},
            column_descriptions={"bookings": {"sale_amount": "Net booked value (private)"}},
        )
        mat_a = svc.instances.materialize_schema(org_id="org_acme", user_id=101, datasource_id="conn_a")
        mat_b = svc.instances.materialize_schema(org_id="org_acme", user_id=102, datasource_id="conn_b")
        snap = svc.catalog.get_snapshot(res_a["snapshot_id"])
        assert mat_b["tables"]["bookings"]["description"] == "Employee B private bookings note"
        assert mat_b["tables"]["bookings"]["columns"]["sale_amount"]["description"] == "Net booked value (private)"
        assert mat_a["tables"]["bookings"]["description"] == "Shared base description for bookings"
        assert snap["schema"]["tables"]["bookings"]["description"] == "Shared base description for bookings"

        # 5. Employee A disconnects/deletes account -> shared snapshot & Employee B instance remain intact
        deleted_count = svc.instances.delete_employee_instances(101)
        assert deleted_count == 1
        assert svc.catalog.get_snapshot(res_a["snapshot_id"]) is not None
        mat_b_after = svc.instances.materialize_schema(org_id="org_acme", user_id=102, datasource_id="conn_b")
        assert mat_b_after["tables"]["bookings"]["description"] == "Employee B private bookings note"

    def test_concurrent_connections_deduplicate_via_db_leases(self, isolated_db: str):
        build_table_calls = 0
        lock = threading.Lock()

        def slow_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal build_table_calls
            time.sleep(0.06)
            with lock:
                build_table_calls += 1
            return {"table_description": f"Concurrent {table_name}", "column_descriptions": {}}

        svc = EnterpriseSchemaService(
            db_path=isolated_db,
            model_fn=slow_model,
            ai_enabled=True,
            max_concurrency=4,
            model_concurrency=4,
        )
        phys = _sample_physical_schema()

        def worker(uid: int) -> dict[str, Any]:
            return svc.resolve_or_build_schema(
                org_id="org_conc",
                user_id=uid,
                datasource_id=f"conn_{uid}",
                canonical_db_id="db_concurrent_01",
                verified_identity=True,
                physical_schema=phys,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(worker, uid) for uid in (201, 202, 203, 204)]
            results = [f.result() for f in futs]

        # All 4 employees converge on the exact same single snapshot ID
        snap_ids = {r["snapshot_id"] for r in results}
        assert len(snap_ids) == 1
        # Only 1 leader built the 5 tables; followers waited on the DB lease and reused it
        assert build_table_calls == 5
        assert sum(1 for r in results if not r["reused"]) == 1
        assert sum(1 for r in results if r["reused"]) == 3

    def test_lease_expiration_recovery(self, isolated_db: str):
        coord = SchemaBuildCoordinator(isolated_db, default_ttl_seconds=5)
        assert coord.acquire_lease("lease_k", "crashed_worker", ttl_seconds=1) is True
        # Active lease cannot be stolen immediately
        assert coord.acquire_lease("lease_k", "new_worker", ttl_seconds=10) is False
        # After expiration, takeover succeeds
        time.sleep(1.15)
        assert coord.acquire_lease("lease_k", "new_worker", ttl_seconds=10) is True
        coord.release_lease("lease_k", "new_worker")

    def test_cross_org_and_unverified_identity_never_share_snapshots(self, isolated_db: str):
        svc = EnterpriseSchemaService(db_path=isolated_db, ai_enabled=False)
        phys = _sample_physical_schema()

        r_org1 = svc.resolve_or_build_schema(
            org_id="org_alpha",
            user_id=1,
            datasource_id="c1",
            canonical_db_id="db_shared_name",
            verified_identity=True,
            physical_schema=phys,
        )
        r_org2 = svc.resolve_or_build_schema(
            org_id="org_beta",
            user_id=2,
            datasource_id="c2",
            canonical_db_id="db_shared_name",
            verified_identity=True,
            physical_schema=phys,
        )
        assert r_org1["snapshot_id"] != r_org2["snapshot_id"]
        assert r_org2["reused"] is False

        # Unverified database identity disables cross-user reuse even inside the same org
        r_u1 = svc.resolve_or_build_schema(
            org_id="org_alpha",
            user_id=11,
            datasource_id="cu1",
            canonical_db_id="",
            verified_identity=False,
            physical_schema=phys,
        )
        r_u2 = svc.resolve_or_build_schema(
            org_id="org_alpha",
            user_id=12,
            datasource_id="cu2",
            canonical_db_id="",
            verified_identity=False,
            physical_schema=phys,
        )
        assert r_u1["snapshot_id"] != r_u2["snapshot_id"]
        assert r_u2["reused"] is False


# =============================================================================
# C. ENTERPRISE RBAC + ABAC, REGISTRY, SSRF & API ENFORCEMENT TESTS
# =============================================================================


class TestEnterprisePermissionsAndSecurity:
    def test_ssrf_and_endpoint_guard(self):
        # Block AWS/GCP/Azure metadata IP and forbidden protocols
        with pytest.raises(EndpointSecurityError):
            validate_database_endpoint("postgresql", "169.254.169.254", 5432, "prod")
        with pytest.raises(EndpointSecurityError):
            validate_database_endpoint("postgresql", "metadata.google.internal", 5432, "prod")
        with pytest.raises(EndpointSecurityError):
            validate_database_endpoint("http", "db.example.com", 80, "prod")
        with pytest.raises(EndpointSecurityError):
            validate_database_endpoint("postgresql", "db.example.com", 70000, "prod")

        # Valid public host passes; canonical identity ignores credentials and stays deterministic
        ep = validate_database_endpoint(
            "postgresql", "db.corp.example.com", 5432, "FinanceDB", allow_private_endpoints=False, resolve_dns=False
        )
        assert ep["dialect"] == "postgresql"
        cid1, v1 = compute_canonical_db_id("org_1", "postgresql", "db.corp.example.com", 5432, "FinanceDB", "public")
        cid2, v2 = compute_canonical_db_id("org_1", "postgres", "DB.CORP.EXAMPLE.COM", 5432, "financedb", "PUBLIC")
        assert v1 is True and v2 is True
        assert cid1 == cid2
        # Different org -> different canonical DB identity
        cid_other_org, _ = compute_canonical_db_id("org_2", "postgresql", "db.corp.example.com", 5432, "FinanceDB", "public")
        assert cid1 != cid_other_org

    def test_four_tier_enterprise_matrix_ceo_separation_and_revocation(self, isolated_db: str):
        auth = UserStore(isolated_db)
        ent = EnterpriseAuthService(isolated_db)

        admin, _ = auth.create_user("Tech Admin", "admin@acme.test", "StrongPass!123")
        t1, _ = auth.create_user("Tier1 Analyst", "t1@acme.test", "StrongPass!123")
        t2, _ = auth.create_user("Tier2 Lead", "t2@acme.test", "StrongPass!123")
        t3, _ = auth.create_user("Tier3 Director", "t3@acme.test", "StrongPass!123")
        ceo, _ = auth.create_user("Chief Exec", "ceo@acme.test", "StrongPass!123")
        other_org_user, _ = auth.create_user("Outsider", "out@rival.test", "StrongPass!123")

        org = ent.create_organization("Acme Corp", slug="acme-corp", enforce_registry=True)
        org_rival = ent.create_organization("Rival Corp", slug="rival-corp", enforce_registry=True)

        tier1 = ent.create_tier(org["id"], "Tier 1", rank=1)
        tier2 = ent.create_tier(org["id"], "Tier 2", rank=2)
        tier3 = ent.create_tier(org["id"], "Tier 3", rank=3)
        tier4 = ent.create_tier(org["id"], "Tier 4", rank=4)

        # Assign employees (CEO has Tier 4 business access, is_org_admin=False; Admin has is_org_admin=True)
        ent.assign_employee_profile(admin["id"], org_id=org["id"], tier_id=tier1["id"], is_org_admin=True)
        ent.assign_employee_profile(t1["id"], org_id=org["id"], tier_id=tier1["id"])
        ent.assign_employee_profile(t2["id"], org_id=org["id"], tier_id=tier2["id"])
        ent.assign_employee_profile(t3["id"], org_id=org["id"], tier_id=tier3["id"])
        ent.assign_employee_profile(ceo["id"], org_id=org["id"], tier_id=tier4["id"], is_org_admin=False, is_platform_admin=False)
        ent.assign_employee_profile(other_org_user["id"], org_id=org_rival["id"])

        # Register 7 customer-data databases (accessible to all 4 tiers: min_tier_rank=None)
        customer_dbs = []
        for idx in range(1, 8):
            customer_dbs.append(
                ent.register_database(
                    org_id=org["id"],
                    name=f"CustomerDB-{idx}",
                    classification="customer",
                    min_tier_rank=None,
                    dialect="postgresql",
                    host=f"cust{idx}.db.acme.internal",
                    port=5432,
                    database_name=f"customer_{idx}",
                    registered_by_user_id=admin["id"],
                )
            )
        # Register Tier 1-4 internal databases
        internal_dbs = {}
        for rank in (1, 2, 3, 4):
            internal_dbs[rank] = ent.register_database(
                org_id=org["id"],
                name=f"InternalTier{rank}",
                classification=f"internal_tier_{rank}",
                min_tier_rank=rank,
                dialect="postgresql",
                host=f"tier{rank}.db.acme.internal",
                port=5432,
                database_name=f"internal_t{rank}",
                registered_by_user_id=admin["id"],
            )

        # CEO (Tier 4) MUST NOT be able to perform technical admin actions!
        with pytest.raises(AdminAuthorizationError):
            ent.register_database(
                org_id=org["id"],
                name="ShadowDB",
                classification="internal",
                min_tier_rank=1,
                dialect="postgresql",
                host="shadow.db.acme.internal",
                port=5432,
                database_name="shadow",
                registered_by_user_id=ceo["id"],
            )

        # Verify exact visible database counts for all 4 tiers
        assert len(ent.list_visible_databases(t1["id"])) == 7 + 1
        assert len(ent.list_visible_databases(t2["id"])) == 7 + 2
        assert len(ent.list_visible_databases(t3["id"])) == 7 + 3
        assert len(ent.list_visible_databases(ceo["id"])) == 7 + 4
        assert len(ent.list_visible_databases(other_org_user["id"])) == 0

        # Tier 1 submitting credentials for Tier 3 DB fails with generic message (no existence leak!)
        with pytest.raises(DatabaseAuthorizationError) as exc_info:
            ent.authorize_connection_submission(
                t1["id"],
                dialect="postgresql",
                host="tier3.db.acme.internal",
                port=5432,
                database_name="internal_t3",
            )
        assert str(exc_info.value) == GENERIC_DB_PERMISSION_DENIED

        # Tier 1 submitting arbitrary unregistered endpoint ALSO fails with the exact same generic message
        with pytest.raises(DatabaseAuthorizationError) as exc_unreg:
            ent.authorize_connection_submission(
                t1["id"],
                dialect="postgresql",
                host="arbitrary-unknown.db.acme.internal",
                port=5432,
                database_name="random_db",
            )
        assert str(exc_unreg.value) == GENERIC_DB_PERMISSION_DENIED

        # Tier 3 can authorize Tier 1, 2, 3 and customer DBs, but NOT Tier 4
        dec_t3_ok = ent.authorize_connection_submission(
            t3["id"], dialect="postgresql", host="tier3.db.acme.internal", port=5432, database_name="internal_t3"
        )
        assert dec_t3_ok.allowed is True
        with pytest.raises(DatabaseAuthorizationError):
            ent.authorize_connection_submission(
                t3["id"], dialect="postgresql", host="tier4.db.acme.internal", port=5432, database_name="internal_t4"
            )

        # Explicit deny overrides tier allowance, and revoking grant restores or blocks appropriately
        deny_grant = ent.grant_database_access(
            org_id=org["id"],
            registry_id=internal_dbs[2]["id"],
            subject_type="user",
            subject_id=str(t2["id"]),
            actions=["execute_query", "read_schema", "connect_database"],
            effect="deny",
            granted_by_user_id=admin["id"],
        )
        assert ent.authorize_registry_database(t2["id"], internal_dbs[2]["id"], "execute_query").allowed is False
        ent.revoke_grant(deny_grant["id"], actor_user_id=admin["id"])
        assert ent.authorize_registry_database(t2["id"], internal_dbs[2]["id"], "execute_query").allowed is True

        # Revoking employee completely immediately blocks all actions
        ent.revoke_employee_access(t2["id"], actor_user_id=admin["id"])
        assert ent.authorize_registry_database(t2["id"], customer_dbs[0]["id"], "execute_query").allowed is False
        assert ent.list_visible_databases(t2["id"]) == []

    def test_api_end_to_end_pre_credential_rejection_revocation_and_overlays(
        self, isolated_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        import web_api.server as srv

        users = UserStore(isolated_db)
        dbs = DatabaseStore(isolated_db)
        ent = EnterpriseAuthService(isolated_db)
        ks = KnowledgeStore(isolated_db, storage_dir=tmp_path / "kstore")
        catalog = EnterpriseSchemaService(db_path=isolated_db, ai_enabled=False)

        monkeypatch.setattr(srv, "USERS", users)
        monkeypatch.setattr(srv, "DBS", dbs)
        monkeypatch.setattr(srv, "ENTERPRISE_AUTH", ent)
        monkeypatch.setattr(srv, "KNOWLEDGE", ks)
        monkeypatch.setattr(srv, "SCHEMA_CATALOG", catalog)
        monkeypatch.setattr(srv, "DB_PATH", isolated_db)
        srv._workspaces.clear()

        admin, _ = users.create_user("API Admin", "api_admin@corp.test", "StrongPass!123")
        t1, _ = users.create_user("API Tier1", "api_t1@corp.test", "StrongPass!123")
        ceo, _ = users.create_user("API CEO", "api_ceo@corp.test", "StrongPass!123")

        org = ent.create_organization("API Corp", slug="api-corp", enforce_registry=True)
        tier1 = ent.create_tier(org["id"], "Tier 1", rank=1)
        tier4 = ent.create_tier(org["id"], "Tier 4", rank=4)
        ent.assign_employee_profile(admin["id"], org_id=org["id"], tier_id=tier1["id"], is_org_admin=True)
        ent.assign_employee_profile(t1["id"], org_id=org["id"], tier_id=tier1["id"])
        ent.assign_employee_profile(ceo["id"], org_id=org["id"], tier_id=tier4["id"], is_org_admin=False)

        def _client_for(email: str) -> TestClient:
            c = TestClient(srv.app)
            r = c.post("/api/auth/login", json={"email": email, "password": "StrongPass!123"})
            assert r.status_code == 200
            return c

        admin_client = _client_for("api_admin@corp.test")
        t1_client = _client_for("api_t1@corp.test")
        ceo_client = _client_for("api_ceo@corp.test")

        # Admin registers a Tier 3 DB via API; CEO attempting the same gets 403
        reg_payload = {
            "org_id": org["id"],
            "name": "Tier3 Secret Finance",
            "classification": "internal_tier_3",
            "min_tier_rank": 3,
            "dialect": "mysql",
            "host": "finance3.corp.internal",
            "port": 3306,
            "database_name": "finance_t3",
        }
        r_ceo_reg = ceo_client.post("/api/admin/registry/databases", json=reg_payload)
        assert r_ceo_reg.status_code == 403

        r_admin_reg = admin_client.post("/api/admin/registry/databases", json=reg_payload)
        assert r_admin_reg.status_code == 200

        # Tier 1 sees 0 databases; CEO sees 1 database via /api/registry/databases
        assert len(t1_client.get("/api/registry/databases").json()["databases"]) == 0
        assert len(ceo_client.get("/api/registry/databases").json()["databases"]) == 1

        # Tier 1 submits credentials for Tier 3 DB -> REJECTED 403 BEFORE credential persistence!
        r_conn_deny = t1_client.post(
            "/api/databases",
            json={
                "label": "Sneaky Finance",
                "host": "finance3.corp.internal",
                "port": 3306,
                "username": "readonly",
                "password": "secret-password",
                "database": "finance_t3",
                "dialect": "mysql",
            },
        )
        assert r_conn_deny.status_code == 403
        assert r_conn_deny.json()["detail"] == GENERIC_DB_PERMISSION_DENIED
        # Confirm ZERO credentials were saved in database_connections!
        assert dbs.list_connections(t1["id"]) == []

        # Now register a Tier 1 SQLite-backed connection (simulated via SQLite connector attached to workspace)
        sqlite_path = tmp_path / "t1_live.sqlite"
        sc = sqlite3.connect(sqlite_path)
        sc.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, amount REAL)")
        sc.execute("INSERT INTO orders VALUES (1, 500.0)")
        sc.commit()
        sc.close()

        reg_t1 = ent.register_database(
            org_id=org["id"],
            name="Tier1 Orders",
            classification="customer",
            min_tier_rank=1,
            dialect="mysql",
            host="orders.corp.internal",
            port=3306,
            database_name="orders_db",
            registered_by_user_id=admin["id"],
        )
        saved = dbs.add_connection(
            t1["id"],
            "Orders",
            "orders.corp.internal",
            3306,
            "u",
            "p",
            "orders_db",
            dialect="mysql",
            org_id=org["id"],
            registry_id=reg_t1["id"],
            canonical_db_id=reg_t1["canonical_db_id"],
        )
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
        ws_t1 = srv.workspace(t1["id"])
        live_conn = SQLAlchemyConnector(
            "", 0, "", "", str(sqlite_path), connection_id=saved["id"], dialect="sqlite"
        )
        ws_t1.connectors[saved["id"]] = live_conn
        try:
            # Tier 1 fetches schema -> succeeds via enterprise snapshot catalog
            r_schema_ok = t1_client.get(f"/api/schema?source_id={saved['id']}")
            assert r_schema_ok.status_code == 200
            sql_payload = r_schema_ok.json()["schema"]["sql"]
            db_entry = (sql_payload.get("databases") or sql_payload).get(saved["id"]) or {}
            assert "orders" in (db_entry.get("tables") or {})

            # Update private overlay via API -> succeeds
            r_ov = t1_client.put(
                f"/api/schema/instance/{saved['id']}/overlay",
                json={"table_descriptions": {"orders": "Private analyst description"}},
            )
            assert r_ov.status_code == 200
            assert r_ov.json()["instance_version"] >= 2

            # Revoke Tier 1 employee -> immediate 403 on BOTH /api/schema AND /api/chat/ask AND /api/query-history!
            r_rev = admin_client.post(f"/api/admin/employees/{t1['id']}/revoke")
            assert r_rev.status_code == 200

            r_schema_rev = t1_client.get(f"/api/schema?source_id={saved['id']}")
            assert r_schema_rev.status_code == 403

            r_ask_rev = t1_client.post(
                "/api/chat/ask",
                json={"question": "Total order amount", "source_id": saved["id"]},
            )
            assert r_ask_rev.status_code == 403

            r_hist_rev = t1_client.get("/api/query-history")
            assert r_hist_rev.status_code == 403
        finally:
            live_conn.close()


# =============================================================================
# D. DOCUMENT KNOWLEDGE SCOPING (PRIVATE vs ORG-APPROVED) TESTS
# =============================================================================


class TestDocumentKnowledgeScoping:
    def test_private_isolation_org_approval_compatibility_and_revocation(
        self, isolated_db: str, tmp_path: Path
    ):
        clear_retrieval_cache()
        ks = KnowledgeStore(isolated_db, storage_dir=tmp_path / "kdocs")
        phys = _sample_physical_schema()
        schema_fp = compute_schema_fingerprint(phys)

        # Employee 1 uploads a private document for datasource ds_emp1
        doc_emp1, _ = ks.save_validated_document(
            user_id=501,
            datasource_id="ds_emp1",
            original_filename="booking_metrics.md",
            stored_filename="enc_1.bin",
            file_ext=".md",
            file_size=512,
            file_hash="hash_doc_1",
            target_fingerprint="tfp_1",
            schema_fingerprint=schema_fp,
            match_status="MATCHED",
            match_score=0.95,
            match_report={"matched": ["bookings"]},
            extracted={
                "tables": {"bookings": {"definition": "Confirmed real estate unit reservations."}},
                "calculations": {"Net Bookings": {"definition": "SUM(bookings.sale_amount)"}},
                "business_terms": {"GAV": {"definition": "Gross Allocated Value from bookings.sale_amount"}},
            },
            relationships=[],
            summary={"tables": 1},
            activate_immediately=True,
        )

        # Before org approval: Employee 2 in same org sees NOTHING (strict private default)
        ret_emp2_before = retrieve_for_datasource(
            ks,
            user_id=502,
            datasource_id="ds_emp2",
            question="What is GAV and Net Bookings?",
            db_schema=phys,
            org_id="org_docs",
            canonical_db_id="cdb_real_estate",
        )
        assert ret_emp2_before is None

        # Admin explicitly approves doc_emp1 for organization scope
        org_summary = ks.approve_document_for_org(
            501,
            "ds_emp1",
            doc_emp1["id"],
            org_id="org_docs",
            canonical_db_id="cdb_real_estate",
            approved_by_user_id=999,
        )
        assert org_summary is not None
        assert org_summary["knowledge_version"] == 1
        clear_retrieval_cache()

        # Now Employee 2 retrieves approved org knowledge at query time!
        ret_emp2_after = retrieve_for_datasource(
            ks,
            user_id=502,
            datasource_id="ds_emp2",
            question="What is GAV and Net Bookings?",
            db_schema=phys,
            org_id="org_docs",
            canonical_db_id="cdb_real_estate",
        )
        assert ret_emp2_after is not None
        assert "GAV" in ret_emp2_after["business_terms"]
        assert "Net Bookings" in ret_emp2_after["calculations"]

        # Employee in a DIFFERENT org still cannot retrieve org_docs knowledge
        ret_other_org = retrieve_for_datasource(
            ks,
            user_id=601,
            datasource_id="ds_other",
            question="What is GAV and Net Bookings?",
            db_schema=phys,
            org_id="org_other",
            canonical_db_id="cdb_real_estate",
        )
        assert ret_other_org is None

        # Incompatible schema fingerprint blocks stale org knowledge from silently applying
        drifted_phys = _sample_physical_schema(extra_table=True)
        eff_drifted = ks.get_effective_knowledge(
            502,
            "ds_emp2",
            org_id="org_docs",
            canonical_db_id="cdb_real_estate",
            schema_fp=compute_schema_fingerprint(drifted_phys),
        )
        assert eff_drifted is None

        # Deleting learned knowledge recomputes org_shared_knowledge and invalidates access
        ks.delete_learned_knowledge(501, "ds_emp1", doc_emp1["id"])
        clear_retrieval_cache()
        assert ks.get_org_shared_knowledge("org_docs", "cdb_real_estate") is None
        ret_emp2_deleted = retrieve_for_datasource(
            ks,
            user_id=502,
            datasource_id="ds_emp2",
            question="What is GAV and Net Bookings?",
            db_schema=phys,
            org_id="org_docs",
            canonical_db_id="cdb_real_estate",
        )
        assert ret_emp2_deleted is None


# =============================================================================
# E. QUERY HISTORY OWNERSHIP & ISOLATION TESTS
# =============================================================================


class TestQueryHistoryOwnership:
    def test_query_history_isolated_by_user_and_org(self, isolated_db: str):
        record_query(
            "Total bookings for Q1",
            "SELECT SUM(sale_amount) FROM bookings",
            stage="executed",
            dialect="postgresql",
            database_id="ds_1",
            execution_status="success",
            user_id=701,
            org_id="org_a",
            db_path=isolated_db,
        )
        record_query(
            "Executive payroll summary",
            "SELECT SUM(annual_bonus) FROM executive_compensation",
            stage="executed",
            dialect="postgresql",
            database_id="ds_2",
            execution_status="success",
            user_id=702,
            org_id="org_a",
            db_path=isolated_db,
        )

        hist_701 = list_user_query_history(701, org_id="org_a", db_path=isolated_db)
        hist_702 = list_user_query_history(702, org_id="org_a", db_path=isolated_db)
        hist_wrong_org = list_user_query_history(701, org_id="org_b", db_path=isolated_db)

        assert len(hist_701) == 1
        assert hist_701[0]["question"] == "Total bookings for Q1"
        assert len(hist_702) == 1
        assert hist_702[0]["question"] == "Executive payroll summary"
        assert hist_wrong_org == []
