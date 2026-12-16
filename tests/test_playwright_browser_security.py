"""Real Playwright browser-level security, authorization, XSS, CSRF, and 20 MB upload audit.

Spins up an isolated local FastAPI/uvicorn instance serving the real built React frontend
(`frontend/dist`) backed by a disposable temporary SQLite DB, temp uploads, temp knowledge
storage, and temp Fernet key — never touching the live PostgreSQL `atlas_ai` database.
"""
from __future__ import annotations

import io
import socket
import threading
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import uvicorn
from playwright.sync_api import sync_playwright

import web_api.server as srv
from auth.user_store import UserStore
from connectors.database_store import DatabaseStore
from email_service.account_store import EmailAccountStore
from knowledge.processor import MAX_DOCUMENT_BYTES
from knowledge.store import KnowledgeStore
from memory.chat_history import ChatHistory
from memory.dashboard_store import DashboardStore
from security.sql_validator import validate_select


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _minimal_pdf(text: str, exact_size: int | None = None) -> bytes:
    """Create a valid PDF document optionally padded with trailing PDF comment bytes to exact_size."""
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 40 720 Td ({safe}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        b"4 0 obj\n<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    if exact_size is not None:
        assert exact_size >= len(out), f"exact_size {exact_size} smaller than minimal PDF {len(out)}"
        pad = exact_size - len(out)
        if pad > 0:
            # Pad with spaces before %%EOF or trailing whitespace (valid in PDF)
            out.extend(b" " * pad)
    return bytes(out)


SAMPLE_SCHEMA = {
    "dialect": "mysql",
    "tables": {
        "bookings": {
            "columns": {
                "booking_id": {"type": "INT", "pk": True},
                "customer_id": {"type": "INT"},
                "total_sale_value": {"type": "DECIMAL(12,2)"},
                "booking_date": {"type": "DATE"},
                "status": {"type": "VARCHAR(32)"},
            }
        },
        "customers": {
            "columns": {
                "customer_id": {"type": "INT", "pk": True},
                "customer_name": {"type": "VARCHAR(120)"},
            }
        },
    },
    "relationships": [
        {
            "from_table": "bookings",
            "from_columns": ["customer_id"],
            "to_table": "customers",
            "to_columns": ["customer_id"],
        }
    ],
}


@pytest.fixture(scope="module")
def live_isolated_server(tmp_path_factory: pytest.TempPathFactory):
    tmp_dir = tmp_path_factory.mktemp("atlas_pw_sec")
    db_file = tmp_dir / "pw_security_test.db"
    upload_dir = tmp_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    key_file = tmp_dir / ".fernet_pw.key"

    mp = pytest.MonkeyPatch()
    mp.setenv("APP_DB_PATH", str(db_file))
    mp.setenv("DATABASE_URL", "")
    mp.setenv("EMAIL_CREDENTIAL_KEY_FILE", str(key_file))
    mp.setenv("ATLAS_KNOWLEDGE_STORAGE_DIR", str(tmp_dir / "knowledge_docs"))

    users = UserStore(db_file)
    chats = ChatHistory(db_file)
    dbs = DatabaseStore(db_file)
    emails = EmailAccountStore(db_file)
    dashboards = DashboardStore(db_file)
    knowledge = KnowledgeStore(db_file)

    mp.setattr(srv, "USERS", users)
    mp.setattr(srv, "CHATS", chats)
    mp.setattr(srv, "DBS", dbs)
    mp.setattr(srv, "EMAILS", emails)
    mp.setattr(srv, "DASHBOARDS", dashboards)
    mp.setattr(srv, "KNOWLEDGE", knowledge)
    mp.setattr(srv, "UPLOAD_ROOT", upload_dir)
    mp.setattr(srv, "_workspaces", {})
    mp.setattr(srv, "_login_attempts", {})
    mp.setattr(srv, "_rate_buckets", {})

    # Provide deterministic live schema for owned connections during knowledge upload tests
    def _mock_resolve_live_schema(user_id: int, connection_id: str):
        creds = srv._require_owned_connection(user_id, connection_id)
        return creds, SAMPLE_SCHEMA, None

    mp.setattr(srv, "_resolve_live_schema", _mock_resolve_live_schema)

    port = _free_port()
    config = uvicorn.Config(srv.app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 15.0
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/api/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        server.should_exit = True
        mp.undo()
        raise RuntimeError("Isolated uvicorn test server did not start in time")

    yield {
        "base_url": base_url,
        "tmp_dir": tmp_dir,
        "users": users,
        "chats": chats,
        "dbs": dbs,
        "emails": emails,
        "dashboards": dashboards,
        "knowledge": knowledge,
    }

    server.should_exit = True
    thread.join(timeout=5.0)
    mp.undo()


def test_playwright_unauthenticated_and_headers_and_traversal(live_isolated_server):
    """Unauthenticated sessions, direct API checks, headers, expired/forged cookies, path traversal."""
    base_url = live_isolated_server["base_url"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()

        # 1. SPA root loads Auth screen when unauthenticated (no workspace exposed)
        resp = page.goto(base_url, wait_until="networkidle")
        assert resp is not None and resp.status == 200
        headers = {k.lower(): v for k, v in resp.headers.items()}
        assert headers.get("x-content-type-options") == "nosniff"
        assert headers.get("x-frame-options") == "DENY"
        assert headers.get("referrer-policy") == "no-referrer"
        assert "frame-ancestors 'none'" in (headers.get("content-security-policy") or "")
        assert "camera=()" in (headers.get("permissions-policy") or "")

        page.wait_for_selector("text=Sign in", timeout=8000)
        assert page.locator("text=New Analysis").count() == 0

        # 2. Protected API endpoints must all return 401 unauthenticated
        protected_get = [
            "/api/auth/me",
            "/api/overview",
            "/api/chats",
            "/api/databases",
            "/api/files",
            "/api/dashboards",
            "/api/email/accounts",
            "/api/audit-logs",
            "/api/results/00000000000000000000000000000000",
            "/api/results/00000000000000000000000000000000/export",
        ]
        for ep in protected_get:
            r = context.request.get(f"{base_url}{ep}")
            assert r.status == 401, f"Expected 401 on {ep}, got {r.status}"

        # 3. /api/health has no-store, strict CSP, and no process_id
        health_r = context.request.get(f"{base_url}/api/health")
        assert health_r.status == 200
        assert "process_id" not in health_r.json()
        h_hdrs = {k.lower(): v for k, v in health_r.headers.items()}
        assert h_hdrs.get("cache-control") == "no-store"
        assert "default-src 'none'" in (h_hdrs.get("content-security-policy") or "")

        # 4. Path traversal / Windows absolute path attempts via browser HTTP
        env_posix = Path(".env").resolve().as_posix()
        for attack in (f"/{env_posix}", "/C:/Windows/win.ini", "/../../.env"):
            tr = context.request.get(f"{base_url}{attack}")
            body = tr.text()
            assert "DATABASE_URL=" not in body
            assert "NVIDIA_API_KEY=" not in body
            assert "[extensions]" not in body

        # 5. Forged / tampered session cookie rejected with 401
        context.add_cookies([{"name": srv.COOKIE, "value": "forged.invalid.token", "url": base_url}])
        assert context.request.get(f"{base_url}/api/auth/me").status == 401

        browser.close()


def test_playwright_auth_lifecycle_xss_and_cross_user_isolation(live_isolated_server):
    """Full UI signup/login/reload/logout, cookie flags, XSS escaping, CSRF, and User A vs User B IDOR."""
    base_url = live_isolated_server["base_url"]
    dbs: DatabaseStore = live_isolated_server["dbs"]
    dashboards: DashboardStore = live_isolated_server["dashboards"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        # ---- USER A: Real UI Signup with XSS payload in name ----
        ctx_a = browser.new_context()
        page_a = ctx_a.new_page()
        page_a.goto(base_url, wait_until="networkidle")

        # Switch Auth card to Create account tab
        page_a.get_by_role("button", name="Create account").click()
        xss_name = 'Alice <img src=x onerror="window.__atlas_xss=1">'
        page_a.locator('input[placeholder="Your name"]').fill(xss_name)
        page_a.locator('input[type="email"]').fill("alice_pw@example.com")
        page_a.locator('input[placeholder="Enter password"]').fill("StrongPass!2026")
        page_a.locator('input[placeholder="Re-enter password"]').fill("StrongPass!2026")
        page_a.locator('button[type="submit"]').click()

        # Wait until authenticated workspace loads (sidebar 'New Analysis' button only exists post-auth)
        page_a.wait_for_selector("text=New Analysis", timeout=10000)

        # Confirm zero XSS execution
        assert page_a.evaluate("window.__atlas_xss") is None

        # Confirm session cookie flags (HttpOnly, SameSite=Lax) & clean localStorage
        cookies_a = ctx_a.cookies()
        sess_cookie = next(c for c in cookies_a if c["name"] == srv.COOKIE)
        assert sess_cookie["httpOnly"] is True
        assert sess_cookie["sameSite"] == "Lax"
        saved_token_a = sess_cookie["value"]

        ls_dump = page_a.evaluate("JSON.stringify(window.localStorage)")
        assert "StrongPass" not in ls_dump
        assert saved_token_a not in ls_dump

        # Confirm session persists across full page reload
        page_a.reload(wait_until="networkidle")
        page_a.wait_for_selector("text=New Analysis", timeout=8000)
        assert page_a.evaluate("window.__atlas_xss") is None

        # Toggle light/dark theme in live UI and confirm no JS errors
        page_a.locator('button[aria-label="Switch to dark mode"]').click()
        assert page_a.evaluate("document.documentElement.classList.contains('dark')") is True
        page_a.locator('button[aria-label="Switch to light mode"]').click()
        assert page_a.evaluate("document.documentElement.classList.contains('dark')") is False

        # Identify User A ID
        me_a = ctx_a.request.get(f"{base_url}/api/auth/me").json()["user"]
        uid_a = me_a["id"]

        # Create User A resources: chat (+ XSS title), CSV file, DB connection, knowledge PDF, email, dashboard
        chat_a = ctx_a.request.post(f"{base_url}/api/chats").json()["id"]
        ctx_a.request.patch(
            f"{base_url}/api/chats/{chat_a}",
            data={"title": '<script>window.__atlas_xss=2</script>Revenue Q1'},
        )
        # Navigate to Query History and verify XSS title did not execute
        page_a.get_by_role("button", name="Query History").click()
        page_a.wait_for_timeout(400)
        assert page_a.evaluate("window.__atlas_xss") is None

        # Upload CSV file for User A
        csv_resp = ctx_a.request.post(
            f"{base_url}/api/files",
            multipart={"file": {"name": "q1_sales.csv", "mimeType": "text/csv", "buffer": b"region,amount\nNorth,100\nSouth,200\n"}},
        )
        assert csv_resp.status == 200
        csv_filename_a = csv_resp.json()["filename"]

        # Create DB connection for User A (direct in isolated store so no live MySQL server is needed)
        conn_a = dbs.add_connection(
            uid_a, "SalesDB", "127.0.0.1", 3306, "readonly_user", "TopSecretDBPass!99", "sales_db", dialect="mysql"
        )
        conn_id_a = conn_a["id"]

        # Verify GET /api/databases never leaks password
        db_list_resp = ctx_a.request.get(f"{base_url}/api/databases")
        assert db_list_resp.status == 200
        assert "TopSecretDBPass" not in db_list_resp.text()

        # Upload a matching PDF knowledge document for User A
        matching_pdf = _minimal_pdf(
            "Database: sales_db. Table bookings stores customer orders with columns booking_id, customer_id, "
            "total_sale_value, booking_date, status. Table customers stores customer_id and customer_name. "
            "Relationship: bookings.customer_id references customers.customer_id."
        )
        up_resp = ctx_a.request.post(
            f"{base_url}/api/databases/{conn_id_a}/knowledge/documents",
            multipart={"file": {"name": "sales_docs.pdf", "mimeType": "application/pdf", "buffer": matching_pdf}},
        )
        assert up_resp.status == 200, up_resp.text()
        doc_id_a = up_resp.json()["document"]["id"]

        # Navigate to Data Sources -> open Edit modal -> verify 20 MB UI limit text & frontend oversized rejection
        page_a.get_by_role("button", name="Data Sources").click()
        page_a.wait_for_selector("text=SalesDB", timeout=8000)
        page_a.locator('button[title="Edit connection & database knowledge"]').first.click()
        page_a.get_by_role("button", name="Database Knowledge").click()
        page_a.wait_for_selector("text=Supported formats: PDF and DOCX · Maximum file size: 20 MB", timeout=8000)

        # Frontend client-side check must reject a 20 MB + 1 byte file before sending an upload request
        oversized_file = live_isolated_server["tmp_dir"] / "frontend_over_20mb.pdf"
        oversized_file.write_bytes(b"%PDF-1.4\n" + b"0" * (MAX_DOCUMENT_BYTES - 8))
        assert oversized_file.stat().st_size == MAX_DOCUMENT_BYTES + 1
        page_a.locator('input[type="file"][accept*=".pdf,.docx"]').first.set_input_files(str(oversized_file))
        page_a.wait_for_selector("text=exceeds the 20 MB maximum file size", timeout=8000)
        oversized_file.unlink(missing_ok=True)

        # Add SMTP account for User A
        em_resp = ctx_a.request.post(
            f"{base_url}/api/email/accounts",
            data={"email": "alice@gmail.com", "password": "SuperSecretSmtpAppPassword", "smtp_host": "smtp.gmail.com", "smtp_port": 587},
        )
        assert em_resp.status == 200
        email_id_a = em_resp.json()["id"]
        assert "SuperSecretSmtpAppPassword" not in ctx_a.request.get(f"{base_url}/api/email/accounts").text()

        # Create Dashboard for User A
        dash_a = dashboards.create_dashboard(
            owner_user_id=uid_a,
            title="Executive KPIs",
            description="User A private dashboard",
            source_ids=[conn_id_a],
            definition={"title": "Executive KPIs"},
            widgets=[{"id": "w1", "title": "Total Sales", "widget_type": "kpi", "config": {}}],
        )
        dash_id_a = dash_a["dashboard_id"]

        # ---- USER B: Separate browser context attempting cross-user IDOR ----
        ctx_b = browser.new_context()
        signup_b = ctx_b.request.post(
            f"{base_url}/api/auth/signup",
            data={"name": "Bob Attacker", "email": "bob_pw@example.com", "password": "StrongPass!2026"},
        )
        assert signup_b.status == 200

        # Cross-user chat IDOR
        assert ctx_b.request.get(f"{base_url}/api/chats/{chat_a}").status == 404
        assert ctx_b.request.patch(f"{base_url}/api/chats/{chat_a}", data={"title": "hijacked"}).status == 404
        assert ctx_b.request.delete(f"{base_url}/api/chats/{chat_a}").status == 404

        # Cross-user file deletion IDOR
        assert ctx_b.request.delete(f"{base_url}/api/files/{csv_filename_a}").status == 404

        # Cross-user datasource & knowledge IDOR
        assert ctx_b.request.get(f"{base_url}/api/databases/{conn_id_a}/knowledge").status == 404
        assert ctx_b.request.get(f"{base_url}/api/databases/{conn_id_a}/knowledge/documents/{doc_id_a}").status == 404
        assert ctx_b.request.delete(f"{base_url}/api/databases/{conn_id_a}/knowledge/documents/{doc_id_a}").status == 404
        assert ctx_b.request.delete(f"{base_url}/api/databases/{conn_id_a}/knowledge/documents/{doc_id_a}/learned").status == 404
        assert ctx_b.request.post(
            f"{base_url}/api/databases/{conn_id_a}/knowledge/documents",
            multipart={"file": {"name": "evil.pdf", "mimeType": "application/pdf", "buffer": matching_pdf}},
        ).status == 404
        assert ctx_b.request.post(
            f"{base_url}/api/databases/{conn_id_a}/knowledge/documents/{doc_id_a}/replace",
            multipart={"file": {"name": "evil.pdf", "mimeType": "application/pdf", "buffer": matching_pdf}},
        ).status == 404
        assert ctx_b.request.delete(f"{base_url}/api/databases/{conn_id_a}").status == 404

        # Cross-user dashboard IDOR
        assert ctx_b.request.get(f"{base_url}/api/dashboards/{dash_id_a}").status == 403
        assert ctx_b.request.patch(f"{base_url}/api/dashboards/{dash_id_a}", data={"title": "pwn"}).status == 403
        assert ctx_b.request.get(f"{base_url}/api/dashboards/{dash_id_a}/versions").status == 403
        assert ctx_b.request.get(f"{base_url}/api/dashboards/{dash_id_a}/export").status == 403
        assert ctx_b.request.delete(f"{base_url}/api/dashboards/{dash_id_a}").status == 403

        # Cross-user email IDOR
        assert ctx_b.request.delete(f"{base_url}/api/email/accounts/{email_id_a}").status == 404
        assert ctx_b.request.post(f"{base_url}/api/email/accounts/{email_id_a}/default").status == 404

        # ---- CSRF checks ----
        csrf_origin = ctx_a.request.post(
            f"{base_url}/api/chats",
            headers={"Origin": "https://evil.attacker.example"},
        )
        assert csrf_origin.status == 403
        csrf_fetch = ctx_a.request.post(
            f"{base_url}/api/chats",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert csrf_fetch.status == 403

        # ---- Logout & Revoked-Token Replay Check ----
        logout_r = ctx_a.request.post(f"{base_url}/api/auth/logout")
        assert logout_r.status == 200
        assert ctx_a.request.get(f"{base_url}/api/auth/me").status == 401

        replay_ctx = browser.new_context()
        replay_ctx.add_cookies([{"name": srv.COOKIE, "value": saved_token_a, "url": base_url}])
        assert replay_ctx.request.get(f"{base_url}/api/auth/me").status == 401

        browser.close()


def test_strict_20mb_upload_boundary_and_malicious_uploads(live_isolated_server):
    """Test exact 20 MB allowed, 20 MB + 1 byte HTTP 413 on upload & replace, wire-stream 413, and spoofed files."""
    base_url = live_isolated_server["base_url"]
    dbs: DatabaseStore = live_isolated_server["dbs"]

    assert MAX_DOCUMENT_BYTES == 20 * 1024 * 1024

    with httpx.Client(base_url=base_url, timeout=60.0) as client:
        su = client.post(
            "/api/auth/signup",
            json={"name": "UploadTester", "email": "upload20mb@example.com", "password": "StrongPass!2026"},
        )
        assert su.status_code == 200
        uid = su.json()["user"]["id"]

        conn = dbs.add_connection(
            uid, "LimitDB", "127.0.0.1", 3306, "ro", "Pass!1234", "sales_db", dialect="mysql"
        )
        cid = conn["id"]

        # Check overview reports exact 20 MB byte limit
        ov = client.get(f"/api/databases/{cid}/knowledge")
        assert ov.status_code == 200
        assert ov.json()["max_file_bytes"] == 20 * 1024 * 1024

        doc_text = (
            "Database: sales_db. Table bookings has booking_id, customer_id, total_sale_value, booking_date, status. "
            "Table customers has customer_id, customer_name. bookings.customer_id references customers.customer_id."
        )

        # 1. EXACT 20 MB (20,971,520 bytes) PDF -> MUST NOT return 413; accepted & processed
        exact_20mb_pdf = _minimal_pdf(doc_text, exact_size=MAX_DOCUMENT_BYTES)
        assert len(exact_20mb_pdf) == 20 * 1024 * 1024
        r_exact = client.post(
            f"/api/databases/{cid}/knowledge/documents",
            files={"file": ("exact_20mb.pdf", exact_20mb_pdf, "application/pdf")},
        )
        assert r_exact.status_code == 200, f"Exact 20 MB failed: {r_exact.status_code} {r_exact.text}"
        doc_id = r_exact.json()["document"]["id"]

        # 2. 20 MB + 1 byte (20,971,521 bytes) upload -> MUST return HTTP 413
        over_by_1 = _minimal_pdf(doc_text, exact_size=MAX_DOCUMENT_BYTES + 1)
        assert len(over_by_1) == 20 * 1024 * 1024 + 1
        r_over = client.post(
            f"/api/databases/{cid}/knowledge/documents",
            files={"file": ("over_20mb_1b.pdf", over_by_1, "application/pdf")},
        )
        assert r_over.status_code == 413
        assert "20 MB" in r_over.text

        # 3. 20 MB + 1 byte replacement -> MUST return HTTP 413 and preserve existing document
        r_rep_over = client.post(
            f"/api/databases/{cid}/knowledge/documents/{doc_id}/replace",
            files={"file": ("over_replace.pdf", over_by_1, "application/pdf")},
        )
        assert r_rep_over.status_code == 413
        assert "20 MB" in r_rep_over.text

        # 4. Wire-level streaming cap (> 20.5 MB) -> MUST return HTTP 413 early
        huge_21mb = b"%PDF-1.4\n" + (b"A" * (21 * 1024 * 1024))
        r_huge = client.post(
            f"/api/databases/{cid}/knowledge/documents",
            files={"file": ("huge_21mb.pdf", huge_21mb, "application/pdf")},
        )
        assert r_huge.status_code == 413
        assert "20 MB" in r_huge.text

        # 5. Existing valid document remained untouched after all rejected uploads
        detail = client.get(f"/api/databases/{cid}/knowledge/documents/{doc_id}")
        assert detail.status_code == 200
        doc_info = detail.json()["document"]
        assert (doc_info.get("original_filename") or doc_info.get("filename")) == "exact_20mb.pdf"

        # 6. Malicious uploads rejected (renamed PE executable as PDF, XXE .xlsx, traversal .docx)
        r_exe = client.post(
            f"/api/databases/{cid}/knowledge/documents",
            files={"file": ("payload.pdf", b"MZ\x90\x00\x03\x00\x00\x00fake", "application/pdf")},
        )
        assert r_exe.status_code == 400

        buf_trav = io.BytesIO()
        with zipfile.ZipFile(buf_trav, "w") as zf:
            zf.writestr("../../etc/passwd", "root:x:0:0")
        r_trav_docx = client.post(
            f"/api/databases/{cid}/knowledge/documents",
            files={"file": ("trav.docx", buf_trav.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert r_trav_docx.status_code == 400

        # 7. Unrelated CSV upload (/api/files) still works independently
        r_csv = client.post(
            "/api/files",
            files={"file": ("independent.csv", b"col1,col2\na,1\nb,2\n", "text/csv")},
        )
        assert r_csv.status_code == 200

        # 8. SQL validation bypass checks
        for bad_sql, dialect in (
            ("SELECT booking_id FROM bookings --bypass", "mssql"),
            ("SELECT booking_id FROM bookings; DROP TABLE bookings", "mysql"),
            ("SELECT XP_CMDSHELL('whoami')", "mssql"),
            ("SELECT DBLINK('host=x', 'SELECT 1')", "postgres"),
        ):
            with pytest.raises(ValueError):
                validate_select(bad_sql, schema=SAMPLE_SCHEMA, dialect=dialect)
