from __future__ import annotations

import threading
import time
import types
from uuid import uuid4

from fastapi.testclient import TestClient

from agent.cancellation import CancelledGeneration, check_cancelled
from web_api import server


def _authed_client(monkeypatch):
    user = {"id": 99123, "name": "Lifecycle Tester", "email": "lifecycle@example.com"}
    monkeypatch.setattr(
        server.USERS,
        "sql_selection",
        lambda uid: {"provider": "amd", "model": "DeepSeek-V4.1-Flash"},
    )
    server.app.dependency_overrides[server._current_user] = lambda: user
    ws = server.workspace(user["id"])
    with ws.state_lock:
        ws.connectors = {"test_db": object()}
        ws.sheets = {}
        ws.agent = None
        ws.cached_schema = None
        ws.schema_dirty = True
    with ws.active_lock:
        ws.active_requests.clear()
        ws.active_jobs.clear()
    return TestClient(server.app), user, ws


def test_sse_disconnect_does_not_cancel_backend_worker(monkeypatch):
    client, user, ws = _authed_client(monkeypatch)
    worker_started = threading.Event()
    allow_finish = threading.Event()
    worker_finished = threading.Event()
    saved_messages: list[tuple[int, str, str]] = []

    class FakeAgent:
        llm_provider = ws.sql_provider
        sql_model = ws.sql_model
        activity_callback = None

        def ask(self, question, history, **kwargs):
            worker_started.set()
            assert allow_finish.wait(timeout=5.0), "test timed out waiting to finish worker"
            # Must NOT be cancelled even though the SSE client disconnected earlier.
            check_cancelled()
            plan = types.SimpleNamespace(answer="Total revenue is ₹12,50,000.")
            result = {"rows": [{"total": 1250000}], "columns": ["total"], "row_count": 1}
            worker_finished.set()
            return plan, result, {}

    monkeypatch.setattr(server, "_owned_chat", lambda cid, u: None)
    monkeypatch.setattr(server, "_restore_sheets", lambda w, uid: None)
    monkeypatch.setattr(server, "agent_for", lambda w: FakeAgent())
    monkeypatch.setattr(server.CHATS, "create_chat", lambda title, uid: 701)
    monkeypatch.setattr(server.CHATS, "get_messages", lambda cid, uid: [{"id": 88, "role": "assistant", "content": "Total revenue is ₹12,50,000."}])
    monkeypatch.setattr(
        server.CHATS,
        "add_message",
        lambda cid, role, content, **kw: saved_messages.append((cid, role, content)),
    )
    monkeypatch.setattr(server.DASHBOARDS, "get_latest_for_chat", lambda cid, uid: None)
    monkeypatch.setattr(server.DASHBOARDS, "list_dashboards", lambda uid: [])

    req_id = str(uuid4())

    try:
        # Directly invoke chat_ask and close the SSE body_iterator mid-flight to
        # simulate an immediate client/browser disconnect during tab navigation.
        async def _disconnect_mid_stream():
            fake_req = types.SimpleNamespace(state=types.SimpleNamespace(correlation_id="req_test_nav"))
            payload = server.ChatInput(question="What is total revenue?", request_id=req_id)
            response = await server.chat_ask(payload, fake_req, user)
            assert await asyncio.to_thread(worker_started.wait, 3.0)
            # Close the SSE async generator before the worker completes (client disconnect).
            await response.body_iterator.aclose()
            # Allow backend worker to finish after client disconnect.
            allow_finish.set()
            assert await asyncio.to_thread(worker_finished.wait, 5.0), "worker was unexpectedly cancelled on disconnect"
            await asyncio.sleep(0.05)

        import asyncio
        asyncio.run(_disconnect_mid_stream())

        # Wait briefly for finally block to mark job completed.
        deadline = time.time() + 3.0
        status_payload = {}
        while time.time() < deadline:
            r = client.get(f"/api/chat/status?request_id={req_id}")
            assert r.status_code == 200
            status_payload = r.json()
            if status_payload.get("job", {}).get("status") == "completed":
                break
            time.sleep(0.05)

        assert status_payload["job"]["status"] == "completed"
        assert status_payload["job"]["chat_id"] == 701
        assert any(role == "assistant" and bool(str(content).strip()) for _, role, content in saved_messages)
    finally:
        allow_finish.set()
        server.app.dependency_overrides.clear()


def test_explicit_chat_stop_cancels_running_worker(monkeypatch):
    client, user, ws = _authed_client(monkeypatch)
    worker_started = threading.Event()
    worker_cancelled = threading.Event()

    class FakeCancellableAgent:
        llm_provider = ws.sql_provider
        sql_model = ws.sql_model
        activity_callback = None

        def ask(self, question, history, **kwargs):
            worker_started.set()
            for _ in range(100):
                try:
                    check_cancelled()
                except CancelledGeneration:
                    worker_cancelled.set()
                    raise
                time.sleep(0.03)
            return types.SimpleNamespace(answer="Should not finish"), {"rows": [], "columns": [], "row_count": 0}, {}

    monkeypatch.setattr(server, "_owned_chat", lambda cid, u: None)
    monkeypatch.setattr(server, "_restore_sheets", lambda w, uid: None)
    monkeypatch.setattr(server, "agent_for", lambda w: FakeCancellableAgent())
    monkeypatch.setattr(server.CHATS, "create_chat", lambda title, uid: 702)
    monkeypatch.setattr(server.CHATS, "add_message", lambda *a, **kw: None)
    monkeypatch.setattr(server.DASHBOARDS, "get_latest_for_chat", lambda cid, uid: None)
    monkeypatch.setattr(server.DASHBOARDS, "list_dashboards", lambda uid: [])

    req_id = str(uuid4())
    stream_done = threading.Event()

    def run_stream():
        with client.stream(
            "POST",
            "/api/chat/ask",
            json={"question": "Long running query", "request_id": req_id},
        ) as resp:
            for _ in resp.iter_lines():
                pass
        stream_done.set()

    try:
        t = threading.Thread(target=run_stream, daemon=True)
        t.start()
        assert worker_started.wait(timeout=3.0)

        stop_resp = client.post("/api/chat/stop", json={"request_id": req_id})
        assert stop_resp.status_code == 200
        assert stop_resp.json()["stopped"] is True

        assert worker_cancelled.wait(timeout=3.0), "explicit /api/chat/stop must cancel worker"
        assert stream_done.wait(timeout=3.0)
    finally:
        server.app.dependency_overrides.clear()


def test_schema_get_serves_cache_without_blocking_on_chat_lock(monkeypatch):
    client, user, ws = _authed_client(monkeypatch)
    build_calls = {"count": 0}
    refresh_calls = {"count": 0}

    class FakeSchemaAgent:
        schema_errors = {}
        schema_understanding_status = {"test_db": "ready"}
        activity_callback = None

        def build_schema_context(self):
            build_calls["count"] += 1
            return {
                "sql": {
                    "databases": {
                        "test_db": {
                            "label": "SalesDB",
                            "dialect": "postgresql",
                            "tables": {"orders": {"columns": {"id": {"type": "INT"}}}},
                            "relationships": [],
                        }
                    }
                },
                "excel": {"sheets": {}},
            }

        def refresh_schema(self):
            refresh_calls["count"] += 1
            return self.build_schema_context()

    monkeypatch.setattr(server, "_restore_sheets", lambda w, uid: None)
    monkeypatch.setattr(server, "agent_for", lambda w: FakeSchemaAgent())

    try:
        # First call populates cache
        r1 = client.get("/api/schema")
        assert r1.status_code == 200
        assert build_calls["count"] == 1
        assert "orders" in r1.json()["schema"]["sql"]["test_db"]["tables"]

        # Simulate a long-running chat query holding ws.lock on another thread.
        lock_acquired = threading.Event()
        release_lock = threading.Event()

        def hold_chat_lock():
            with ws.lock:
                lock_acquired.set()
                release_lock.wait(timeout=5.0)

        holder = threading.Thread(target=hold_chat_lock, daemon=True)
        holder.start()
        assert lock_acquired.wait(timeout=2.0)

        try:
            t0 = time.perf_counter()
            r2 = client.get("/api/schema")
            elapsed = time.perf_counter() - t0
            assert r2.status_code == 200
            assert elapsed < 1.0, f"/api/schema blocked on ws.lock for {elapsed:.2f}s"
            assert build_calls["count"] == 1, "cached schema must not re-run inspection"
            assert ws.schema_progress["status"] == "completed"
        finally:
            release_lock.set()
            holder.join(timeout=2.0)

        # Explicit refresh=true refreshes schema and updates cache
        r3 = client.get("/api/schema?refresh=true")
        assert r3.status_code == 200
        assert refresh_calls["count"] == 1
    finally:
        server.app.dependency_overrides.clear()
