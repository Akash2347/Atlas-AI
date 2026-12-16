"""Comprehensive security regression tests for confirmed vulnerabilities and controls.

All tests execute against isolated temporary SQLite databases and temporary upload
directories — never touching the live PostgreSQL `atlas_ai` database or user files.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web_api.server as srv
from auth.user_store import UserStore
from connectors.database_store import DatabaseStore
from email_service.account_store import EmailAccountStore
from knowledge.store import KnowledgeStore
from memory.chat_history import ChatHistory
from memory.dashboard_store import DashboardStore
from security.sql_validator import validate_select


@pytest.fixture()
def isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "sec_audit_test.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    key_file = tmp_path / ".fernet_test.key"

    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("EMAIL_CREDENTIAL_KEY_FILE", str(key_file))
    monkeypatch.setenv("ATLAS_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge_docs"))

    monkeypatch.setattr(srv, "USERS", UserStore(db_file))
    monkeypatch.setattr(srv, "CHATS", ChatHistory(db_file))
    monkeypatch.setattr(srv, "DBS", DatabaseStore(db_file))
    monkeypatch.setattr(srv, "EMAILS", EmailAccountStore(db_file))
    monkeypatch.setattr(srv, "DASHBOARDS", DashboardStore(db_file))
    monkeypatch.setattr(srv, "KNOWLEDGE", KnowledgeStore(db_file))
    monkeypatch.setattr(srv, "UPLOAD_ROOT", upload_dir)
    monkeypatch.setattr(srv, "_workspaces", {})
    monkeypatch.setattr(srv, "_login_attempts", {})
    monkeypatch.setattr(srv, "_rate_buckets", {})

    return TestClient(srv.app)


def _signup_client(client: TestClient, name: str, email: str, password: str = "StrongPass!234"):
    resp = client.post("/api/auth/signup", json={"name": name, "email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["user"]


def test_vuln01_spa_fallback_blocks_absolute_and_traversal_file_reads():
    """VULN-01: spa_fallback must never serve host files via Windows drive letters or traversal."""
    env_abs = Path(".env").resolve().as_posix()
    client = TestClient(srv.app)
    for attack_path in (
        f"/{env_abs}",
        "/C:/Windows/win.ini",
        "/../../.env",
        "/%2e%2e/%2e%2e/.env",
        "/\\\\localhost\\c$\\Windows\\win.ini",
    ):
        resp = client.get(attack_path)
        assert resp.status_code == 200
        assert "DATABASE_URL=" not in resp.text
        assert "NVIDIA_API_KEY=" not in resp.text
        assert "[extensions]" not in resp.text
        assert "<!doctype html>" in resp.text.lower() or "<html" in resp.text.lower()


def test_vuln02_sql_validator_blocks_comment_bypass_and_unsafe_functions():
    """VULN-02: Reject --comment without space, dangerous DB functions, and DDL/DML."""
    schema = {"tables": {"orders": {"columns": {"id": {"type": "INT"}, "amount": {"type": "DECIMAL"}}}}}

    # Valid SELECT still passes
    ok_sql = validate_select("SELECT id, amount FROM orders", schema=schema, dialect="mssql")
    assert ok_sql == "SELECT id, amount FROM orders"

    blocked_queries = [
        ("SELECT id FROM orders --nospacecomment", "mssql"),
        ("SELECT id FROM orders --nospacecomment", "postgres"),
        ("SELECT id FROM orders /* inline comment */", "mysql"),
        ("SELECT id FROM orders # hash comment", "mysql"),
        ("SELECT id FROM orders; DROP TABLE orders", "mysql"),
        ("SELECT LOAD_FILE('/etc/passwd')", "mysql"),
        ("SELECT OPENDATASOURCE('SQLNCLI', 'Data Source=x')", "mssql"),
        ("SELECT DBLINK('host=attacker', 'SELECT 1')", "postgres"),
        ("SELECT LO_IMPORT('/etc/passwd')", "postgres"),
        ("SELECT PG_STAT_FILE('/etc/passwd')", "postgres"),
        ("SELECT PG_TERMINATE_BACKEND(123)", "postgres"),
        ("SELECT XP_CMDSHELL('whoami')", "mssql"),
        ("WITH c AS (DELETE FROM orders RETURNING id) SELECT * FROM c", "postgres"),
        ("PRAGMA database_list", "sqlite"),
        ("ATTACH DATABASE 'x.db' AS x", "sqlite"),
    ]
    for sql, dialect in blocked_queries:
        with pytest.raises(ValueError):
            validate_select(sql, schema=schema, dialect=dialect)


def test_vuln03_email_idor_returns_404_not_500_and_isolates_accounts(isolated_app: TestClient):
    """VULN-03: Cross-user email account delete/default must return 404 (not 500) and never mutate."""
    client_a = TestClient(srv.app)
    client_b = TestClient(srv.app)
    _signup_client(client_a, "Alice", "alice@example.com")
    _signup_client(client_b, "Bob", "bob@example.com")

    added = client_a.post(
        "/api/email/accounts",
        json={"email": "alice@gmail.com", "password": "app-password-1234", "smtp_host": "smtp.gmail.com", "smtp_port": 587},
    )
    assert added.status_code == 200, added.text
    account_id = added.json()["id"]

    # Bob tries to delete or set-default Alice's email account
    del_resp = client_b.delete(f"/api/email/accounts/{account_id}")
    assert del_resp.status_code == 404

    def_resp = client_b.post(f"/api/email/accounts/{account_id}/default")
    assert def_resp.status_code == 404

    # Alice's account is still intact
    listed = client_a.get("/api/email/accounts").json()
    assert len(listed) == 1 and listed[0]["id"] == account_id


def test_vuln04_spreadsheet_upload_validation_blocks_spoofed_xxe_and_traversal(isolated_app: TestClient):
    """VULN-04: Reject spoofed binaries, XXE DOCTYPE in .xlsx, ZIP traversal, and binary CSV."""
    _signup_client(isolated_app, "Analyst", "analyst@example.com")

    # 1. Renamed PE executable pretending to be .xlsx
    r1 = isolated_app.post(
        "/api/files",
        files={"file": ("malware.xlsx", b"MZ\x90\x00\x03\x00\x00\x00", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r1.status_code == 400

    # 2. .xlsx ZIP containing <!DOCTYPE> XXE payload
    buf_xxe = io.BytesIO()
    with zipfile.ZipFile(buf_xxe, "w") as zf:
        zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><workbook/>')
    r2 = isolated_app.post(
        "/api/files",
        files={"file": ("xxe.xlsx", buf_xxe.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r2.status_code == 400
    assert "xml" in r2.text.lower() or "unsafe" in r2.text.lower()

    # 3. .xlsx ZIP containing path traversal entry
    buf_trav = io.BytesIO()
    with zipfile.ZipFile(buf_trav, "w") as zf:
        zf.writestr("../../evil.txt", "pwned")
    r3 = isolated_app.post(
        "/api/files",
        files={"file": ("trav.xlsx", buf_trav.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r3.status_code == 400

    # 4. Binary file pretending to be .csv
    r4 = isolated_app.post(
        "/api/files",
        files={"file": ("fake.csv", b"\x00\x01\x02binary\x00data", "text/csv")},
    )
    assert r4.status_code == 400

    # 5. Valid CSV still succeeds and can be deleted cleanly
    r5 = isolated_app.post(
        "/api/files",
        files={"file": ("sales.csv", b"region,amount\nNorth,100\nSouth,200\n", "text/csv")},
    )
    assert r5.status_code == 200, r5.text
    uploaded_name = r5.json()["filename"]
    assert isolated_app.delete(f"/api/files/{uploaded_name}").status_code == 200


def test_vuln05_logout_revokes_both_recorded_and_legacy_unrecorded_tokens(isolated_app: TestClient):
    """VULN-05: Logout must revoke even a signed token that has no prior row in user_sessions."""
    user = _signup_client(isolated_app, "SessionUser", "sess@example.com")

    # Forge a valid server-signed legacy token not recorded in user_sessions
    legacy_token = srv.SIGNER.dumps({"user_id": user["id"], "sid": "legacy-unrecorded-sid"})
    legacy_client = TestClient(srv.app)
    legacy_client.cookies.set(srv.COOKIE, legacy_token)

    assert legacy_client.get("/api/auth/me").status_code == 200
    assert legacy_client.post("/api/auth/logout").status_code == 200

    # Replay of the logged-out token must be rejected with 401
    replay_client = TestClient(srv.app)
    replay_client.cookies.set(srv.COOKIE, legacy_token)
    assert replay_client.get("/api/auth/me").status_code == 401


def test_vuln06_rate_limiting_auth_signup_and_login(isolated_app: TestClient):
    """VULN-06: Signup and login endpoints enforce rate limits."""
    for i in range(10):
        resp = isolated_app.post(
            "/api/auth/signup",
            json={"name": f"U{i}", "email": f"u{i}@example.com", "password": "StrongPass!234"},
        )
        assert resp.status_code == 200
    blocked = isolated_app.post(
        "/api/auth/signup",
        json={"name": "Overflow", "email": "overflow@example.com", "password": "StrongPass!234"},
    )
    assert blocked.status_code == 429

    # Login brute-force protection
    for _ in range(10):
        r = isolated_app.post("/api/auth/login", json={"email": "u0@example.com", "password": "WrongPassword!"})
        assert r.status_code == 401
    r_block = isolated_app.post("/api/auth/login", json={"email": "u0@example.com", "password": "WrongPassword!"})
    assert r_block.status_code == 429


def test_vuln07_vuln08_security_headers_csrf_origin_and_health_sanitization(isolated_app: TestClient):
    """VULN-07 & VULN-08: Verify CSP/Permissions-Policy headers, CSRF origin blocks, and no PID leak."""
    health = isolated_app.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert "process_id" not in body
    assert health.headers.get("x-content-type-options") == "nosniff"
    assert health.headers.get("x-frame-options") == "DENY"
    assert health.headers.get("referrer-policy") == "no-referrer"
    assert "camera=()" in (health.headers.get("permissions-policy") or "")
    assert "frame-ancestors 'none'" in (health.headers.get("content-security-policy") or "")
    assert health.headers.get("cache-control") == "no-store"

    # Cross-origin mutation must be rejected with 403
    evil_origin = isolated_app.post(
        "/api/auth/login",
        json={"email": "x@example.com", "password": "password123"},
        headers={"Origin": "https://evil.example"},
    )
    assert evil_origin.status_code == 403

    # Cross-site Fetch Metadata without Origin must be rejected with 403
    evil_fetch = isolated_app.post(
        "/api/auth/login",
        json={"email": "x@example.com", "password": "password123"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert evil_fetch.status_code == 403
