"""Regression and verification tests for SQL provider routing (AMD / Gemini only) and dashboard currency consistency."""
from __future__ import annotations

from decimal import Decimal
import json
from urllib.error import HTTPError
import io

from fastapi.testclient import TestClient
import pytest

from agent.dashboard.orchestrator import DashboardOrchestrator
from agent.gemini_qwen_pipeline import (
    AMDTokenLabClient,
    AtlasPipeline,
    GeminiClient,
    GeminiSQLGenerator,
    ModelGatewayError,
    create_sql_provider,
)
import agent.gemini_qwen_pipeline as pipeline_mod
from memory.dashboard_store import DashboardStore
from agent.runtime.result_store import ResultStore
from web_api import server
from web_api.currency import CurrencyRateError, ExchangeRate


class _StubRates:
    """Deterministic exchange-rate stub for unit tests (never hits live network)."""

    def __init__(self, rate_map: dict[tuple[str, str], str] | None = None, fail: bool = False):
        self.rate_map = rate_map or {("USD", "INR"): "85.00", ("INR", "USD"): "0.0117647059"}
        self.fail = fail

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        if source == target:
            return ExchangeRate(source, target, Decimal("1"), "2026-12-20", "identity", "2026-12-20")
        if self.fail or (source, target) not in self.rate_map:
            raise CurrencyRateError(f"Rate unavailable for {source}->{target}")
        return ExchangeRate(
            source, target, Decimal(self.rate_map[(source, target)]),
            "2026-12-20T00:00:00Z", "test_fx", rate_date or "2026-12-20",
        )


@pytest.fixture()
def isolated_server(tmp_path, monkeypatch):
    db_path = tmp_path / "routing_test.db"
    monkeypatch.setattr(server, "USERS", server.UserStore(db_path))
    monkeypatch.setattr(server, "CHATS", server.ChatHistory(db_path))
    monkeypatch.setattr(server, "DBS", server.DatabaseStore(db_path))
    monkeypatch.setattr(server, "EMAILS", server.EmailAccountStore(db_path))
    monkeypatch.setattr(server, "DASHBOARDS", server.DashboardStore(db_path))
    monkeypatch.setattr(server, "KNOWLEDGE", server.KnowledgeStore(db_path))
    monkeypatch.setattr(server, "UPLOAD_ROOT", tmp_path / "uploads")
    monkeypatch.setitem(server.SQL_PROVIDER_MODELS, "amd", "DeepSeek-V4.1-Flash")
    monkeypatch.setitem(server.SQL_PROVIDER_MODELS, "gemini", "gemini-2.5-flash")
    monkeypatch.setattr(pipeline_mod, "AMD_API_KEY", "test-amd-key-12345")
    monkeypatch.setattr(pipeline_mod, "AMD_MODEL", "DeepSeek-V4.1-Flash")
    monkeypatch.setattr(pipeline_mod, "AMD_BASE_URL", "https://api.tokenlab.amd.com/v1")
    monkeypatch.setattr(pipeline_mod, "GEMINI_API_KEY", "test-gemini-key-12345")
    monkeypatch.setattr(pipeline_mod, "GEMINI_PRIMARY_MODEL", "gemini-2.5-flash")
    monkeypatch.setattr(pipeline_mod, "GEMINI_FALLBACK_MODELS", ())
    server._workspaces.clear()
    server._login_attempts.clear()
    server._rate_buckets.clear()

    client = TestClient(server.app, raise_server_exceptions=False)
    resp = client.post(
        "/api/auth/signup",
        json={"name": "Router User", "email": "router@example.com", "password": "Password123!"},
    )
    assert resp.status_code == 200, resp.text
    return client, resp.json()["user"]


def test_only_amd_and_gemini_supported_and_nvidia_openai_rejected(isolated_server):
    client, _ = isolated_server

    ov = client.get("/api/overview").json()
    assert set(ov["available_models"].keys()) == {"amd", "gemini"}
    assert set(ov["provider_status"].keys()) == {"amd", "gemini"}
    assert "nvidia" not in ov["available_models"]
    assert "openai" not in ov["available_models"]

    health = client.get("/api/health").json()
    assert set(health["providers"].keys()) == {"amd", "gemini"}

    for obsolete in ("nvidia", "openai"):
        r = client.put("/api/model", json={"provider": obsolete, "model": "some-model"})
        assert r.status_code == 400
        with pytest.raises(ValueError, match="Unsupported SQL generation provider"):
            create_sql_provider(obsolete)


def test_provider_switching_persists_across_restart_and_routes_actual_http_requests(isolated_server, monkeypatch):
    client, user = isolated_server
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")
    calls: list[dict] = []

    class _FakeResp:
        def __init__(self, body: dict):
            self._raw = json.dumps(body).encode("utf-8")
            self.headers = {}

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        url = req.full_url
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        calls.append({"url": url, "body": body})
        if "tokenlab.amd.com" in url:
            return _FakeResp({
                "choices": [{"message": {"content": json.dumps({"source_id": "db1", "sql": "SELECT 1", "parameters": []})}}]
            })
        if "generativelanguage.googleapis.com" in url:
            return _FakeResp({
                "candidates": [{"content": {"parts": [{"text": json.dumps({"source_id": "db1", "sql": "SELECT 1", "parameters": []})}]}}]
            })
        raise AssertionError(f"Unexpected provider URL called: {url}")

    monkeypatch.setattr(pipeline_mod, "urlopen", fake_urlopen)

    # 1. Select AMD Token Lab -> verify actual outgoing request destination & model
    r_amd = client.put("/api/model", json={"provider": "amd", "model": "DeepSeek-V4.1-Flash"})
    assert r_amd.status_code == 200
    assert r_amd.json() == {"provider": "amd", "model": "DeepSeek-V4.1-Flash"}

    ws = server.workspace(user["id"])
    agent = server.agent_for(ws)
    assert isinstance(agent.pipeline.sql_provider, AMDTokenLabClient)
    agent.pipeline.sql_provider.generate_json("sys", "usr")
    assert len(calls) == 1
    assert "api.tokenlab.amd.com/v1/chat/completions" in calls[0]["url"]
    assert calls[0]["body"]["model"] == "DeepSeek-V4.1-Flash"

    # 2. Switch AMD -> Gemini without restart -> verify immediate switch
    calls.clear()
    r_gem = client.put("/api/model", json={"provider": "gemini", "model": "gemini-2.5-flash"})
    assert r_gem.status_code == 200
    assert r_gem.json() == {"provider": "gemini", "model": "gemini-2.5-flash"}

    agent2 = server.agent_for(ws)
    assert isinstance(agent2.pipeline.sql_provider, GeminiClient)
    agent2.pipeline.sql_provider.generate_json("sys", "usr")
    assert len(calls) == 1
    assert "generativelanguage.googleapis.com" in calls[0]["url"]
    assert "gemini-2.5-flash" in calls[0]["url"]

    # 3. Simulate application restart (clear in-memory workspaces) -> Gemini remains persisted
    server._workspaces.clear()
    ws_restarted = server.workspace(user["id"])
    assert ws_restarted.sql_provider == "gemini"
    assert ws_restarted.sql_model == "gemini-2.5-flash"
    assert isinstance(server.agent_for(ws_restarted).pipeline.sql_provider, GeminiClient)

    # 4. Switch Gemini -> AMD -> verify persisted & active immediately
    calls.clear()
    r_back = client.put("/api/model", json={"provider": "amd", "model": "DeepSeek-V4.1-Flash"})
    assert r_back.status_code == 200
    agent3 = server.agent_for(server.workspace(user["id"]))
    assert isinstance(agent3.pipeline.sql_provider, AMDTokenLabClient)
    agent3.pipeline.sql_provider.generate_json("sys", "usr")
    assert len(calls) == 1
    assert "api.tokenlab.amd.com/v1/chat/completions" in calls[0]["url"]


def test_no_silent_fallback_when_selected_provider_fails(isolated_server, monkeypatch):
    client, user = isolated_server
    called_urls: list[str] = []

    def fail_amd(req, timeout=None):
        called_urls.append(req.full_url)
        raise HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"bad key"}}'))

    monkeypatch.setattr(pipeline_mod, "urlopen", fail_amd)
    client.put("/api/model", json={"provider": "amd", "model": "DeepSeek-V4.1-Flash"})
    agent = server.agent_for(server.workspace(user["id"]))

    with pytest.raises(ModelGatewayError) as exc_info:
        agent.pipeline.sql_provider.generate_json("sys", "usr")
    assert exc_info.value.provider == "amd"
    assert all("tokenlab.amd.com" in u for u in called_urls)
    assert not any("googleapis.com" in u or "openai.com" in u or "nvidia.com" in u for u in called_urls)


def test_legacy_nvidia_persisted_user_is_migrated_on_read(isolated_server):
    _, user = isolated_server
    with server.USERS._connect() as conn:
        conn.execute("UPDATE users SET sql_provider = 'nvidia', sql_model = 'z-ai/glm-5.3' WHERE id = ?", (user["id"],))
    sel = server.USERS.sql_selection(user["id"])
    assert sel["provider"] in {"amd", "gemini"}
    assert sel["provider"] != "nvidia"


def test_dashboard_currency_consistency_converts_usd_project_sales_summary_to_inr_by_default(tmp_path):
    store = DashboardStore(tmp_path / "dash.db")
    rstore = ResultStore(tmp_path / "results")
    orch = DashboardOrchestrator(None, store=store, result_store=rstore, rates=_StubRates())

    # Simulate a dashboard with a KPI widget and a Project Sales Summary table whose source currency is USD
    raw_table_rows = [
        {"project_name": "Project A", "currency": "USD", "total_sales_usd": 100000.0, "units_sold": 25},
        {"project_name": "Project B", "currency": "USD", "total_sales_usd": 200000.0, "units_sold": 40},
    ]
    raw_kpi_rows = [{"total_sales_usd": 300000.0}]

    dash_payload = {
        "dashboard_id": "dash_curr_1",
        "title": "Executive Sales Dashboard",
        "widgets": [
            {
                "id": "kpi_1",
                "widget_type": "kpi",
                "title": "Total Sales",
                "columns": ["total_sales_usd"],
                "rows": raw_kpi_rows,
                "status": "ready",
            },
            {
                "id": "tbl_1",
                "widget_type": "table",
                "title": "Project Sales Summary",
                "columns": ["project_name", "currency", "total_sales_usd", "units_sold"],
                "rows": raw_table_rows,
                "status": "ready",
            },
        ],
    }

    # 1. Default INR selected -> USD source values MUST convert to INR (85x), raw rows untouched!
    inr_dash = orch.apply_dashboard_currency(dash_payload, "INR")
    assert inr_dash["display_currency"] == "INR"
    kpi = inr_dash["widgets"][0]
    tbl = inr_dash["widgets"][1]

    assert kpi["column_semantics"]["total_sales_usd"]["currency"] == "INR"
    assert kpi["display_rows"][0]["total_sales_usd"] == pytest.approx(300000.0 * 85.0)
    assert kpi["rows"][0]["total_sales_usd"] == 300000.0  # raw immutable

    assert tbl["column_semantics"]["total_sales_usd"]["currency"] == "INR"
    assert tbl["display_rows"][0]["total_sales_usd"] == pytest.approx(100000.0 * 85.0)
    assert tbl["display_rows"][1]["total_sales_usd"] == pytest.approx(200000.0 * 85.0)
    assert tbl["display_rows"][0]["currency"] == "INR"
    assert tbl["display_rows"][0]["units_sold"] == 25  # non-monetary count untouched
    assert tbl["rows"][0]["currency"] == "USD"  # raw untouched
    assert tbl["rows"][0]["total_sales_usd"] == 100000.0

    # 2. Switch INR -> USD -> INR repeatedly: never double-converts!
    usd_dash = orch.apply_dashboard_currency(inr_dash, "USD")
    assert usd_dash["widgets"][1]["column_semantics"]["total_sales_usd"]["currency"] == "USD"
    assert usd_dash["widgets"][1]["display_rows"] is None  # identity with raw USD rows
    inr_again = orch.apply_dashboard_currency(usd_dash, "INR")
    assert inr_again["widgets"][1]["display_rows"][0]["total_sales_usd"] == pytest.approx(100000.0 * 85.0)

    # 3. Missing exchange rate -> never fabricates INR; preserves USD and sets limitation!
    failing_orch = DashboardOrchestrator(None, store=store, result_store=rstore, rates=_StubRates(fail=True))
    failed_dash = failing_orch.apply_dashboard_currency(dash_payload, "INR")
    assert failed_dash["widgets"][1]["column_semantics"]["total_sales_usd"]["currency"] == "USD"
    assert failed_dash["widgets"][1]["display_rows"] is None
    assert len(failed_dash["currency_conversion"]["limitations"]) >= 1
