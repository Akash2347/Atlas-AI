"""Live PostgreSQL integration, Argon2id, Alembic migration, restart persistence, and security tests."""
from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

import config  # noqa: F401 - loads .env
from agent.query_history import record_query
from auth.user_store import UserStore, hash_password, verify_password
from connectors.database_store import DatabaseStore
from db.engine import check_database_connectivity, connect, dispose_all_engines, is_postgres
from memory.chat_history import ChatHistory


def test_argon2id_hashing_and_legacy_pbkdf2_auto_upgrade(tmp_path):
    # New passwords MUST use Argon2id
    h = hash_password("StrongPass123!")
    assert h.startswith("$argon2id$")
    assert verify_password("StrongPass123!", h) is True
    assert verify_password("WrongPass123!", h) is False

    # Legacy PBKDF2-SHA256 account verifies AND transparently upgrades to Argon2id on login
    db_file = tmp_path / "legacy_auth.db"
    users = UserStore(db_file)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", b"LegacyPass123!", salt, 600_000)
    legacy_hash = f"pbkdf2_sha256$600000${salt.hex()}${digest.hex()}"
    with users._connect() as conn:
        conn.execute(
            "INSERT INTO users (name, email, password_hash, role, created_at, sql_provider, sql_model) "
            "VALUES (?, ?, ?, 'analyst', '2026-01-01T00:00:00', 'nvidia', 'z-ai/glm-5.3')",
            ("Legacy User", "legacy@example.test", legacy_hash),
        )

    authed = users.authenticate("legacy@example.test", "LegacyPass123!")
    assert authed["email"] == "legacy@example.test"
    with users._connect() as conn:
        upgraded = conn.execute("SELECT password_hash FROM users WHERE email = ?", ("legacy@example.test",)).fetchone()["password_hash"]
    assert upgraded.startswith("$argon2id$")


def test_alembic_upgrade_and_downgrade_cycle(tmp_path):
    cfg = Config("alembic.ini")
    test_url = f"sqlite:///{(tmp_path / 'alembic_cycle.db').as_posix()}"
    cfg.set_main_option("sqlalchemy.url", test_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.mark.skipif(not is_postgres(), reason="DATABASE_URL is not configured for PostgreSQL")
def test_live_postgresql_crud_restart_persistence_and_health():
    info = check_database_connectivity()
    assert info["ok"] is True
    assert info["dialect"] == "postgresql"
    assert info["user"] == "atlas_app"
    assert info["database"] == "atlas_ai"
    assert info["encoding"] == "UTF8"

    # Unique isolated test entities cleaned up in finally
    tag = uuid4().hex[:10]
    test_email = f"pg_test_{tag}@example.test"
    test_label = f"PG_Test_Conn_{tag}"
    test_question = f"PG integration check {tag}"
    user_id = None
    chat_id = None
    conn_id = None

    try:
        # 1. User account persistence (Argon2id)
        users = UserStore()
        user, _ = users.create_user("PG Tester", test_email, "AtlasPgTest123!")
        user_id = user["id"]
        with users._connect() as c:
            phash = c.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()["password_hash"]
        assert phash.startswith("$argon2id$")

        # 2. Chat history persistence
        chats = ChatHistory()
        chat_id = chats.create_chat(f"PG Chat {tag}", user_id)
        chats.add_message(chat_id, "user", test_question)

        # 3. Query history persistence in PostgreSQL
        record_query(test_question, "SELECT 1", stage="executed", dialect="postgresql", conversation_id=str(chat_id))

        # 4. Datasource configuration persistence (encrypted credentials)
        dbs = DatabaseStore()
        added = dbs.add_connection(user_id, test_label, "127.0.0.1", 1433, "readonly_user", "TopSecretDbPass!", "TestDB", dialect="mssql")
        conn_id = added["id"]
        listed = [d for d in dbs.list_connections(user_id) if d["id"] == conn_id]
        assert len(listed) == 1
        assert "TopSecretDbPass!" not in str(listed)

        # 5. Simulate full process restart: dispose all SQLAlchemy pools & re-instantiate stores!
        dispose_all_engines()
        users2 = UserStore()
        assert users2.authenticate(test_email, "AtlasPgTest123!")["id"] == user_id
        chats2 = ChatHistory()
        msgs = chats2.get_messages(chat_id, user_id)
        assert len(msgs) == 1 and msgs[0]["content"] == test_question
        dbs2 = DatabaseStore()
        assert dbs2.get_credentials(user_id, conn_id)["password"] == "TopSecretDbPass!"
        with connect() as c:
            qh_row = c.execute("SELECT question, sql_text FROM query_history WHERE question = ?", (test_question,)).fetchone()
        assert qh_row is not None and qh_row["sql_text"] == "SELECT 1"

        # 6. Schema cache compatibility (local cache files preserved intact)
        assert Path("data/schema_understanding_cache.jsonl").is_file()
        assert Path("data/sql_generation_schema.json").is_file()

        # 7. FastAPI lifespan startup & /api/health
        import web_api.server as server
        with TestClient(server.app) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "ok"
            assert body["database"]["dialect"] == "postgresql"
            assert body["database"]["database"] == "atlas_ai"
            assert "TopSecretDbPass!" not in resp.text
    finally:
        # Clean up ONLY the temporary test rows; leave migrated production data untouched
        with connect() as c:
            if conn_id:
                c.execute("DELETE FROM database_connections WHERE id = ?", (conn_id,))
            if chat_id:
                c.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            c.execute("DELETE FROM query_history WHERE question = ?", (test_question,))
            if user_id:
                c.execute("DELETE FROM users WHERE id = ?", (user_id,))
