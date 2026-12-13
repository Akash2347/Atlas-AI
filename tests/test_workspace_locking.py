"""Page endpoints must stay responsive while a long chat/schema job holds the run lock."""
import importlib
import threading
import time

import pytest

pytest.importorskip("httpx")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("WEB_SESSION_SECRET", "test-secret")
    import config
    importlib.reload(config)
    from web_api import server
    importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as test_client:
        response = test_client.post("/api/auth/signup", json={
            "name": "Tester", "email": "t@example.com", "password": "Passw0rd!long"})
        assert response.status_code == 200, response.text
        yield test_client, server


def test_overview_databases_and_files_do_not_wait_for_a_running_chat(client):
    http, server = client
    user_id = http.get("/api/auth/me").json()["user"]["id"]
    ws = server.workspace(user_id)
    release = threading.Event()
    acquired = threading.Event()

    def long_job():
        with ws.lock:  # what a running chat answer holds
            acquired.set()
            release.wait(10)

    worker = threading.Thread(target=long_job, daemon=True)
    worker.start()
    assert acquired.wait(5)
    try:
        started = time.perf_counter()
        for path in ("/api/overview", "/api/databases", "/api/files"):
            assert http.get(path).status_code == 200
        assert time.perf_counter() - started < 3
    finally:
        release.set()
        worker.join(5)
