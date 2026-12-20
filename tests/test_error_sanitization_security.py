"""Regression and security tests for centralized backend error sanitization and logging."""
from __future__ import annotations

import json
import logging
import smtplib
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import OperationalError

from agent.gemini_qwen_pipeline import ModelGatewayError, _gateway_error
from web_api import server
from web_api.error_handling import (
    DEFAULT_USER_ERROR,
    SAFE_MESSAGES,
    is_unsafe_error_text,
    redact_sensitive,
    sanitize_user_message,
)
from web_api.formatters import public_dashboard, public_result


@pytest.fixture()
def auth_client(tmp_path, monkeypatch):
    """Isolated authenticated FastAPI TestClient using temporary SQLite stores."""
    db_path = tmp_path / "atlas_test.db"
    monkeypatch.setattr(server, "USERS", server.UserStore(db_path))
    monkeypatch.setattr(server, "CHATS", server.ChatHistory(db_path))
    monkeypatch.setattr(server, "DBS", server.DatabaseStore(db_path))
    monkeypatch.setattr(server, "EMAILS", server.EmailAccountStore(db_path))
    monkeypatch.setattr(server, "DASHBOARDS", server.DashboardStore(db_path))
    monkeypatch.setattr(server, "KNOWLEDGE", server.KnowledgeStore(db_path))
    monkeypatch.setattr(server, "UPLOAD_ROOT", tmp_path / "uploads")
    server._workspaces.clear()
    server._login_attempts.clear()
    server._rate_buckets.clear()

    client = TestClient(server.app, raise_server_exceptions=False)
    resp = client.post(
        "/api/auth/signup",
        json={"name": "Test User", "email": "tester@example.com", "password": "Password123!"},
    )
    assert resp.status_code == 200, resp.text
    user = resp.json()["user"]
    return client, user


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ev = None
        data = None
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = line.split(":", 1)[1].strip()
        if ev and data:
            events.append((ev, json.loads(data)))
    return events


def test_secret_redaction_strips_keys_tokens_passwords_and_dsns():
    raw = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secretpayload.sig "
        "x-api-key: nvapi-supersecretkey1234567890 "
        "OpenAI key sk-proj-abc1234567890XYZ failed while connecting to "
        "postgresql+psycopg2://admin:TopSecretPass@10.0.0.5:5432/prod_db "
        "and DRIVER={ODBC Driver 18};SERVER=sql.internal;UID=sa;PWD=MySqlPassword!;"
    )
    redacted = redact_sensitive(raw)
    for secret in (
        "eyJhbGciOiJIUzI1NiJ9",
        "nvapi-supersecretkey1234567890",
        "sk-proj-abc1234567890XYZ",
        "TopSecretPass",
        "MySqlPassword!",
        "10.0.0.5:5432/prod_db",
    ):
        assert secret not in redacted


def test_unsafe_detector_catches_technical_and_preserves_validation():
    unsafe_samples = [
        'Traceback (most recent call last):\n  File "C:\\Users\\admin\\app.py", line 10',
        "OperationalError: (pyodbc.OperationalError) SELECT * FROM users WHERE id = 1",
        "postgresql://admin:pass@localhost:5432/atlas",
        '{"error": {"message": "Incorrect API key provided: sk-1234567890abcdef"}}',
        "Check the backend error log. Reference: abc123",
        "Failed to connect to http://127.0.0.1:11434/api/chat",
    ]
    for sample in unsafe_samples:
        assert is_unsafe_error_text(sample) is True
        assert sanitize_user_message(sample) == DEFAULT_USER_ERROR

    safe_samples = [
        "Invalid email or password.",
        "Document exceeds the 20 MB upload limit.",
        "Please upload an Excel workbook (.xlsx or .xls) or CSV file (.csv).",
        "Missing required field: email.",
    ]
    for sample in safe_samples:
        assert is_unsafe_error_text(sample) is False
        assert sanitize_user_message(sample) == sample


def test_unhandled_database_exception_never_exposes_sql_or_dsn_and_logs_correlation_id(auth_client, monkeypatch, caplog):
    client, _ = auth_client
    caplog.set_level(logging.ERROR, logger="atlas.errors")

    def boom(_user_id):
        raise OperationalError(
            "SELECT secret_col FROM payroll WHERE ssn = '123-45-6789'",
            {},
            Exception("could not connect to postgresql://dbuser:SuperSecret99@10.0.0.9:5432/hr"),
        )

    monkeypatch.setattr(server.CHATS, "get_chats", boom)
    resp = client.get("/api/chats")

    assert resp.status_code == 502
    body = resp.json()
    cid = body["error"]["correlation_id"]
    assert cid
    assert resp.headers.get("X-Correlation-ID") == cid
    assert body["detail"] == SAFE_MESSAGES["DATABASE_ERROR"]
    assert body["error"]["code"] == "DATABASE_ERROR"

    raw_text = resp.text
    for forbidden in ("SELECT", "payroll", "SuperSecret99", "postgresql://", "OperationalError", "Traceback", "10.0.0.9"):
        assert forbidden not in raw_text

    # Verify server-side log contains correlation_id and redacted secrets
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert cid in log_text
    assert "SuperSecret99" not in log_text
    assert "10.0.0.9:5432/hr" not in log_text


def test_provider_auth_failure_sanitized_in_http_and_logs(auth_client, monkeypatch, caplog):
    client, _ = auth_client
    caplog.set_level(logging.ERROR)

    def fail_draft(*_args, **_kwargs):
        raise _gateway_error(
            "openai",
            "gpt-5",
            RuntimeError('401 Unauthorized: Incorrect API key sk-live-secret9876543210 Bearer tok_abcdef123456'),
            category="authentication",
            retryable=False,
            status_code=401,
            provider_code="invalid_api_key",
            error_message='{"error": {"message": "Incorrect API key provided: sk-live-secret9876543210"}}',
        )

    # Seed a chat message with rows so /api/email/draft reaches generate_draft
    chat_id = server.CHATS.create_chat("Revenue", 1)
    server.CHATS.add_message(chat_id, "user", "Show revenue")
    server.CHATS.add_message(chat_id, "assistant", "Revenue is 100", result={"rows": [{"revenue": 100}], "columns": ["revenue"]})
    msg_id = server.CHATS.get_messages(chat_id, 1)[-1]["id"]
    monkeypatch.setattr(server, "generate_draft", fail_draft)

    resp = client.get(f"/api/email/draft/{chat_id}/{msg_id}")
    assert resp.status_code == 502
    body = resp.json()
    assert body["detail"] == SAFE_MESSAGES["AI_PROVIDER_ERROR"]
    assert body["error"]["code"] == "AI_PROVIDER_ERROR"
    assert body["error"]["correlation_id"]
    assert "sk-live-secret9876543210" not in resp.text
    assert "invalid_api_key" not in resp.text
    assert "ModelGatewayError" not in resp.text

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "sk-live-secret9876543210" not in log_text
    assert "tok_abcdef123456" not in log_text
    assert body["error"]["correlation_id"] in log_text


def test_streaming_errors_sanitized_for_provider_sql_and_result_error(auth_client, monkeypatch, caplog):
    client, user = auth_client
    caplog.set_level(logging.ERROR, logger="atlas.errors")
    ws = server.workspace(user["id"])
    ws.sheets["sales"] = object()  # mark workspace as having a source

    class _FakeAgent:
        llm_provider = ws.sql_provider
        sql_model = ws.sql_model
        activity_callback = None
        _schema = None

        def __init__(self, mode: str):
            self.mode = mode

        def ask(self, *_args, **_kwargs):
            if self.mode == "provider_auth":
                raise ModelGatewayError(
                    "openai request failed: Incorrect API key sk-stream-secret1234567890",
                    provider="openai",
                    model="gpt-5",
                    category="authentication",
                    status_code=401,
                )
            if self.mode == "sql_db":
                raise sqlite3.OperationalError(
                    "no such column: secret_salary in SELECT secret_salary FROM employees"
                )
            if self.mode == "result_error":
                plan = SimpleNamespace(
                    answer='Traceback (most recent call last):\nFile "/app/agent/pipeline.py", line 42\nKeyError: sk-raw-key9999999999'
                )
                return plan, {
                    "error": {"code": "MODEL_GATEWAY_FAILURE", "category": "ai_provider", "message": "raw provider failure"},
                    "rows": [],
                    "columns": [],
                }, {}
            raise RuntimeError("Unexpected crash at C:\\Users\\Akash\\secret\\server.py")

    # 1. Provider auth failure during streaming
    monkeypatch.setattr(server, "agent_for", lambda _ws: _FakeAgent("provider_auth"))
    r1 = client.post("/api/chat/ask", json={"question": "Show sales"})
    assert r1.status_code == 200
    ev1 = _parse_sse(r1.text)
    assert any(kind == "error" for kind, _ in ev1)
    assert not any(kind == "answer" for kind, _ in ev1)
    err1 = next(data for kind, data in ev1 if kind == "error")
    assert err1["message"] == SAFE_MESSAGES["AI_PROVIDER_ERROR"]
    assert err1["code"] == "AI_PROVIDER_ERROR"
    assert err1["correlation_id"]
    assert "sk-stream-secret1234567890" not in r1.text

    # 2. SQL / DB failure during streaming
    monkeypatch.setattr(server, "agent_for", lambda _ws: _FakeAgent("sql_db"))
    r2 = client.post("/api/chat/ask", json={"question": "Show salaries"})
    ev2 = _parse_sse(r2.text)
    err2 = next(data for kind, data in ev2 if kind == "error")
    assert err2["message"] == SAFE_MESSAGES["DATABASE_ERROR"]
    assert err2["code"] == "DATABASE_ERROR"
    assert err2["correlation_id"]
    assert "SELECT" not in r2.text
    assert "secret_salary" not in r2.text

    # 3. Pipeline result["error"] containing traceback and key
    monkeypatch.setattr(server, "agent_for", lambda _ws: _FakeAgent("result_error"))
    r3 = client.post("/api/chat/ask", json={"question": "Run Qwen"})
    ev3 = _parse_sse(r3.text)
    err3 = next(data for kind, data in ev3 if kind == "error")
    assert err3["message"] == SAFE_MESSAGES["AI_PROVIDER_ERROR"]
    assert err3["correlation_id"]
    assert "Traceback" not in r3.text
    assert "sk-raw-key9999999999" not in r3.text
    assert "/app/agent/pipeline.py" not in r3.text

    # 4. Unexpected exception with filesystem path
    monkeypatch.setattr(server, "agent_for", lambda _ws: _FakeAgent("unexpected"))
    r4 = client.post("/api/chat/ask", json={"question": "Crash"})
    ev4 = _parse_sse(r4.text)
    err4 = next(data for kind, data in ev4 if kind == "error")
    assert err4["message"] == DEFAULT_USER_ERROR
    assert err4["correlation_id"]
    assert "C:\\Users\\Akash" not in r4.text
    assert "backend error log" not in r4.text.lower()


def test_validation_messages_preserved_for_input_files_size_and_auth(auth_client):
    client, _ = auth_client

    # Invalid login credentials (401 preserved)
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "tester@example.com", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401
    assert "invalid" in bad_login.json()["detail"].lower() or "password" in bad_login.json()["detail"].lower()
    assert "wrong-password" not in bad_login.text

    # Missing required field (422 clean message)
    missing = client.post("/api/chat/ask", json={})
    assert missing.status_code == 422
    assert "question" in missing.json()["detail"].lower()
    assert "pydantic" not in missing.text.lower()

    # Unsupported spreadsheet file format (400 preserved)
    bad_file = client.post("/api/files", files={"file": ("malware.exe", b"MZ\x90\x00", "application/octet-stream")})
    assert bad_file.status_code == 400
    assert ".xlsx" in bad_file.json()["detail"]

    # Knowledge upload exceeding 20 MB limit (413 preserved)
    oversized = b"x" * (20 * 1024 * 1024 + 300 * 1024)
    too_large = client.post(
        "/api/databases/nonexistent/knowledge/documents",
        files={"file": ("huge.pdf", oversized, "application/pdf")},
    )
    assert too_large.status_code == 413
    assert "20 MB" in too_large.json()["detail"]


def test_public_dashboard_and_result_sanitize_internal_errors():
    dash = public_dashboard({
        "dashboard_id": "dash_1",
        "title": "Sales",
        "widgets": [{
            "id": "w1",
            "title": "Revenue",
            "widget_type": "kpi",
            "status": "error",
            "error": "OperationalError: SELECT * FROM secret_table failed on postgresql://u:p@host:5432/db",
        }],
    })
    assert dash is not None
    assert dash["widgets"][0]["error"] == SAFE_MESSAGES["DATABASE_ERROR"]
    assert "SELECT" not in dash["widgets"][0]["error"]
    assert "postgresql://" not in dash["widgets"][0]["error"]

    res = public_result({
        "error": {"code": "QUERY_FAILED"},
        "answer": "Traceback (most recent call last):\nValueError: internal crash",
        "description": "Internal SQL details",
        "rows": [],
        "columns": [],
    })
    assert res is not None
    assert res["answer"] == DEFAULT_USER_ERROR
    assert res["description"] is None


def test_smtp_failure_sanitized_in_email_send(auth_client, monkeypatch):
    client, user = auth_client
    chat_id = server.CHATS.create_chat("Report", user["id"])
    server.CHATS.add_message(chat_id, "user", "Show data")
    server.CHATS.add_message(chat_id, "assistant", "Here is data", result={"rows": [{"a": 1}], "columns": ["a"]})
    msg_id = server.CHATS.get_messages(chat_id, user["id"])[-1]["id"]

    monkeypatch.setattr(
        server.EMAILS,
        "get_credentials",
        lambda _uid, _sid: {"email": "sender@example.com", "password": "smtp-secret-password", "smtp_host": "smtp.internal", "smtp_port": 587},
    )

    def fail_smtp(*_args, **_kwargs):
        raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted for smtp-secret-password")

    monkeypatch.setattr(server, "send_message", fail_smtp)

    resp = client.post(
        "/api/email/send",
        json={
            "chat_id": chat_id,
            "message_id": msg_id,
            "sender_id": 1,
            "recipients": "boss@example.com",
            "subject": "Report",
            "body": "Attached",
            "attach_excel": False,
        },
    )
    assert resp.status_code == 502
    assert resp.json()["detail"] == SAFE_MESSAGES["EMAIL_DELIVERY_ERROR"]
    assert "smtp-secret-password" not in resp.text
    assert "SMTPAuthenticationError" not in resp.text
