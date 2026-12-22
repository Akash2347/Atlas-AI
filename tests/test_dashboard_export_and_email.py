from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from email_service.dashboard_pdf import build_dashboard_pdf
from web_api import server


@pytest.fixture()
def dashboard_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "dash_export_email.db"
    monkeypatch.setattr(server, "USERS", server.UserStore(db_path))
    monkeypatch.setattr(server, "CHATS", server.ChatHistory(db_path))
    monkeypatch.setattr(server, "DBS", server.DatabaseStore(db_path))
    monkeypatch.setattr(server, "EMAILS", server.EmailAccountStore(db_path))
    monkeypatch.setattr(server, "DASHBOARDS", server.DashboardStore(db_path))
    monkeypatch.setattr(server, "KNOWLEDGE", server.KnowledgeStore(db_path))
    monkeypatch.setattr(server, "RESULTS", server.ResultStore(tmp_path / "results"))
    monkeypatch.setattr(server, "UPLOAD_ROOT", tmp_path / "uploads")
    server._workspaces.clear()

    user, _ = server.USERS.create_user("Dashboard Owner", "owner@example.com", "StrongPass!123")
    server.app.dependency_overrides[server._current_user] = lambda: user

    # Seed realistic filtered result snapshots (KPI, Bar Chart, Line Chart, Pie Chart, Table)
    kpi_snap = server.RESULTS.materialize(
        [{"columns": ["total_revenue"], "rows": [{"total_revenue": 125_000_000.0}]}],
        owner=str(user["id"]),
        scope="dash_test",
    )
    bar_snap = server.RESULTS.materialize(
        [
            {
                "columns": ["project_name", "sales_amount"],
                "rows": [
                    {"project_name": "Skyline Heights", "sales_amount": 75_000_000.0},
                    {"project_name": "Harbor View", "sales_amount": 50_000_000.0},
                ],
            }
        ],
        owner=str(user["id"]),
        scope="dash_test",
    )
    line_snap = server.RESULTS.materialize(
        [
            {
                "columns": ["month", "bookings_count"],
                "rows": [
                    {"month": "2026-01", "bookings_count": 42},
                    {"month": "2026-02", "bookings_count": 58},
                    {"month": "2026-03", "bookings_count": 64},
                ],
            }
        ],
        owner=str(user["id"]),
        scope="dash_test",
    )
    table_snap = server.RESULTS.materialize(
        [
            {
                "columns": ["city", "units_sold", "revenue"],
                "rows": [
                    {"city": "Mumbai", "units_sold": 85, "revenue": 75_000_000.0},
                    {"city": "Pune", "units_sold": 79, "revenue": 50_000_000.0},
                ],
            }
        ],
        owner=str(user["id"]),
        scope="dash_test",
    )

    dash = server.DASHBOARDS.create_dashboard(
        owner_user_id=user["id"],
        title="Executive Revenue Overview",
        description="Regional sales performance and booking momentum",
        source_ids=["sql_main"],
        definition={},
        filters=[
            {
                "id": "f_region",
                "label": "Region",
                "table": "projects",
                "column": "region",
                "filter_type": "category",
                "options": ["West", "South"],
                "value": "West",
            },
            {
                "id": "f_date",
                "label": "Booking Date",
                "table": "bookings",
                "column": "booking_date",
                "filter_type": "date_range",
                "value": {"from": "2026-01-01", "to": "2026-03-31"},
            },
        ],
        widgets=[
            {
                "id": "w_kpi",
                "widget_type": "kpi",
                "title": "Total Revenue",
                "question": "What is total revenue?",
                "source_id": "sql_main",
                "sql": "SELECT SUM(amount) AS total_revenue FROM bookings",
                "dialect": "mssql",
                "result_id": kpi_snap["result_id"],
                "columns": ["total_revenue"],
                "row_count": 1,
                "column_semantics": {"total_revenue": {"type": "currency", "currency": "INR"}},
                "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
                "status": "ready",
            },
            {
                "id": "w_bar",
                "widget_type": "chart",
                "title": "Revenue by Project",
                "question": "Revenue by project",
                "source_id": "sql_main",
                "sql": "SELECT project_name, SUM(amount) AS sales_amount FROM bookings GROUP BY project_name",
                "dialect": "mssql",
                "result_id": bar_snap["result_id"],
                "columns": ["project_name", "sales_amount"],
                "row_count": 2,
                "column_semantics": {"sales_amount": {"type": "currency", "currency": "INR"}},
                "visualization": {
                    "recommended": True,
                    "chart_type": "bar",
                    "x_axis": "project_name",
                    "y_axis": "sales_amount",
                },
                "layout": {"x": 0, "y": 2, "w": 6, "h": 4},
                "status": "ready",
            },
            {
                "id": "w_line",
                "widget_type": "chart",
                "title": "Monthly Bookings Trend",
                "question": "Monthly bookings trend",
                "source_id": "sql_main",
                "sql": "SELECT month, COUNT(*) AS bookings_count FROM bookings GROUP BY month",
                "dialect": "mssql",
                "result_id": line_snap["result_id"],
                "columns": ["month", "bookings_count"],
                "row_count": 3,
                "visualization": {
                    "recommended": True,
                    "chart_type": "line",
                    "x_axis": "month",
                    "y_axis": "bookings_count",
                },
                "layout": {"x": 6, "y": 2, "w": 6, "h": 4},
                "status": "ready",
            },
            {
                "id": "w_table",
                "widget_type": "table",
                "title": "City Breakdown",
                "question": "City breakdown",
                "source_id": "sql_main",
                "sql": "SELECT city, units_sold, revenue FROM city_summary",
                "dialect": "mssql",
                "result_id": table_snap["result_id"],
                "columns": ["city", "units_sold", "revenue"],
                "row_count": 2,
                "column_semantics": {"revenue": {"type": "currency", "currency": "INR"}},
                "layout": {"x": 0, "y": 6, "w": 12, "h": 5},
                "status": "ready",
            },
        ],
    )

    # Mock deterministic FX conversion (1 INR = 0.012 USD) so tests never call external network
    from decimal import Decimal
    from web_api import currency as currency_mod
    from web_api.currency import ExchangeRate

    def _fake_get_rate(source: str, target: str, *, rate_date=None):
        if source.upper() == target.upper():
            return ExchangeRate(source=source, target=target, value=Decimal("1"), timestamp="2026-12-22", provider="test-fx")
        return ExchangeRate(source=source, target=target, value=Decimal("0.012"), timestamp="2026-12-22", provider="test-fx")

    monkeypatch.setattr(currency_mod.RATES, "rate", _fake_get_rate)
    monkeypatch.setattr(currency_mod.ExchangeRateProvider, "rate", lambda self, s, t, *, rate_date=None: _fake_get_rate(s, t, rate_date=rate_date))

    client = TestClient(server.app)
    try:
        yield {"client": client, "user": user, "dashboard": dash}
    finally:
        server.app.dependency_overrides.clear()
        server._workspaces.clear()


def test_csv_export_respects_selected_currency_and_active_filters(dashboard_env):
    client = dashboard_env["client"]
    dash_id = dashboard_env["dashboard"]["dashboard_id"]

    # Export in USD with applied filters
    resp = client.get(f"/api/dashboards/{dash_id}/export?converted=true&currency=USD")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "atlas-Executive_Revenue_Overview-usd.csv" in resp.headers["content-disposition"]

    csv_text = resp.text
    assert "Executive Revenue Overview" in csv_text
    assert "Display Currency,USD" in csv_text
    assert "Active Filters" in csv_text
    assert "Region: West" in csv_text
    assert "Booking Date: 2026-01-01 to 2026-03-31" in csv_text
    # 125,000,000 INR * 0.012 = 1,500,000 USD
    assert "1500000" in csv_text
    assert "Skyline Heights" in csv_text
    assert "Mumbai" in csv_text


def test_pdf_generation_contains_title_kpis_charts_tables_filters_and_currency(dashboard_env):
    client = dashboard_env["client"]
    dash_id = dashboard_env["dashboard"]["dashboard_id"]

    resp = client.get(f"/api/dashboards/{dash_id}/export/pdf?currency=USD")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-1.4")

    reader = PdfReader(io.BytesIO(resp.content))
    assert len(reader.pages) >= 1
    full_text = "\n".join(page.extract_text() or "" for page in reader.pages)

    assert "Executive Revenue Overview" in full_text
    assert "Currency: USD" in full_text
    assert "Region: West" in full_text
    assert "KEY PERFORMANCE INDICATORS" in full_text
    assert "Total Revenue" in full_text
    assert "$1.50M" in full_text
    assert "VISUAL ANALYSIS & CHARTS" in full_text
    assert "Revenue by Project" in full_text
    assert "Skyline Heights" in full_text
    assert "Monthly Bookings Trend" in full_text
    assert "DETAILED DATA TABLES" in full_text
    assert "City Breakdown" in full_text
    assert "Mumbai" in full_text
    assert "Page 1 of" in full_text


def test_email_dashboard_sends_formatted_pdf_and_handles_missing_smtp(dashboard_env, monkeypatch):
    client = dashboard_env["client"]
    user = dashboard_env["user"]
    dash_id = dashboard_env["dashboard"]["dashboard_id"]

    # 1. Missing SMTP sender returns clean 400 (never crashes)
    missing_resp = client.post(
        f"/api/dashboards/{dash_id}/email",
        json={
            "sender_id": 9999,
            "recipients": "exec@example.com",
            "subject": "Weekly Revenue Dashboard",
            "body": "Please find attached.",
            "converted": True,
            "currency": "USD",
        },
    )
    assert missing_resp.status_code == 400

    # 2. Configure an SMTP account and capture outgoing message
    acct = server.EMAILS.add_account(
        user["id"], "reports@example.com", "app-secret-pass", "smtp.example.com", 587
    )
    sent_messages = []

    def _fake_send_message(message, credentials, timeout=30, *, request_id=None):
        sent_messages.append((message, credentials))

    monkeypatch.setattr(server, "send_message", _fake_send_message)

    # Invalid recipient rejected with 400
    bad_rcpt = client.post(
        f"/api/dashboards/{dash_id}/email",
        json={
            "sender_id": acct["id"],
            "recipients": "not-an-email",
            "subject": "Weekly Revenue Dashboard",
        },
    )
    assert bad_rcpt.status_code == 400
    assert len(sent_messages) == 0

    # 3. Valid multi-recipient send with optional empty body, active filters, and USD currency
    ok_resp = client.post(
        f"/api/dashboards/{dash_id}/email",
        json={
            "sender_id": acct["id"],
            "recipients": "alice@example.com, bob@example.com",
            "subject": "Q1 Revenue Overview (USD)",
            "body": "Sharing the filtered West region dashboard.",
            "converted": True,
            "currency": "USD",
            "filters": [
                {"id": "f_region", "label": "Region", "table": "projects", "column": "region", "filter_type": "category", "value": "West"}
            ],
        },
    )
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert body["ok"] is True
    assert body["recipients"] == ["alice@example.com", "bob@example.com"]
    assert body["filename"].endswith("-usd.pdf")
    assert len(sent_messages) == 1

    msg, creds = sent_messages[0]
    assert creds["smtp_host"] == "smtp.example.com"
    assert "alice@example.com" in msg["To"]
    assert "bob@example.com" in msg["To"]
    assert msg["Subject"] == "Q1 Revenue Overview (USD)"

    attachments = list(msg.iter_attachments())
    assert len(attachments) == 1
    att = attachments[0]
    assert att.get_content_type() == "application/pdf"
    pdf_bytes = att.get_payload(decode=True)
    assert pdf_bytes.startswith(b"%PDF-1.4")
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pdf_text = "\n".join(p.extract_text() or "" for p in reader.pages)
    assert "Executive Revenue Overview" in pdf_text
    assert "Currency: USD" in pdf_text
    assert "Region: West" in pdf_text
    assert "$1.50M" in pdf_text
