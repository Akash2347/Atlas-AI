"""End-to-end functional audit of Atlas AI on live PostgreSQL (Sections 1-8).

Non-destructive: creates uniquely tagged test entities and removes ONLY those entities in finally.
"""
from __future__ import annotations

import concurrent.futures
import json
import subprocess
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

import config  # noqa: F401 - loads .env
import web_api.server as server
from agent.gemini_qwen_pipeline import _active_analysis_context
from agent.query_history import record_query
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from db.engine import check_database_connectivity, connect, dispose_all_engines, is_postgres
from knowledge.retrieval import retrieve_for_connected_datasources
from tests.test_datasource_knowledge import (
    DOC_A_LINES,
    DOC_B_LINES,
    DOC_UNRELATED_LINES,
    _make_docx_bytes,
    _make_pdf_bytes,
    _schema_a,
    _schema_b,
)


pytestmark = pytest.mark.skipif(not is_postgres(), reason="Live PostgreSQL DATABASE_URL not configured")


def test_audit_sections_1_2_3_5_auth_chat_datasources_and_knowledge(monkeypatch):
    tag = uuid4().hex[:8]
    u1_email, u2_email = f"audit1_{tag}@example.test", f"audit2_{tag}@example.test"
    u1_id = u2_id = chat_id = None
    conn_ids: list[str] = []
    q_text = f"Audit freight total {tag}"

    monkeypatch.setattr(SQLAlchemyConnector, "test_connection", lambda self: True)
    schema_map: dict[str, dict] = {}
    orig_resolve = server._resolve_live_schema

    def _mock_resolve(uid, cid):
        if cid in schema_map:
            return server._require_owned_connection(uid, cid), schema_map[cid], None
        return orig_resolve(uid, cid)

    monkeypatch.setattr(server, "_resolve_live_schema", _mock_resolve)

    try:
        with TestClient(server.app) as c1, TestClient(server.app) as c2:
            # --- 1. Authentication, Role, Session Persistence & Revocation ---
            s1 = c1.post("/api/auth/signup", json={"name": "Audit One", "email": u1_email, "password": "AuditPass123!"})
            assert s1.status_code == 200
            u1_id = s1.json()["user"]["id"]
            cookie1 = s1.cookies.get("analyst_session")
            assert cookie1

            s2 = c2.post("/api/auth/signup", json={"name": "Audit Two", "email": u2_email, "password": "AuditPass123!"})
            assert s2.status_code == 200
            u2_id = s2.json()["user"]["id"]

            # Session persists across simulated restart (pool disposal)
            dispose_all_engines()
            me1 = c1.get("/api/auth/me")
            assert me1.status_code == 200
            assert me1.json()["user"]["role"] in {"admin", "analyst"}

            # Logout revokes session -> replaying stolen cookie MUST return 401!
            assert c1.post("/api/auth/logout").status_code == 200
            replay = TestClient(server.app)
            replay.cookies.set("analyst_session", cookie1)
            assert replay.get("/api/auth/me").status_code == 401

            # Fresh login works
            l1 = c1.post("/api/auth/login", json={"email": u1_email, "password": "AuditPass123!"})
            assert l1.status_code == 200

            # --- 2. Chat & Query History + Restart + Follow-up Context ---
            ch = c1.post("/api/chats")
            assert ch.status_code == 200
            chat_id = ch.json()["id"]
            server.CHATS.add_message(chat_id, "user", q_text)
            server.CHATS.add_message(
                chat_id, "assistant", "Total freight is 1200.",
                result={"sql": "SELECT SUM(freight_cost) FROM shipments", "analysis_context": {"question": q_text, "source_id": "ds-a", "sql": "SELECT SUM(freight_cost) FROM shipments", "execution_status": "success"}},
            )
            record_query(q_text, "SELECT SUM(freight_cost) FROM shipments", stage="executed", dialect="mssql", conversation_id=str(chat_id))

            # Cross-user chat access denied
            assert c2.get(f"/api/chats/{chat_id}").status_code == 404

            # Reload & restart check
            dispose_all_engines()
            reloaded = c1.get(f"/api/chats/{chat_id}")
            assert reloaded.status_code == 200 and len(reloaded.json()["messages"]) == 2
            msgs = server.CHATS.get_messages(chat_id, u1_id)
            assert msgs[-1]["result"]["analysis_context"]["question"] == q_text
            followup_ctx = _active_analysis_context("What about its cost?", msgs)
            assert followup_ctx and q_text in json.dumps(followup_ctx)

            # --- 3 & 5. MySQL + MSSQL Datasources, Edit, Secrets Isolation & Knowledge Lifecycle ---
            r_mssql = c1.post("/api/databases", json={
                "label": f"AuditMSSQL_{tag}", "host": "127.0.0.1", "port": 1433,
                "username": "ro_user", "password": "MssqlSecret99!", "database": "InventoryCoreDB", "dialect": "mssql",
            })
            assert r_mssql.status_code == 200
            cid_mssql = r_mssql.json()["id"]
            conn_ids.append(cid_mssql)

            r_mysql = c1.post("/api/databases", json={
                "label": f"AuditMySQL_{tag}", "host": "127.0.0.1", "port": 3306,
                "username": "ro_mysql", "password": "MysqlSecret99!", "database": "ClinicOpsDB", "dialect": "mysql",
            })
            assert r_mysql.status_code == 200
            cid_mysql = r_mysql.json()["id"]
            conn_ids.append(cid_mysql)

            # Credentials decrypted by backend, NEVER returned to frontend
            assert server.DBS.get_credentials(u1_id, cid_mssql)["password"] == "MssqlSecret99!"
            assert server.DBS.get_credentials(u1_id, cid_mysql)["password"] == "MysqlSecret99!"
            list_resp = c1.get("/api/databases")
            assert "MssqlSecret99!" not in list_resp.text and "MysqlSecret99!" not in list_resp.text

            # Edit display name preserves password & knowledge
            edit_r = c1.put(f"/api/databases/{cid_mssql}", json={
                "label": f"AuditMSSQL_Renamed_{tag}", "host": "127.0.0.1", "port": 1433,
                "username": "ro_user", "database": "InventoryCoreDB", "dialect": "mssql", "auth_mode": "sql",
            })
            assert edit_r.status_code == 200 and edit_r.json()["target_changed"] is False
            assert server.DBS.get_credentials(u1_id, cid_mssql)["password"] == "MssqlSecret99!"

            schema_map[cid_mssql] = _schema_a()
            schema_map[cid_mysql] = _schema_b()

            # Upload matching docs on both datasources
            up_a = c1.post(f"/api/databases/{cid_mssql}/knowledge/documents", files={"file": ("inv.pdf", _make_pdf_bytes(DOC_A_LINES), "application/pdf")})
            assert up_a.status_code == 200 and up_a.json()["rejected"] is False
            doc_a_id = up_a.json()["document"]["id"]

            up_b = c1.post(f"/api/databases/{cid_mysql}/knowledge/documents", files={"file": ("clinic.docx", _make_docx_bytes(DOC_B_LINES), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
            assert up_b.status_code == 200 and up_b.json()["rejected"] is False

            # Inspect works & cross-user inspect denied
            assert c1.get(f"/api/databases/{cid_mssql}/knowledge/documents/{doc_a_id}").status_code == 200
            assert c2.get(f"/api/databases/{cid_mssql}/knowledge/documents/{doc_a_id}").status_code == 404

            # Failed replacement preserves existing valid knowledge
            bad_rep = c1.post(
                f"/api/databases/{cid_mssql}/knowledge/documents/{doc_a_id}/replace",
                files={"file": ("wrong.pdf", _make_pdf_bytes(DOC_UNRELATED_LINES), "application/pdf")},
            )
            assert bad_rep.status_code == 200 and bad_rep.json()["rejected"] is True
            assert bad_rep.json()["previous_version_preserved"] is True

            # Source removal deletes file while preserving learned knowledge
            rem = c1.delete(f"/api/databases/{cid_mssql}/knowledge/documents/{doc_a_id}")
            assert rem.status_code == 200 and rem.json()["learned_knowledge_preserved"] is True

            # Strict isolation between MSSQL (A) and MySQL (B)
            ka, _ = retrieve_for_connected_datasources(server.KNOWLEDGE, user_id=u1_id, sql_databases={cid_mssql: _schema_a()}, question="freight revenue")
            kb, _ = retrieve_for_connected_datasources(server.KNOWLEDGE, user_id=u1_id, sql_databases={cid_mysql: _schema_b()}, question="freight revenue")
            assert ka and "Net Freight" in json.dumps(ka) and "Clinic Revenue" not in json.dumps(ka)
            assert kb and "Clinic Revenue" in json.dumps(kb) and "Net Freight" not in json.dumps(kb)

            # Public exposure check: SPA catch-all may serve index.html, NEVER real private files!
            for priv_path, forbidden in [
                ("/.env", "DATABASE_URL"),
                ("/data/.secret_key", "gAAAAA"),
                ("/data/chat_history.db", "SQLite format 3"),
            ]:
                r_priv = c1.get(priv_path)
                if r_priv.status_code == 200:
                    assert "<!doctype html>" in r_priv.text.lower()
                    assert forbidden not in r_priv.text
                else:
                    assert r_priv.status_code in {403, 404}
    finally:
        for cid in conn_ids:
            if u1_id:
                server.KNOWLEDGE.delete_all_for_datasource(u1_id, cid)
                server.DBS.delete_connection(u1_id, cid)
        with connect() as c:
            if chat_id:
                c.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            c.execute("DELETE FROM query_history WHERE question = ?", (q_text,))
            for uid in (u1_id, u2_id):
                if uid:
                    c.execute("DELETE FROM security_audit_log WHERE user_id = ?", (uid,))
                    c.execute("DELETE FROM user_sessions WHERE user_id = ?", (uid,))
                    c.execute("DELETE FROM users WHERE id = ?", (uid,))


def test_audit_section_4_existing_dashboards_and_section_6_reliability(monkeypatch):
    # --- 4. Existing migrated dashboards, widgets, versions, permissions, refresh history load cleanly ---
    dash_list = server.DASHBOARDS.list_dashboards(1)
    assert len(dash_list) >= 5
    first_id = dash_list[0]["dashboard_id"]
    loaded = server.DASHBOARDS.get_dashboard(first_id, 1)
    assert loaded["dashboard_id"] == first_id
    assert len(loaded["widgets"]) >= 1
    versions = server.DASHBOARDS.list_versions(first_id, 1)
    assert len(versions) >= 1

    # Existing migrated knowledge doc accessible & inspectable
    docs = server.KNOWLEDGE.list_documents(1, "a0bf9d36-4cf2-41d7-a9d8-ef05582f2f65")
    assert len(docs) >= 1
    detail = server.KNOWLEDGE.get_document_knowledge_detail(1, "a0bf9d36-4cf2-41d7-a9d8-ef05582f2f65", docs[0]["id"])
    assert detail["document"]["original_filename"] == "RealEstate_Database_Documentation.docx"

    # --- 6. Concurrency & Reconnection after pool disposal ---
    def _concurrent_read(idx: int):
        with connect() as c:
            return c.execute("SELECT COUNT(*) FROM dashboards").fetchone()[0]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_concurrent_read, range(16)))
    assert all(r >= 5 for r in results)

    dispose_all_engines()
    assert check_database_connectivity()["ok"] is True

    # --- 6b. Startup fail-closed when PostgreSQL is unavailable ---
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://atlas_app:bad@127.0.0.1:59999/atlas_ai?connect_timeout=2")
    dispose_all_engines()
    with pytest.raises(RuntimeError, match="connectivity check failed"):
        with TestClient(server.app):
            pass
    dispose_all_engines()

    # --- 8. Least-privilege PG role & Git .env exclusion ---
    monkeypatch.undo()
    with connect() as c:
        row = c.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    assert row["rolsuper"] is False and row["rolcreatedb"] is False and row["rolcreaterole"] is False
    assert subprocess.run(["git", "check-ignore", ".env"], capture_output=True).returncode == 0
    assert subprocess.run(["git", "ls-files", ".env"], capture_output=True, text=True).stdout.strip() == ""
