import io
import json
import logging
import time
from fastapi.testclient import TestClient
import pandas as pd

import web_api.server as server_mod
from auth.user_store import UserStore
from connectors.database_store import DatabaseStore
from email_service.account_store import EmailAccountStore
from memory.chat_history import ChatHistory


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ev_line = next((l for l in block.splitlines() if l.startswith("event:")), None)
        da_line = next((l for l in block.splitlines() if l.startswith("data:")), None)
        if ev_line and da_line:
            events.append((ev_line.split(":", 1)[1].strip(), json.loads(da_line.split(":", 1)[1].strip())))
    return events


def test_end_to_end_chat_followups_multi_source_stop_and_backend_logs(tmp_path, monkeypatch, caplog):
    db_path = tmp_path / "app.db"
    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(server_mod, "USERS", UserStore(db_path))
    monkeypatch.setattr(server_mod, "CHATS", ChatHistory(db_path))
    monkeypatch.setattr(server_mod, "DBS", DatabaseStore(db_path))
    monkeypatch.setattr(server_mod, "EMAILS", EmailAccountStore(db_path))
    monkeypatch.setattr(server_mod, "UPLOAD_ROOT", upload_root)
    monkeypatch.setattr(server_mod, "_workspaces", {})

    class FakeSQLProvider:
        model = "glm-5.3-test"

        def generate_json(self, system, user):
            if "Review whether" in system:
                return {"satisfied": True, "feedback": []}
            payload = json.loads(user)
            q = payload["question"].lower()
            sources = [s["source_id"] for s in payload["sources"]]
            proj_source = next(s for s in sources if "projects" in s)
            ticket_source = next((s for s in sources if "tickets" in s), proj_source)

            if "ticket" in q or "department" in q:
                return {
                    "source_id": ticket_source,
                    "sql": f'SELECT department, number_of_tickets, resolution_hours FROM "{ticket_source}"',
                    "parameters": [],
                }
            if "magnolia crest" in q or (payload.get("active_analysis") and "its" in q):
                if "cost" in q:
                    return {
                        "source_id": proj_source,
                        "sql": f'SELECT project_name, total_estimated_cost FROM "{proj_source}" WHERE project_name = :p0',
                        "parameters": ["Magnolia Crest"],
                    }
                if "revenue" in q:
                    return {
                        "source_id": proj_source,
                        "sql": f'SELECT project_name, revenue FROM "{proj_source}" WHERE project_name = :p0',
                        "parameters": ["Magnolia Crest"],
                    }
                return {
                    "source_id": proj_source,
                    "sql": f'SELECT project_name, profit FROM "{proj_source}" WHERE project_name = :p0',
                    "parameters": ["Magnolia Crest"],
                }
            if "sales" in q:
                return {
                    "source_id": proj_source,
                    "sql": f'SELECT project_name, number_of_sales, revenue FROM "{proj_source}"',
                    "parameters": [],
                }
            return {
                "source_id": proj_source,
                "sql": f'SELECT project_name, product_type, number_of_sales, revenue, total_estimated_cost, profit FROM "{proj_source}"',
                "parameters": [],
            }

    class FakeQwen:
        model = "qwen-local-test"

        def generate_json(self, system, user):
            if "schema evidence" in system:
                return {"hints": {}, "unresolved": []}
            data = json.loads(user)
            rows = data.get("rows") or []
            ref_answer = data.get("reference_answer") or "Completed analysis."
            return {
                "answer": ref_answer,
                "description": f"Returned {len(rows)} verified rows from the connected source.",
                "visualization": {"recommended": len(rows) > 1, "chart_type": "bar"},
            }

    orig_agent_for = server_mod.agent_for

    def patched_agent_for(ws):
        ag = orig_agent_for(ws)
        ag.pipeline.sql_provider = FakeSQLProvider()
        ag.pipeline.generator.provider = ag.pipeline.sql_provider
        ag.pipeline.qwen = FakeQwen()
        ag.pipeline.schema_builder.qwen = ag.pipeline.qwen
        ag.pipeline.interpreter.qwen = ag.pipeline.qwen
        return ag

    monkeypatch.setattr(server_mod, "agent_for", patched_agent_for)

    client = TestClient(server_mod.app)

    # 1. Sign up User 1
    res = client.post(
        "/api/auth/signup",
        json={"name": "Analyst One", "email": "one@atlas.local", "password": "password123"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert res.status_code == 200

    # 2. Upload two distinct datasets (projects financial CSV + non-monetary support tickets CSV)
    projects_df = pd.DataFrame([
        {"project_id": i, "project_name": "Magnolia Crest" if i == 1 else f"Project {i}",
         "product_type": "Villa" if i % 2 == 0 else "Apartment",
         "number_of_sales": 30 + i * 5,
         "revenue": 10_000_000 * i,
         "total_estimated_cost": 7_000_000 * i,
         "profit": 3_000_000 * i}
        for i in range(1, 10)
    ])
    tickets_df = pd.DataFrame([
        {"ticket_id": 101, "department": "Billing", "number_of_tickets": 48, "resolution_hours": 5.5},
        {"ticket_id": 102, "department": "Support", "number_of_tickets": 72, "resolution_hours": 3.8},
        {"ticket_id": 103, "department": "Platform", "number_of_tickets": 19, "resolution_hours": 11.2},
    ])

    p_buf = io.BytesIO()
    projects_df.to_csv(p_buf, index=False)
    p_buf.seek(0)
    up1 = client.post(
        "/api/files",
        files={"file": ("projects.csv", p_buf, "text/csv")},
        headers={"Origin": "http://localhost:5173"},
    )
    assert up1.status_code == 200

    t_buf = io.BytesIO()
    tickets_df.to_csv(t_buf, index=False)
    t_buf.seek(0)
    up2 = client.post(
        "/api/files",
        files={"file": ("tickets.csv", t_buf, "text/csv")},
        headers={"Origin": "http://localhost:5173"},
    )
    assert up2.status_code == 200

    # 3. Turn 1: Project details + verify backend technical logs are preserved intact!
    caplog.set_level(logging.INFO)
    caplog.clear()
    ask1 = client.post(
        "/api/chat/ask",
        json={"question": "Show me all project's details."},
        headers={"Origin": "http://localhost:5173"},
    )
    assert ask1.status_code == 200
    events1 = _parse_sse(ask1.text)
    ans1 = next(d for k, d in events1 if k == "answer")
    chat_id = ans1["chat_id"]
    sugg1 = ans1["result"]["follow_up_suggestions"]
    assert 3 <= len(sugg1) <= 4
    assert any("profit" in s.lower() or "revenue" in s.lower() for s in sugg1)

    # Confirm backend diagnostic logs were NOT removed or suppressed
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "pipeline_stage=sql_generation" in log_text
    assert "sql_generated" in log_text
    assert "result_interpretation_started" in log_text
    assert "qwen_interpretation_final" in log_text
    assert "pipeline_complete" in log_text

    # 4. Turn 2: Ask about Magnolia Crest profit in the SAME conversation
    ask2 = client.post(
        "/api/chat/ask",
        json={"question": "How much profit did we make from Magnolia Crest?", "chat_id": chat_id},
        headers={"Origin": "http://localhost:5173"},
    )
    ans2 = next(d for k, d in _parse_sse(ask2.text) if k == "answer")
    assert ans2["chat_id"] == chat_id
    sugg2 = ans2["result"]["follow_up_suggestions"]
    assert 3 <= len(sugg2) <= 4
    assert any("magnolia crest" in s.lower() for s in sugg2)
    assert "Show me all project's details." not in sugg2

    # 5. Turn 3: Click one of the generated suggestions & verify conversation context is preserved
    clicked_suggestion = sugg2[0]
    ask3 = client.post(
        "/api/chat/ask",
        json={"question": clicked_suggestion, "chat_id": chat_id},
        headers={"Origin": "http://localhost:5173"},
    )
    ans3 = next(d for k, d in _parse_sse(ask3.text) if k == "answer")
    assert ans3["chat_id"] == chat_id
    sugg3 = ans3["result"]["follow_up_suggestions"]
    assert clicked_suggestion not in sugg3

    # Verify saved conversation history has all 6 messages (3 user + 3 assistant)
    chat_history_res = client.get(f"/api/chats/{chat_id}")
    assert chat_history_res.status_code == 200
    assert len(chat_history_res.json()["messages"]) == 6

    # 6. Query second dataset (non-monetary tickets) -> verify no monetary suggestions appear
    ask_tickets = client.post(
        "/api/chat/ask",
        json={"question": "Show ticket counts by department."},
        headers={"Origin": "http://localhost:5173"},
    )
    ans_tickets = next(d for k, d in _parse_sse(ask_tickets.text) if k == "answer")
    ticket_suggs = ans_tickets["result"]["follow_up_suggestions"]
    assert len(ticket_suggs) >= 3
    for s in ticket_suggs:
        assert not any(w in s.lower() for w in ("profit", "revenue", "cost", "rupee", "inr", "ticket id"))

    # 7. Verify Stop endpoint cancels an active request for the owning user only
    import threading
    from uuid import uuid4

    ws = server_mod.workspace(1)
    req_id = str(uuid4())
    ev = threading.Event()
    with ws.active_lock:
        ws.active_requests[req_id] = ev

    stop_res = client.post(
        "/api/chat/stop",
        json={"request_id": req_id},
        headers={"Origin": "http://localhost:5173"},
    )
    assert stop_res.status_code == 200
    assert stop_res.json() == {"ok": True, "stopped": True}
    assert ev.is_set()

    # 8. Verify production SPA serves built index.html with anti-flash theme script
    spa_res = client.get("/")
    assert spa_res.status_code == 200
    assert "atlas.theme.active_session" in spa_res.text

