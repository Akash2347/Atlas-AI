"""Regression tests for /ponytail-audit fixes."""
from __future__ import annotations

from pathlib import Path
import threading
import time

ROOT = Path(__file__).resolve().parents[1]


def test_requirements_lists_httpx_and_drops_unused_ollama():
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    normalized = [line.strip().lower() for line in reqs if line.strip() and not line.strip().startswith("#")]
    assert any(line.startswith("httpx") for line in normalized), "httpx must be declared in requirements.txt"
    assert not any(line.startswith("ollama") for line in normalized), "unused ollama SDK should be removed"


def test_workspace_eviction_disposes_idle_and_preserves_busy_workspaces():
    import web_api.server as srv

    closed: list[str] = []

    class _FakeConn:
        def __init__(self, name: str):
            self.name = name

        def close(self):
            closed.append(self.name)

    idle_ws = srv.Workspace(authorization_context="9001", last_used_at=time.time() - 7200)
    idle_ws.connectors["c1"] = _FakeConn("idle_conn")
    busy_ws = srv.Workspace(authorization_context="9002", last_used_at=time.time() - 7200)
    busy_ws.connectors["c2"] = _FakeConn("busy_conn")
    busy_ws.active_requests["req-active"] = threading.Event()

    with srv._workspaces_lock:
        srv._workspaces[9001] = idle_ws
        srv._workspaces[9002] = busy_ws
        evicted = srv._evict_idle_workspaces_unlocked(time.time())

    try:
        for ws in evicted:
            srv._dispose_workspace(ws)
        assert 9001 not in srv._workspaces
        assert 9002 in srv._workspaces
        assert closed == ["idle_conn"]
    finally:
        with srv._workspaces_lock:
            srv._workspaces.pop(9001, None)
            srv._workspaces.pop(9002, None)


def test_unified_rate_limiter_enforces_and_clears_login_buckets():
    import web_api.server as srv

    key = "127.0.0.1:audit@test.local"
    srv._clear_rate_bucket("auth_login_acct", key)
    for _ in range(3):
        assert srv._rate_limit_exceeded("auth_login_acct", key, limit=3, window_seconds=60) is False
        srv._record_rate_hit("auth_login_acct", key, window_seconds=60)
    assert srv._rate_limit_exceeded("auth_login_acct", key, limit=3, window_seconds=60) is True
    srv._clear_rate_bucket("auth_login_acct", key)
    assert srv._rate_limit_exceeded("auth_login_acct", key, limit=3, window_seconds=60) is False
