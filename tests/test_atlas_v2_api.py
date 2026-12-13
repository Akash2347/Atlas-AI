"""Authenticated API and existing SSE envelope compatibility for the new workflow."""
import importlib
import json
import threading
import time

import pandas as pd
import pytest


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "application.db"))
    monkeypatch.setenv("WEB_SESSION_SECRET", "synthetic-test-secret")
    import config
    importlib.reload(config)
    from web_api import server
    importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as client:
        assert client.post("/api/auth/signup", json={"name": "Analyst", "email": "analyst@example.test", "password": "StrongPassword42!"}).status_code == 200
        user = client.get("/api/auth/me").json()["user"]
        server.workspace(user["id"]).sheets["Frame"] = pd.DataFrame({"value": [2, 3, 5]})
        yield client, server, user


def events(response):
    return [(chunk.splitlines()[0].removeprefix("event: "), json.loads(chunk.splitlines()[1].removeprefix("data: ")))
            for chunk in response.text.strip().split("\n\n") if chunk.startswith("event:")]


def test_api_and_react_preserve_executed_values(api_client):
    from test_table_values import Proposals, proposal, render_result
    from agent.reasoning.engine import ReasoningEngine
    client, server, user = api_client
    ws = server.workspace(user["id"])
    ws.sheets = {"Entries": pd.DataFrame({"code": ["TX-A", "TX-B"], "units": [3, 2],
                                         "price": [450.5, None],
                                         "day": pd.to_datetime(["2025-01-02", None])})}
    provider = Proposals(proposal(corrupt=True), proposal())
    server.agent_for(ws).reasoning_engine = ReasoningEngine(provider)
    response = client.post("/api/chat/ask", json={"question": "analysis"})
    answers = [data for kind, data in events(response) if kind == "answer"]
    assert answers, response.text
    result = answers[0]["result"]
    assert result["verification"]["status"] == "VERIFIED", result
    assert result["rows"][0]["code"] == "TX-A"
    assert result["rows"][0]["units"] == 3
    assert result["rows"][1]["price"] is None
    assert result["rows"][1]["day"] is None
    render_result(result)


def test_sse_result_history_and_zero_call_compatibility(api_client):
    client, server, user = api_client
    response = client.post("/api/chat/ask", json={"question": "count rows in Frame"})
    assert response.status_code == 200
    parsed = events(response)
    answer = [payload for kind, payload in parsed if kind == "answer"][0]
    assert answer["result"]["rows"] == [{"count": 3}]
    assert answer["result"]["verification"]["status"] == "VERIFIED"
    assert answer["result"]["performance"]["model_calls"] == 0
    assert any(kind == "progress" and data["component"] == "analysis" for kind, data in parsed)
    history = client.get(f"/api/chats/{answer['chat_id']}").json()
    assert len(history["messages"]) == 2
    assert history["messages"][-1]["result"]["rows"] == [{"count": 3}]
    assert "pending_analysis" not in answer["result"]


def test_metadata_authentication_version_and_validation(api_client):
    client, server, user = api_client
    assert client.get("/api/analytical-metadata").json()["version"] == 0
    result = client.put("/api/analytical-metadata", json={"definitions": {"measure": "Explicit user-provided meaning"}})
    assert result.status_code == 200
    assert result.json()["version"] == 1
    invalid = {"relationships": [{"left": {"source": {"kind": "excel", "source_id": "Frame", "table": "Frame"}, "columns": ["unknown"]},
                                  "right": {"source": {"kind": "excel", "source_id": "Frame", "table": "Frame"}, "columns": ["value"]}}]}
    assert client.put("/api/analytical-metadata", json=invalid).status_code == 422
    assert client.get("/api/analytical-metadata").json()["version"] == 1
    client.post("/api/auth/logout")
    assert client.get("/api/analytical-metadata").status_code == 401
    assert client.post("/api/chat/ask", json={"question": "count rows in Frame"}).status_code == 401


def test_chat_ownership_and_clarification_cannot_cross_users(api_client):
    client, server, user = api_client
    chat = client.post("/api/chats").json()["id"]
    client.post("/api/auth/logout")
    assert client.post("/api/auth/signup", json={"name": "Other", "email": "other@example.test", "password": "DifferentPassword42!"}).status_code == 200
    assert client.get(f"/api/chats/{chat}").status_code == 404
    assert client.post("/api/chat/ask", json={"question": "answer", "chat_id": chat, "resume_id": "untrusted"}).status_code == 404
    assert client.get("/api/analytical-metadata").json()["metadata"]["definitions"] == {}


def test_unresolved_analysis_is_terminal_and_next_request_is_independent(api_client):
    client, server, user = api_client
    from agent.reasoning.requirements import deterministic_plan
    from agent.reasoning.analytical_ir import Definition
    from agent.reasoning.engine import ReasoningEngine
    class Provider:
        calls = 0
        def generate_analysis(self, system, raw, schema):
            self.calls += 1
            p = deterministic_plan("count rows in Frame", {"excel": {"Frame": {"columns": {"value": "int64"}}}})
            p.requirements[0].evidence = json.loads(raw)["question"]
            if self.calls == 1:
                p.definitions = [Definition(id="definition", text="Which explicit definition should I use?", evidence="", origin="unresolved")]
            from test_atlas_v2 import associated_model_json
            return associated_model_json(p, raw)
    provider = Provider()
    agent = server.agent_for(server.workspace(user["id"]))
    agent.reasoning_engine = ReasoningEngine(provider)
    first = client.post("/api/chat/ask", json={"question": "analysis requested"})
    answer = [data for kind, data in events(first) if kind == "answer"][0]
    assert answer["result"]["verification"]["status"] == "UNRESOLVED"
    assert answer["result"]["performance"]["workflow_state"] == "UNRESOLVED"
    assert not answer["result"].get("clarification") and "?" not in answer["answer"]
    assert "pending_analysis" not in answer["result"]
    messages = client.get(f"/api/chats/{answer['chat_id']}").json()["messages"]
    assert "pending_analysis" not in messages[-1]["result"]
    agent.reasoning_engine = ReasoningEngine(provider)
    resumed = client.post("/api/chat/ask", json={"question": "count rows in Frame", "chat_id": answer["chat_id"]})
    final = [data for kind, data in events(resumed) if kind == "answer"][0]
    assert final["result"]["verification"]["status"] == "VERIFIED"
    assert final["result"]["rows"] == [{"count": 3}]
    assert provider.calls == 1


def test_first_records_resolve_from_discovered_names_and_verified_keys(api_client):
    client, server, user = api_client
    ws = server.workspace(user["id"])
    ws.sheets = {"RestaurantSales": pd.DataFrame({"sequence": list(range(20)), "measure": list(range(20))})}
    ws.agent = None
    metadata = {"keys": [{"source": {"kind": "excel", "source_id": "RestaurantSales", "table": "RestaurantSales"}, "columns": ["sequence"]}]}
    assert client.put("/api/analytical-metadata", json=metadata).status_code == 200
    response = client.post("/api/chat/ask", json={"question": "Show me the first 10 records from the restaurant sales data."})
    answer = [data for kind, data in events(response) if kind == "answer"][0]
    assert [r["sequence"] for r in answer["result"]["rows"]] == list(range(10))
    assert answer["result"]["performance"]["model_calls"] == 0
    assert answer["result"]["verification"]["status"] == "VERIFIED"


def test_model_deadline_is_a_terminal_error_event_and_releases_request(api_client, monkeypatch):
    from agent.runtime.execution_budget import ExecutionBudget
    from agent.reasoning.engine import ReasoningEngine
    from test_clause_and_runtime_fixes import AsyncModel, async_provider
    client, server, user = api_client
    model = AsyncModel(delay=5)
    agent = server.agent_for(server.workspace(user["id"]))
    agent.reasoning_engine = ReasoningEngine(async_provider(model))
    # Exercise the model deadline independently of schema/context preparation time.
    monkeypatch.setattr(ExecutionBudget, "configured", classmethod(lambda cls: ExecutionBudget(
        timeout_seconds=3, execution_reserve_seconds=0.7, model_operation_timeout_seconds=0.2)))
    started = time.monotonic()
    response = client.post("/api/chat/ask", json={"question": "Analyze the collection"})
    parsed = events(response)
    errors = [data for kind, data in parsed if kind == "error"]
    assert errors and errors[0]["code"] == "MODEL_DEADLINE"
    assert not any(kind == "answer" for kind, data in parsed)
    assert time.monotonic() - started < 2
    assert model.closed and model.transport_closed and model.active == 0
    assert not server.workspace(user["id"]).active_requests


def test_model_service_failure_does_not_leave_frontend_waiting(api_client):
    from agent.reasoning.engine import ReasoningEngine
    from test_clause_and_runtime_fixes import AsyncModel, async_provider
    client, server, user = api_client
    model = AsyncModel(failure=ConnectionError("private connection information"))
    server.agent_for(server.workspace(user["id"])).reasoning_engine = ReasoningEngine(async_provider(model))
    response = client.post("/api/chat/ask", json={"question": "Analyze the collection"})
    errors = [data for kind, data in events(response) if kind == "error"]
    assert len(errors) == 1 and errors[0]["code"] == "MODEL_OR_SOURCE_FAILURE"
    assert "private connection" not in response.text
    assert not server.workspace(user["id"]).active_requests


def test_expired_workspace_queue_cannot_start_late_model_work(api_client, monkeypatch):
    from agent.runtime.execution_budget import ExecutionBudget
    client, server, user = api_client
    ws = server.workspace(user["id"])
    acquired, release = threading.Event(), threading.Event()
    def occupy():
        with ws.lock:
            acquired.set()
            release.wait(2)
    worker = threading.Thread(target=occupy)
    worker.start()
    assert acquired.wait(1)
    monkeypatch.setattr(ExecutionBudget, "configured", classmethod(lambda cls: ExecutionBudget(timeout_seconds=0.15)))
    try:
        response = client.post("/api/chat/ask", json={"question": "Analyze the collection"})
        errors = [data for kind, data in events(response) if kind == "error"]
        assert errors and errors[0]["code"] == "ANALYSIS_DEADLINE"
        until = time.monotonic() + 1
        while ws.active_requests and time.monotonic() < until:
            time.sleep(0.01)
        assert not ws.active_requests
        assert worker.is_alive() and not release.is_set()
    finally:
        release.set(); worker.join(1)
