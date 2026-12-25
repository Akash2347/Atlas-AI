"""Regression tests for Excel (.xlsx) and CSV (.csv) Schema Snapshot Reuse.

Covers all required scenarios:
  1. Same multi-sheet Excel file uploaded by two employees -> pre-parse cache hit, 0 parse/builder/LLM calls,
     independent employee instances, copy-on-write private overlay, safe deletion of Employee 1's file.
  2. Same CSV file uploaded by two employees -> pre-parse cache hit, 0 parse/builder/LLM calls.
  3. Identical content under different filenames -> exact snapshot reuse.
  4. Same filename with different content -> distinct canonical file ID, never reuses incompatible snapshot.
  5. Different Excel sheet structures -> builds new snapshot.
  6. Changed CSV headers or column types -> builds new snapshot.
  7. Different organizations -> never shares snapshots across org boundaries.
  8. Concurrent uploads -> DB build lease deduplication; failed first build -> never publishes & retries cleanly.
"""
from __future__ import annotations

import io
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from auth.user_store import UserStore
from connectors.excel_connector import ExcelConnector
from db.engine import ensure_schema
from metadata.schema_catalog import (
    EnterpriseSchemaService,
    build_file_physical_schema,
)
from metadata.schema_engine import ParallelTableSchemaBuilder
from security.endpoint_guard import (
    FILE_PARSER_VERSION,
    compute_canonical_file_id,
    compute_file_content_hash,
)
from security.enterprise_auth import EnterpriseAuthService


def _make_xlsx_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)
    return buf.getvalue()


def _make_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import web_api.server as srv

    db_file = str(tmp_path / "file_reuse_test.db")
    ensure_schema(db_file)
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    users = UserStore(db_file)
    ent = EnterpriseAuthService(db_file)
    llm_calls = {"count": 0}

    def fake_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        llm_calls["count"] += 1
        return {
            "description": f"AI description for sheet {table_name}",
            "columns": {c: f"Semantic {c}" for c in payload["columns"]},
        }

    catalog = EnterpriseSchemaService(db_path=db_file, model_fn=fake_model, ai_enabled=True)

    monkeypatch.setattr(srv, "USERS", users)
    monkeypatch.setattr(srv, "ENTERPRISE_AUTH", ent)
    monkeypatch.setattr(srv, "SCHEMA_CATALOG", catalog)
    monkeypatch.setattr(srv, "DB_PATH", db_file)
    monkeypatch.setattr(srv, "UPLOAD_ROOT", upload_dir)
    srv._workspaces.clear()

    return {
        "srv": srv,
        "db_file": db_file,
        "upload_dir": upload_dir,
        "users": users,
        "ent": ent,
        "catalog": catalog,
        "llm_calls": llm_calls,
    }


def _login_client(srv, email: str, password: str = "StrongPass!123") -> TestClient:
    c = TestClient(srv.app)
    r = c.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200
    return c


def test_excel_two_employees_pre_parse_reuse_overlays_and_deletion(
    isolated_env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    srv = isolated_env["srv"]
    users = isolated_env["users"]
    llm_calls = isolated_env["llm_calls"]
    caplog.set_level(logging.INFO, logger="atlas.schema_catalog")

    u1, _ = users.create_user("Emp One", "xl1@corp.test", "StrongPass!123")
    u2, _ = users.create_user("Emp Two", "xl2@corp.test", "StrongPass!123")
    c1 = _login_client(srv, "xl1@corp.test")
    c2 = _login_client(srv, "xl2@corp.test")

    xlsx_bytes = _make_xlsx_bytes({
        "Bookings": pd.DataFrame({"booking_id": [1, 2], "amount": [1000.0, 2500.0]}),
        "Projects": pd.DataFrame({"project_id": [10, 20], "city": ["Austin", "Seattle"]}),
    })

    # Instrument real ExcelConnector.load_all and ParallelTableSchemaBuilder.build_table
    orig_load_all = ExcelConnector.load_all
    orig_build_table = ParallelTableSchemaBuilder.build_table
    parse_calls = {"count": 0}
    builder_calls = {"count": 0}

    def counted_load_all(self, *a, **kw):
        parse_calls["count"] += 1
        return orig_load_all(self, *a, **kw)

    def counted_build_table(self, *a, **kw):
        builder_calls["count"] += 1
        return orig_build_table(self, *a, **kw)

    monkeypatch.setattr(ExcelConnector, "load_all", counted_load_all)
    monkeypatch.setattr(ParallelTableSchemaBuilder, "build_table", counted_build_table)

    # Employee 1 uploads Q1_Report.xlsx and fetches schema -> parses once, builds 2 sheets (2 LLM calls)
    up1 = c1.post(
        "/api/files",
        files={"file": ("Q1_Report.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up1.status_code == 200
    assert up1.json()["snapshot_reused"] is False
    sid1 = up1.json()["source_id"]
    fname1 = up1.json()["filename"]

    s1 = c1.get(f"/api/schema?source_id={sid1}")
    assert s1.status_code == 200
    b1 = s1.json()
    assert b1["reuse"]["reused"] is False
    assert b1["reuse"]["model_calls"] == 2
    assert b1["reuse"]["table_builder_invocations"] == 2
    assert parse_calls["count"] == 1
    assert builder_calls["count"] == 2
    assert llm_calls["count"] == 2

    # Reset counters before Employee 2 uploads the EXACT SAME bytes under a DIFFERENT filename!
    parse_calls["count"] = 0
    builder_calls["count"] = 0
    llm_before_u2 = llm_calls["count"]

    up2 = c2.post(
        "/api/files",
        files={"file": ("Renamed_Workbook.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up2.status_code == 200
    assert up2.json()["snapshot_reused"] is True
    sid2 = up2.json()["source_id"]

    s2 = c2.get(f"/api/schema?source_id={sid2}")
    assert s2.status_code == 200
    b2 = s2.json()
    assert b2["reuse"]["reused"] is True
    assert b2["reuse"]["pre_parse_hit"] is True
    assert b2["reuse"]["snapshot_id"] == b1["reuse"]["snapshot_id"]
    assert b2["reuse"]["instance_id"] != b1["reuse"]["instance_id"]
    assert b2["reuse"]["parse_invocations"] == 0
    assert b2["reuse"]["model_calls"] == 0
    assert b2["reuse"]["table_builder_invocations"] == 0
    # Strict instrumentation proof: ZERO pandas parsing, ZERO table builders, ZERO LLM calls!
    assert parse_calls["count"] == 0
    assert builder_calls["count"] == 0
    assert llm_calls["count"] == llm_before_u2

    # Structured observability logs emitted
    assert "CACHE_HIT" in caplog.text
    assert "SNAPSHOT_REUSED" in caplog.text
    assert "EMPLOYEE_INSTANCE_CREATED" in caplog.text

    # Private copy-on-write overlay on Employee 2 does not affect Employee 1 or shared snapshot
    ov = c2.put(
        f"/api/schema/instance/{sid2}/overlay",
        json={"table_descriptions": {"Bookings": "Employee 2 private bookings summary"}},
    )
    assert ov.status_code == 200
    s2_after = c2.get(f"/api/schema?source_id={sid2}").json()
    s1_after = c1.get(f"/api/schema?source_id={sid1}").json()
    u2_bookings_key = f"{up2.json()['filename']}::Bookings"
    u1_bookings_key = f"{fname1}::Bookings"
    assert s2_after["schema"]["excel"][u2_bookings_key]["description"] == "Employee 2 private bookings summary"
    assert s1_after["schema"]["excel"][u1_bookings_key]["description"] == "AI description for sheet Bookings"

    # Deleting Employee 1's file preserves shared snapshot & Employee 2's schema!
    del1 = c1.delete(f"/api/files/{fname1}")
    assert del1.status_code == 200
    assert isolated_env["catalog"].catalog.get_snapshot(b1["reuse"]["snapshot_id"]) is not None
    assert c2.get(f"/api/schema?source_id={sid2}").status_code == 200


def test_csv_two_employees_reuse_and_content_vs_filename_isolation(
    isolated_env, monkeypatch: pytest.MonkeyPatch
):
    srv = isolated_env["srv"]
    users = isolated_env["users"]
    llm_calls = isolated_env["llm_calls"]

    users.create_user("CSV Emp1", "csv1@corp.test", "StrongPass!123")
    users.create_user("CSV Emp2", "csv2@corp.test", "StrongPass!123")
    users.create_user("CSV Emp3", "csv3@corp.test", "StrongPass!123")
    c1 = _login_client(srv, "csv1@corp.test")
    c2 = _login_client(srv, "csv2@corp.test")
    c3 = _login_client(srv, "csv3@corp.test")

    csv_v1 = _make_csv_bytes(pd.DataFrame({"order_id": [1, 2], "revenue": [100.0, 200.0]}))
    # Same filename, DIFFERENT headers/types
    csv_v2 = _make_csv_bytes(pd.DataFrame({"order_id": ["A1", "A2"], "revenue": [100.0, 200.0], "region": ["US", "EU"]}))

    orig_load_all = ExcelConnector.load_all
    parse_calls = {"count": 0}

    def counted_load_all(self, *a, **kw):
        parse_calls["count"] += 1
        return orig_load_all(self, *a, **kw)

    monkeypatch.setattr(ExcelConnector, "load_all", counted_load_all)

    # Employee 1 uploads sales.csv
    up1 = c1.post("/api/files", files={"file": ("sales.csv", csv_v1, "text/csv")})
    assert up1.status_code == 200
    s1 = c1.get(f"/api/schema?source_id={up1.json()['source_id']}").json()
    assert s1["reuse"]["reused"] is False
    assert llm_calls["count"] == 1

    # Employee 2 uploads identical CSV bytes under a DIFFERENT filename -> pre-parse cache hit!
    parse_calls["count"] = 0
    up2 = c2.post("/api/files", files={"file": ("copy_of_sales.csv", csv_v1, "text/csv")})
    assert up2.status_code == 200
    assert up2.json()["snapshot_reused"] is True
    s2 = c2.get(f"/api/schema?source_id={up2.json()['source_id']}").json()
    assert s2["reuse"]["reused"] is True
    assert s2["reuse"]["pre_parse_hit"] is True
    assert s2["reuse"]["snapshot_id"] == s1["reuse"]["snapshot_id"]
    assert parse_calls["count"] == 0
    assert llm_calls["count"] == 1

    # Employee 3 uploads DIFFERENT content under the EXACT SAME filename (`sales.csv`) -> MUST NOT REUSE!
    parse_calls["count"] = 0
    up3 = c3.post("/api/files", files={"file": ("sales.csv", csv_v2, "text/csv")})
    assert up3.status_code == 200
    assert up3.json()["snapshot_reused"] is False
    s3 = c3.get(f"/api/schema?source_id={up3.json()['source_id']}").json()
    assert s3["reuse"]["reused"] is False
    assert s3["reuse"]["snapshot_id"] != s1["reuse"]["snapshot_id"]
    assert parse_calls["count"] == 1
    assert llm_calls["count"] == 2


def test_different_excel_sheet_structures_and_cross_org_isolation(isolated_env):
    srv = isolated_env["srv"]
    users = isolated_env["users"]
    ent = isolated_env["ent"]
    llm_calls = isolated_env["llm_calls"]

    u_alpha, _ = users.create_user("Alpha User", "alpha@org.test", "StrongPass!123")
    u_beta, _ = users.create_user("Beta User", "beta@org.test", "StrongPass!123")
    org_a = ent.create_organization("Org Alpha", slug="org-alpha", enforce_registry=False)
    org_b = ent.create_organization("Org Beta", slug="org-beta", enforce_registry=False)
    ent.assign_employee_profile(u_alpha["id"], org_id=org_a["id"])
    ent.assign_employee_profile(u_beta["id"], org_id=org_b["id"])

    ca = _login_client(srv, "alpha@org.test")
    cb = _login_client(srv, "beta@org.test")

    xlsx_1 = _make_xlsx_bytes({"SheetA": pd.DataFrame({"id": [1], "val": [10]})})
    xlsx_2 = _make_xlsx_bytes({
        "SheetA": pd.DataFrame({"id": [1], "val": [10]}),
        "SheetB": pd.DataFrame({"id": [1], "label": ["x"]}),
    })

    # Org Alpha uploads xlsx_1
    up_a1 = ca.post("/api/files", files={"file": ("wb.xlsx", xlsx_1, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    sa1 = ca.get(f"/api/schema?source_id={up_a1.json()['source_id']}").json()
    assert sa1["reuse"]["reused"] is False

    # Org Alpha uploads xlsx_2 (different sheet structure) -> new snapshot, not reused!
    up_a2 = ca.post("/api/files", files={"file": ("wb.xlsx", xlsx_2, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    sa2 = ca.get(f"/api/schema?source_id={up_a2.json()['source_id']}").json()
    assert sa2["reuse"]["reused"] is False
    assert sa2["reuse"]["snapshot_id"] != sa1["reuse"]["snapshot_id"]

    # Org Beta uploads IDENTICAL xlsx_1 bytes -> MUST NOT REUSE Org Alpha's snapshot!
    calls_before_beta = llm_calls["count"]
    up_b1 = cb.post("/api/files", files={"file": ("wb.xlsx", xlsx_1, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert up_b1.json()["snapshot_reused"] is False
    sb1 = cb.get(f"/api/schema?source_id={up_b1.json()['source_id']}").json()
    assert sb1["reuse"]["reused"] is False
    assert sb1["reuse"]["snapshot_id"] != sa1["reuse"]["snapshot_id"]
    assert llm_calls["count"] == calls_before_beta + 1


def test_concurrent_file_uploads_and_failed_build_recovery(tmp_path: Path):
    db_file = str(tmp_path / "file_conc.db")
    ensure_schema(db_file)

    csv_bytes = _make_csv_bytes(pd.DataFrame({"id": [1, 2], "score": [95.0, 88.5]}))
    fhash = compute_file_content_hash(csv_bytes)
    cfile_id, verified = compute_canonical_file_id("org_conc", ".csv", fhash, parser_version=FILE_PARSER_VERSION)
    assert verified is True

    df = pd.DataFrame({"id": [1, 2], "score": [95.0, 88.5]})
    phys = build_file_physical_schema({"CSV": df}, file_ext=".csv", file_hash=fhash, parser_version=FILE_PARSER_VERSION)

    # 1. Concurrent cold-start builds deduplicate via DB-backed schema_build_leases
    calls = 0
    lock = threading.Lock()

    def slow_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        time.sleep(0.05)
        with lock:
            calls += 1
        return {"description": f"AI {table_name}", "columns": {c: f"Col {c}" for c in payload["columns"]}}

    svc = EnterpriseSchemaService(db_path=db_file, model_fn=slow_model, ai_enabled=True)

    def run_emp(uid: int):
        return svc.resolve_or_build_file_schema(
            org_id="org_conc",
            user_id=uid,
            datasource_id=f"file:sales_{uid}.csv",
            canonical_file_id=cfile_id,
            verified_identity=True,
            file_ext=".csv",
            file_hash=fhash,
            parser_version=FILE_PARSER_VERSION,
            physical_schema_fn=lambda: phys,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(run_emp, uid) for uid in (1, 2, 3, 4)]]

    assert len({r["snapshot_id"] for r in results}) == 1
    assert sum(1 for r in results if not r["reused"]) == 1
    assert sum(1 for r in results if r["reused"]) == 3
    assert calls == 1

    # 2. Failed build never publishes incomplete snapshot; subsequent retry succeeds cleanly
    should_fail = True

    def flaky_model(table_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if should_fail:
            raise RuntimeError("transient LLM outage")
        return {"description": f"Recovered {table_name}", "columns": {}}

    svc_fail = EnterpriseSchemaService(db_path=db_file, model_fn=flaky_model, ai_enabled=True)
    cfile_fail, _ = compute_canonical_file_id("org_fail", ".csv", fhash, parser_version=FILE_PARSER_VERSION)

    r_fail = svc_fail.resolve_or_build_file_schema(
        org_id="org_fail",
        user_id=10,
        datasource_id="file:retry_a.csv",
        canonical_file_id=cfile_fail,
        verified_identity=True,
        file_ext=".csv",
        file_hash=fhash,
        parser_version=FILE_PARSER_VERSION,
        physical_schema_fn=lambda: phys,
    )
    assert r_fail.get("partial") is True
    assert r_fail["snapshot_version"] is None
    assert svc_fail.catalog.get_snapshot(r_fail["snapshot_id"])["status"] == "failed"

    should_fail = False
    r_ok = svc_fail.resolve_or_build_file_schema(
        org_id="org_fail",
        user_id=11,
        datasource_id="file:retry_b.csv",
        canonical_file_id=cfile_fail,
        verified_identity=True,
        file_ext=".csv",
        file_hash=fhash,
        parser_version=FILE_PARSER_VERSION,
        physical_schema_fn=lambda: phys,
    )
    assert r_ok.get("partial") is not True
    assert svc_fail.catalog.get_snapshot(r_ok["snapshot_id"])["status"] == "published"
