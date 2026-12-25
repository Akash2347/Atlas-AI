"""Regression tests for Atlas AI Schema Snapshot & Document Enrichment Reuse (Scenarios A–H).

Validates:
  A. Same org, same physical DB (including localhost/127.0.0.1 & schema formatting variants),
     same permissions, same documents -> second employee reuses base snapshot with 0 table builders
     and 0 LLM calls, gets an independent employee schema instance, and emits structured logs.
  B. Same org & DB, different employee permissions -> reuses compatible base snapshot with safe
     permission-filtered projection; also verifies different permission metadata yielding identical
     effective visibility produces the exact same visibility_fingerprint.
  C. Same DB, same documents uploaded independently (even under different filenames) -> identical
     SHA-256 content hash + extraction version reuses validated extraction (0 extraction invocations)
     while keeping unshared private documents strictly isolated.
  D. Same filename, different document content -> never reuses incompatible enrichment.
  E. Genuine schema drift -> logs CACHE_MISS with differing structural_fingerprint, publishes v2,
     preserves immutable v1 as superseded.
  F. Different organizations -> never share snapshots or document enrichment.
  G. Concurrent connections -> deduplicates via DB-backed distributed build leases.
  H. First build fails -> never publishes incomplete snapshot; subsequent retry succeeds cleanly.
"""
from __future__ import annotations

import io
import json
import logging
import sqlite3
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from auth.user_store import UserStore
from connectors.database_store import DatabaseStore
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from db.engine import ensure_schema
from knowledge.processor import (
    DOCUMENT_EXTRACTION_VERSION,
    process_document_upload,
)
from knowledge.store import KnowledgeStore
from metadata.schema_catalog import EnterpriseSchemaService
from metadata.schema_engine import compute_visibility_fingerprint
from security.endpoint_guard import compute_canonical_db_id
from security.enterprise_auth import EnterpriseAuthService


def _minimal_docx_bytes(text: str) -> bytes:
    """Create a valid minimal .docx archive containing the provided paragraph text."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        escaped = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        paragraphs = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in escaped.splitlines())
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{paragraphs}</w:body></w:document>",
        )
    return buf.getvalue()


def _sample_db_schema(*, drifted: bool = False) -> dict[str, Any]:
    tables: dict[str, Any] = {
        "projects": {
            "row_count": 20,
            "columns": {
                "project_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "project_name": {"type": "VARCHAR(120)", "nullable": False},
                "city": {"type": "VARCHAR(80)", "nullable": True},
            },
            "primary_keys": ["project_id"],
        },
        "bookings": {
            "row_count": 500,
            "columns": {
                "booking_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "project_id": {"type": "INTEGER", "nullable": False},
                "sale_amount": {"type": "DECIMAL(14,2)", "nullable": False},
                "booking_date": {"type": "DATE", "nullable": False},
            },
            "primary_keys": ["booking_id"],
        },
        "executive_payroll": {
            "row_count": 10,
            "columns": {
                "emp_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "salary": {"type": "DECIMAL(14,2)", "nullable": False},
            },
            "primary_keys": ["emp_id"],
        },
    }
    rels = [
        {
            "from_table": "bookings",
            "from_columns": ["project_id"],
            "to_table": "projects",
            "to_columns": ["project_id"],
        }
    ]
    if drifted:
        tables["payments"] = {
            "row_count": 900,
            "columns": {
                "payment_id": {"type": "INTEGER", "primary_key": True, "nullable": False},
                "booking_id": {"type": "INTEGER", "nullable": False},
                "paid_amount": {"type": "DECIMAL(14,2)", "nullable": False},
            },
            "primary_keys": ["payment_id"],
        }
        rels.append({
            "from_table": "payments",
            "from_columns": ["booking_id"],
            "to_table": "bookings",
            "to_columns": ["booking_id"],
        })
    return {"dialect": "mssql", "database": "RealEstateDB", "tables": tables, "relationships": rels}


@pytest.fixture()
def isolated_db(tmp_path: Path) -> str:
    db_file = str(tmp_path / "reuse_regression.db")
    ensure_schema(db_file)
    return db_file


# =============================================================================
# SCENARIO A: Same org, same physical DB, same permissions -> exact reuse
# =============================================================================


def test_scenario_a_two_accounts_same_org_db_reuse_snapshot_via_api(
    isolated_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import web_api.server as srv

    caplog.set_level(logging.INFO, logger="atlas.schema_catalog")

    users = UserStore(isolated_db)
    dbs = DatabaseStore(isolated_db)
    ent = EnterpriseAuthService(isolated_db)
    ks = KnowledgeStore(isolated_db, storage_dir=tmp_path / "kstore")

    llm_calls = 0

    def fake_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal llm_calls
        llm_calls += 1
        return {
            "description": f"AI description for {table_name}",
            "columns": {c: f"Column {c}" for c in payload["columns"]},
        }

    catalog = EnterpriseSchemaService(db_path=isolated_db, model_fn=fake_model, ai_enabled=True)

    monkeypatch.setattr(srv, "USERS", users)
    monkeypatch.setattr(srv, "DBS", dbs)
    monkeypatch.setattr(srv, "ENTERPRISE_AUTH", ent)
    monkeypatch.setattr(srv, "KNOWLEDGE", ks)
    monkeypatch.setattr(srv, "SCHEMA_CATALOG", catalog)
    monkeypatch.setattr(srv, "DB_PATH", isolated_db)
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOTS", str(tmp_path))
    srv._workspaces.clear()

    # Create physical test DB
    sqlite_path = tmp_path / "realestate.sqlite"
    sc = sqlite3.connect(sqlite_path)
    sc.execute("CREATE TABLE projects (project_id INTEGER PRIMARY KEY, project_name TEXT NOT NULL)")
    sc.execute("CREATE TABLE bookings (booking_id INTEGER PRIMARY KEY, project_id INTEGER REFERENCES projects(project_id), sale_amount REAL)")
    sc.execute("INSERT INTO projects VALUES (1, 'Greenwood Enclave')")
    sc.execute("INSERT INTO bookings VALUES (101, 1, 450000.0)")
    sc.commit()
    sc.close()

    # Create two normal user accounts via signup-equivalent UserStore (no manual admin org setup!)
    u1, _ = users.create_user("Employee One", "emp1@atlas.test", "StrongPass!123")
    u2, _ = users.create_user("Employee Two", "emp2@atlas.test", "StrongPass!123")
    assert u1["org_id"] == u2["org_id"] == "org_default"

    # Connect Employee 1 using "127.0.0.1" + schema "" and Employee 2 using "localhost" + schema "dbo"
    dec1 = ent.authorize_connection_submission(
        u1["id"], dialect="mssql", host="127.0.0.1", port=1433, database_name="RealEstateDB", schema_name=""
    )
    dec2 = ent.authorize_connection_submission(
        u2["id"], dialect="mssql", host="localhost", port=1433, database_name="realestatedb", schema_name="dbo"
    )
    assert dec1.org_id == dec2.org_id
    assert dec1.canonical_db_id == dec2.canonical_db_id
    assert dec1.verified_identity is True and dec2.verified_identity is True

    c1 = dbs.add_connection(
        u1["id"], "RealEstateDB", "127.0.0.1", 1433, "u1", "p1", "RealEstateDB",
        dialect="mssql", schema_name="", org_id=dec1.org_id, canonical_db_id=dec1.canonical_db_id,
    )
    c2 = dbs.add_connection(
        u2["id"], "My RealEstate Copy", "localhost", 1433, "u2", "p2", "realestatedb",
        dialect="mssql", schema_name="dbo", org_id=dec2.org_id, canonical_db_id=dec2.canonical_db_id,
    )

    srv.workspace(u1["id"]).connectors[c1["id"]] = SQLAlchemyConnector(
        "", 0, "", "", str(sqlite_path), connection_id=c1["id"], dialect="sqlite"
    )
    srv.workspace(u2["id"]).connectors[c2["id"]] = SQLAlchemyConnector(
        "", 0, "", "", str(sqlite_path), connection_id=c2["id"], dialect="sqlite"
    )

    client1 = TestClient(srv.app)
    client2 = TestClient(srv.app)
    assert client1.post("/api/auth/login", json={"email": "emp1@atlas.test", "password": "StrongPass!123"}).status_code == 200
    assert client2.post("/api/auth/login", json={"email": "emp2@atlas.test", "password": "StrongPass!123"}).status_code == 200

    try:
        # Employee 1 builds snapshot once (2 tables -> 2 LLM calls)
        r1 = client1.get(f"/api/schema?source_id={c1['id']}")
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["reuse"]["reused"] is False
        assert body1["reuse"]["cache_decision"] == "SNAPSHOT_BUILD_STARTED"
        assert body1["reuse"]["model_calls"] == 2
        assert body1["reuse"]["table_builder_invocations"] == 2
        assert llm_calls == 2

        # Employee 2 calls /api/schema -> MUST REUSE Employee 1's snapshot with ZERO LLM/builder calls!
        r2 = client2.get(f"/api/schema?source_id={c2['id']}")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["reuse"]["reused"] is True
        assert body2["reuse"]["cache_decision"] == "SNAPSHOT_REUSED"
        assert body2["reuse"]["snapshot_id"] == body1["reuse"]["snapshot_id"]
        assert body2["reuse"]["instance_id"] != body1["reuse"]["instance_id"]
        assert body2["reuse"]["model_calls"] == 0
        assert body2["reuse"]["table_builder_invocations"] == 0
        assert llm_calls == 2  # Unchanged!

        # Verify structured observability events were logged without secrets
        log_text = caplog.text
        assert "CACHE_MISS" in log_text
        assert "SNAPSHOT_BUILD_STARTED" in log_text
        assert "CACHE_HIT" in log_text
        assert "SNAPSHOT_REUSED" in log_text
        assert "EMPLOYEE_INSTANCE_CREATED" in log_text
        assert "StrongPass!123" not in log_text
    finally:
        for uid in (u1["id"], u2["id"]):
            for conn in srv.workspace(uid).connectors.values():
                conn.close()


# =============================================================================
# SCENARIO B: Different employee permissions + identical effective visibility
# =============================================================================


def test_scenario_b_permission_projection_and_visibility_stability(isolated_db: str):
    phys = _sample_db_schema()

    # Different permission metadata producing IDENTICAL effective visibility -> identical fingerprint!
    vfp_empty = compute_visibility_fingerprint(phys, restrictions={})
    vfp_irrelevant_deny = compute_visibility_fingerprint(phys, restrictions={"denied_tables": ["does_not_exist"]})
    vfp_explicit_allow_all = compute_visibility_fingerprint(
        phys, restrictions={"allowed_tables": ["projects", "bookings", "executive_payroll"]}
    )
    assert vfp_empty == vfp_irrelevant_deny == vfp_explicit_allow_all

    # Different effective visibility -> distinct fingerprint!
    vfp_restricted = compute_visibility_fingerprint(phys, restrictions={"denied_tables": ["executive_payroll"]})
    assert vfp_restricted != vfp_empty

    calls = 0

    def model_fn(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"description": f"Desc {table_name}", "columns": {c: f"Col {c}" for c in payload["columns"]}}

    svc = EnterpriseSchemaService(db_path=isolated_db, model_fn=model_fn, ai_enabled=True)

    # Employee 1 (unrestricted) builds base snapshot
    r1 = svc.resolve_or_build_schema(
        org_id="org_perm", user_id=1, datasource_id="ds_1", canonical_db_id="cdb_1",
        verified_identity=True, physical_schema=phys, restrictions={},
    )
    assert r1["reused"] is False
    assert calls == 3

    # Employee 2 (different metadata, same effective visibility) -> exact CACHE_HIT!
    r2 = svc.resolve_or_build_schema(
        org_id="org_perm", user_id=2, datasource_id="ds_2", canonical_db_id="cdb_1",
        verified_identity=True, physical_schema=phys, restrictions={"denied_tables": ["nonexistent_table"]},
    )
    assert r2["reused"] is True
    assert r2["snapshot_id"] == r1["snapshot_id"]
    assert r2["model_calls"] == 0
    assert calls == 3

    # Employee 3 (denied executive_payroll) -> reuses superset snapshot with permission-filtered projection!
    r3 = svc.resolve_or_build_schema(
        org_id="org_perm", user_id=3, datasource_id="ds_3", canonical_db_id="cdb_1",
        verified_identity=True, physical_schema=phys, restrictions={"denied_tables": ["executive_payroll"]},
    )
    assert r3["reused"] is True
    assert r3.get("projected_from_superset") is True
    assert r3["snapshot_id"] == r1["snapshot_id"]
    assert r3["model_calls"] == 0
    assert "executive_payroll" not in r3["schema"]["tables"]
    assert set(r3["schema"]["tables"].keys()) == {"projects", "bookings"}
    assert calls == 3


# =============================================================================
# SCENARIO C & D: Document enrichment reuse by content hash (not filename!)
# =============================================================================


def test_scenario_c_and_d_document_enrichment_reuse_and_filename_safety(
    isolated_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ks = KnowledgeStore(isolated_db, storage_dir=tmp_path / "docs_cd")
    phys = _sample_db_schema()

    doc_content_v1 = (
        "RealEstateDB Database Documentation\n"
        "Table: projects - Contains real estate project master records including project_id, project_name, and city.\n"
        "Table: bookings - Contains unit booking records with booking_id, project_id, sale_amount, and booking_date.\n"
        "Relationship: bookings.project_id -> projects.project_id\n"
        "Metric: Total Sales = SUM(bookings.sale_amount)\n"
        "Business Term: GAV means Gross Allocated Value computed from bookings.sale_amount.\n"
    )
    doc_bytes_v1 = _minimal_docx_bytes(doc_content_v1)

    doc_content_v2 = (
        "RealEstateDB Database Documentation Revised\n"
        "Table: projects - Master table of active residential projects with project_id, project_name, city.\n"
        "Table: bookings - Commercial booking ledger with booking_id, project_id, sale_amount, booking_date.\n"
        "Metric: Net Revenue = SUM(bookings.sale_amount) * 0.95\n"
    )
    doc_bytes_v2 = _minimal_docx_bytes(doc_content_v2)

    # Track real invocations of extract_structured_knowledge
    import knowledge.processor as kp
    real_extract = kp.extract_structured_knowledge
    extract_calls = 0

    def counting_extract(*args, **kwargs):
        nonlocal extract_calls
        extract_calls += 1
        return real_extract(*args, **kwargs)

    monkeypatch.setattr(kp, "extract_structured_knowledge", counting_extract)

    # Employee 1 uploads doc_bytes_v1
    up1 = process_document_upload(
        ks,
        user_id=10,
        datasource_id="ds_emp10",
        filename="RealEstate_Doc.docx",
        raw_bytes=doc_bytes_v1,
        db_schema=phys,
        database_name="RealEstateDB",
        org_id="org_shared",
        canonical_db_id="cdb_realestate",
    )
    assert up1["rejected"] is False
    assert up1["reused_enrichment"] is False
    assert up1["extraction_invocations"] == 1
    assert extract_calls == 1

    # Private isolation check: Employee 2 has NOT uploaded yet -> sees ZERO private knowledge from Employee 1!
    assert ks.get_active_knowledge(20, "ds_emp20") is None

    # Scenario C: Employee 2 independently uploads IDENTICAL bytes under a DIFFERENT filename -> REUSES extraction!
    up2 = process_document_upload(
        ks,
        user_id=20,
        datasource_id="ds_emp20",
        filename="Renamed_Copy_Of_Doc.docx",
        raw_bytes=doc_bytes_v1,
        db_schema=phys,
        database_name="RealEstateDB",
        org_id="org_shared",
        canonical_db_id="cdb_realestate",
    )
    assert up2["rejected"] is False
    assert up2["reused_enrichment"] is True
    assert up2["extraction_invocations"] == 0
    assert extract_calls == 1  # Zero redundant extraction!
    assert up2["document"]["id"] != up1["document"]["id"]  # Independent employee doc record!

    # Scenario D: Employee 3 uploads DIFFERENT content under the EXACT SAME filename -> MUST NOT REUSE!
    up3 = process_document_upload(
        ks,
        user_id=30,
        datasource_id="ds_emp30",
        filename="RealEstate_Doc.docx",
        raw_bytes=doc_bytes_v2,
        db_schema=phys,
        database_name="RealEstateDB",
        org_id="org_shared",
        canonical_db_id="cdb_realestate",
    )
    assert up3["rejected"] is False
    assert up3["reused_enrichment"] is False
    assert up3["extraction_invocations"] == 1
    assert extract_calls == 2

    # Scenario F (docs): Employee 4 in a DIFFERENT organization uploads identical bytes -> MUST NOT REUSE across orgs!
    up4 = process_document_upload(
        ks,
        user_id=40,
        datasource_id="ds_emp40",
        filename="RealEstate_Doc.docx",
        raw_bytes=doc_bytes_v1,
        db_schema=phys,
        database_name="RealEstateDB",
        org_id="org_rival",
        canonical_db_id="cdb_realestate",
    )
    assert up4["rejected"] is False
    assert up4["reused_enrichment"] is False
    assert up4["extraction_invocations"] == 1
    assert extract_calls == 3


# =============================================================================
# SCENARIO E, F, G, H: Drift, Cross-Org, Concurrency Leases & Failed Build Retry
# =============================================================================


def test_scenario_e_structural_drift_logs_mismatch_and_versions_snapshot(
    isolated_db: str, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="atlas.schema_catalog")
    calls = 0

    def model_fn(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"description": f"AI {table_name}", "columns": {c: f"C {c}" for c in payload["columns"]}}

    svc = EnterpriseSchemaService(db_path=isolated_db, model_fn=model_fn, ai_enabled=True)
    r1 = svc.resolve_or_build_schema(
        org_id="org_e", user_id=1, datasource_id="ds_1", canonical_db_id="cdb_e",
        verified_identity=True, physical_schema=_sample_db_schema(drifted=False),
    )
    assert r1["snapshot_version"] == 1
    assert calls == 3

    caplog.clear()
    r2 = svc.resolve_or_build_schema(
        org_id="org_e", user_id=2, datasource_id="ds_2", canonical_db_id="cdb_e",
        verified_identity=True, physical_schema=_sample_db_schema(drifted=True),
    )
    assert r2["reused"] is False
    assert r2["snapshot_version"] == 2
    assert r2["model_calls"] == 1  # Incremental: only new `payments` table rebuilt!
    assert svc.catalog.get_snapshot(r1["snapshot_id"])["status"] == "superseded"
    assert svc.catalog.get_snapshot(r2["snapshot_id"])["status"] == "published"
    assert "structural_fingerprint" in caplog.text


def test_scenario_f_different_organizations_never_share_snapshots(isolated_db: str):
    calls = 0

    def model_fn(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"description": f"AI {table_name}", "columns": {}}

    svc = EnterpriseSchemaService(db_path=isolated_db, model_fn=model_fn, ai_enabled=True)
    phys = _sample_db_schema()
    cid_a, va = compute_canonical_db_id("org_a", "mssql", "127.0.0.1", 1433, "RealEstateDB")
    cid_b, vb = compute_canonical_db_id("org_b", "mssql", "127.0.0.1", 1433, "RealEstateDB")
    assert va and vb and cid_a != cid_b

    ra = svc.resolve_or_build_schema(
        org_id="org_a", user_id=1, datasource_id="ds_a", canonical_db_id=cid_a,
        verified_identity=True, physical_schema=phys,
    )
    rb = svc.resolve_or_build_schema(
        org_id="org_b", user_id=2, datasource_id="ds_b", canonical_db_id=cid_b,
        verified_identity=True, physical_schema=phys,
    )
    assert ra["snapshot_id"] != rb["snapshot_id"]
    assert rb["reused"] is False
    assert calls == 6


def test_scenario_g_concurrent_connections_deduplicate_via_lease(isolated_db: str):
    calls = 0
    lock = threading.Lock()

    def slow_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        time.sleep(0.05)
        with lock:
            calls += 1
        return {"description": f"AI {table_name}", "columns": {}}

    svc = EnterpriseSchemaService(
        db_path=isolated_db, model_fn=slow_model, ai_enabled=True, max_concurrency=3, model_concurrency=3
    )
    phys = _sample_db_schema()

    def run_emp(uid: int):
        return svc.resolve_or_build_schema(
            org_id="org_g", user_id=uid, datasource_id=f"ds_{uid}", canonical_db_id="cdb_g",
            verified_identity=True, physical_schema=phys,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(run_emp, uid) for uid in (1, 2, 3, 4)]]

    assert len({r["snapshot_id"] for r in results}) == 1
    assert sum(1 for r in results if not r["reused"]) == 1
    assert sum(1 for r in results if r["reused"]) == 3
    assert calls == 3


def test_scenario_h_failed_first_build_allows_safe_subsequent_retry(isolated_db: str):
    should_fail = True

    def recoverable_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if should_fail and table_name == "bookings":
            raise RuntimeError("transient LLM outage")
        return {"description": f"AI {table_name}", "columns": {}}

    svc = EnterpriseSchemaService(db_path=isolated_db, model_fn=recoverable_model, ai_enabled=True)
    phys = _sample_db_schema()

    # First attempt fails on bookings -> snapshot marked failed, NOT published
    r_fail = svc.resolve_or_build_schema(
        org_id="org_h", user_id=1, datasource_id="ds_1", canonical_db_id="cdb_h",
        verified_identity=True, physical_schema=phys,
    )
    assert r_fail.get("partial") is True
    assert r_fail["snapshot_version"] is None
    assert svc.catalog.get_snapshot(r_fail["snapshot_id"])["status"] == "failed"

    # Model recovers -> second employee retries cleanly and publishes v1
    should_fail = False
    r_ok = svc.resolve_or_build_schema(
        org_id="org_h", user_id=2, datasource_id="ds_2", canonical_db_id="cdb_h",
        verified_identity=True, physical_schema=phys,
    )
    assert r_ok.get("partial") is not True
    assert r_ok["snapshot_version"] is not None and r_ok["snapshot_version"] >= 1
    assert svc.catalog.get_snapshot(r_ok["snapshot_id"])["status"] == "published"

    # Third employee immediately reuses the published v1 snapshot
    r_reuse = svc.resolve_or_build_schema(
        org_id="org_h", user_id=3, datasource_id="ds_3", canonical_db_id="cdb_h",
        verified_identity=True, physical_schema=phys,
    )
    assert r_reuse["reused"] is True
    assert r_reuse["snapshot_id"] == r_ok["snapshot_id"]
    assert r_reuse["model_calls"] == 0
