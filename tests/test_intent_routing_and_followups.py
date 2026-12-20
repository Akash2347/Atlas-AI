"""End-to-end regression tests for intent routing, dashboard analytical queries, and resilient follow-up generation."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from agent.dashboard.intent import classify_dashboard_intent
from agent.gemini_qwen_pipeline import ModelGatewayError
from agent.schemas import ChatResponse
from web_api import server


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


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    db_path = tmp_path / "intent_test.db"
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
        json={"name": "Analyst", "email": "analyst@example.com", "password": "Password123!"},
    )
    assert resp.status_code == 200, resp.text
    user = resp.json()["user"]
    return client, user


def test_analytical_dashboard_question_never_routes_to_generic_discussion():
    stored = [
        {
            "dashboard_id": "dash_re_1",
            "title": "Real Estate Sales & Cancellations Dashboard",
            "source_ids": ["real_estate_sales"],
        }
    ]
    q = "What are the top contributors in Real Estate Sales & Cancellations Dashboard (USD)?"
    res = classify_dashboard_intent(q, available_dashboards=stored)
    assert res.intent == "dashboard_analysis"
    assert res.intent != "dashboard_discussion"
    assert res.target_dashboard_id == "dash_re_1"
    assert res.requested_currency == "USD"
    assert res.requires_dashboard_pipeline is False

    # General conceptual questions still route to dashboard_discussion
    for conv in ("What is a dashboard?", "Explain how dashboards work.", "Compare a dashboard vs report."):
        c_res = classify_dashboard_intent(conv, available_dashboards=stored)
        assert c_res.intent == "dashboard_discussion"


def test_existing_dashboard_analytical_question_reaches_sql_execution_and_logs_stages(isolated_env, monkeypatch, caplog):
    client, user = isolated_env
    caplog.set_level(logging.INFO)

    # Seed a real spreadsheet datasource and a persisted dashboard referencing it
    df = pd.DataFrame([
        {"project_name": "Aurelia Heights", "status": "Sold", "sales_amount": 1200000.0},
        {"project_name": "Crestview Park", "status": "Sold", "sales_amount": 850000.0},
        {"project_name": "Solstice Bay", "status": "Cancelled", "sales_amount": 300000.0},
    ])
    ws = server.workspace(user["id"])
    ws.sheets["real_estate_sales"] = df

    dash = server.DASHBOARDS.create_dashboard(
        owner_user_id=user["id"],
        title="Real Estate Sales & Cancellations Dashboard",
        description="Real estate sales and cancellation tracking",
        source_ids=["real_estate_sales"],
        definition={"source_id": "real_estate_sales"},
        widgets=[
            {
                "id": "w_sales",
                "widget_type": "table",
                "title": "Project Sales Summary",
                "columns": ["project_name", "sales_amount"],
                "question": "Total sales by project",
            }
        ],
        filters=[
            {"id": "f_status", "label": "Status", "table": "real_estate_sales", "column": "status", "filter_type": "category", "value": "Sold"}
        ],
        layout=[],
    )
    server.DASHBOARDS.set_user_currency_preference(dash["dashboard_id"], user["id"], "USD")

    # Mock SQL provider & Qwen interpreter while keeping real SQL verification + SQLite execution!
    captured_sql_prompts: list[dict] = []

    class _MockSQLProvider:
        model = "DeepSeek-V4.1-Flash"

        def generate_json(self, system: str, user_prompt: str) -> dict:
            captured_sql_prompts.append(json.loads(user_prompt))
            return {
                "source_id": "real_estate_sales",
                "sql": 'SELECT "project_name", SUM("sales_amount") AS "total_sales" FROM "real_estate_sales" WHERE "status" = :p0 GROUP BY "project_name" ORDER BY "total_sales" DESC',
                "parameters": ["Sold"],
            }

    class _MockQwen:
        model = "qwen-test"

        def generate_json(self, system: str, user_prompt: str) -> dict:
            return {
                "answer": "Aurelia Heights is the top contributor with 1,200,000 followed by Crestview Park with 850,000.",
                "description": "Ranked by total sales among active sold projects.",
                "visualization": {"recommended": True, "chart_type": "bar", "category_field": "project_name", "series": ["total_sales"]},
                "follow_up_suggestions": [
                    "Break down cancellations by project_name",
                    "Compare sold vs cancelled sales_amount",
                ],
            }

    agent = server.agent_for(ws)
    agent.pipeline.sql_provider = _MockSQLProvider()
    agent.pipeline.generator.provider = agent.pipeline.sql_provider
    agent.pipeline.qwen = _MockQwen()
    agent.pipeline.interpreter.qwen = agent.pipeline.qwen
    agent.pipeline.schema_builder.qwen = agent.pipeline.qwen

    resp = client.post(
        "/api/chat/ask",
        json={"question": "What are the top contributors in Real Estate Sales & Cancellations Dashboard (USD)?"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    answer_ev = next((data for kind, data in events if kind == "answer"), None)
    assert answer_ev is not None, f"Expected answer event, got {events}"
    assert "interactive visual workspace" not in answer_ev["answer"].lower()
    assert "Aurelia Heights" in answer_ev["answer"]
    assert len(captured_sql_prompts) == 1

    # Verify dashboard context (source_ids, active_filters, display_currency) was passed to SQL generation!
    extra = captured_sql_prompts[0].get("analytical_context") or {}
    dctx = extra.get("dashboard_context") or {}
    assert dctx["dashboard_id"] == dash["dashboard_id"]
    assert dctx["source_ids"] == ["real_estate_sales"]
    assert dctx["display_currency"] == "USD"
    assert dctx["active_filters"][0]["value"] == "Sold"

    # Verify follow-up suggestions exist on successful analytical response
    assert len(answer_ev["result"].get("follow_up_suggestions") or []) >= 1

    # Verify stage-level performance & routing logs were recorded
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    for marker in ("REQUEST_RECEIVED", "INTENT_CLASSIFICATION", "DASHBOARD_CONTEXT_RETRIEVAL", "INTENT_ROUTING", "RESPONSE_COMPLETION"):
        assert marker in logs, f"Missing log marker: {marker}"


def test_unresolved_named_dashboard_asks_clarification_instead_of_generic_explanation(isolated_env):
    client, user = isolated_env
    ws = server.workspace(user["id"])
    ws.sheets["sales"] = pd.DataFrame([{"a": 1}])

    resp = client.post(
        "/api/chat/ask",
        json={"question": "What are the top contributors in Phantom Nonexistent Dashboard?"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    answer_ev = next((data for kind, data in events if kind == "answer"), None)
    assert answer_ev is not None
    assert "interactive visual workspace" not in answer_ev["answer"].lower()
    assert "couldn't find" in answer_ev["answer"].lower()
    assert len(answer_ev["result"].get("follow_up_suggestions") or []) >= 1


def test_followup_suggestions_survive_sql_failure_provider_auth_failure_and_followup_exception(isolated_env, monkeypatch):
    client, user = isolated_env
    ws = server.workspace(user["id"])
    ws.sheets["sales"] = pd.DataFrame([{"project": "Alpha", "revenue": 500}])

    class _ScriptedAgent:
        llm_provider = ws.sql_provider
        sql_model = ws.sql_model
        activity_callback = None
        _schema = None

        def __init__(self, mode: str):
            self.mode = mode

        def ask(self, *_args, **_kwargs):
            if self.mode == "sql_error":
                return (
                    ChatResponse(answer="Could not execute SQL"),
                    {"error": {"code": "SQL_EXECUTION_FAILED", "category": "database", "message": "raw sql error"}, "rows": [], "columns": []},
                    {},
                )
            if self.mode == "provider_auth":
                raise ModelGatewayError(
                    "Invalid API key sk-secret1234567890",
                    provider="amd",
                    model="DeepSeek-V4.1-Flash",
                    category="authentication",
                    status_code=401,
                )
            if self.mode == "success":
                return (
                    ChatResponse(answer="Alpha generated 500."),
                    {"rows": [{"project": "Alpha", "revenue": 500}], "columns": ["project", "revenue"], "row_count": 1},
                    {},
                )
            raise RuntimeError("Unexpected crash")

    # 1. SQL generation / execution failure still returns recovery follow-up suggestions
    monkeypatch.setattr(server, "agent_for", lambda _ws: _ScriptedAgent("sql_error"))
    r1 = client.post("/api/chat/ask", json={"question": "Show revenue by project"})
    ev1 = _parse_sse(r1.text)
    err1 = next(data for kind, data in ev1 if kind == "error")
    assert len(err1.get("follow_up_suggestions") or []) >= 2
    assert len((err1.get("result") or {}).get("follow_up_suggestions") or []) >= 2

    # 2. Provider auth failure returns sanitized error + recovery follow-up suggestions (no key leak)
    monkeypatch.setattr(server, "agent_for", lambda _ws: _ScriptedAgent("provider_auth"))
    r2 = client.post("/api/chat/ask", json={"question": "Show top projects"})
    ev2 = _parse_sse(r2.text)
    err2 = next(data for kind, data in ev2 if kind == "error")
    assert "sk-secret1234567890" not in r2.text
    assert err2["correlation_id"]
    assert len(err2.get("follow_up_suggestions") or []) >= 2

    # 3. Follow-up generation raising an exception NEVER breaks or overwrites a successful answer!
    import agent.followup_suggestions as fu_mod
    monkeypatch.setattr(server, "agent_for", lambda _ws: _ScriptedAgent("success"))
    monkeypatch.setattr(fu_mod, "generate_follow_up_suggestions", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("followup crash")))
    r3 = client.post("/api/chat/ask", json={"question": "Show Alpha revenue"})
    ev3 = _parse_sse(r3.text)
    ans3 = next((data for kind, data in ev3 if kind == "answer"), None)
    assert ans3 is not None
    assert "Alpha generated 500." in ans3["answer"]
    assert not any(kind == "error" for kind, _ in ev3)
