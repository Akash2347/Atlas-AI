"""Shared headers cover discovery, metadata and owned streaming transports."""
import json

import httpx
import pytest

from agent.ollama_transport import client_options
from connectors.connection_diagnostics import diagnose_connection_failure


@pytest.mark.parametrize("host,expected", [
    ("https://fixture.ngrok-free.app", True), ("https://fixture.ngrok-free.dev/path", True),
    ("https://fixture.ngrok.io", True), ("https://fixture.ngrok.app", True),
    ("https://fixture.ngrok.dev", True), ("http://127.0.0.1:11434", False),
    ("http://localhost:11434", False), ("https://models.example.test", False),
    ("https://fixture.ngrok-free.app.example.test", False),
])
def test_ngrok_header_is_scoped_to_tunnel_hostnames(monkeypatch, host, expected):
    import config
    monkeypatch.setattr(config, "OLLAMA_HTTP_HEADERS", "{}")
    assert bool(client_options(host)) is expected
    if expected: assert client_options(host)["headers"]["ngrok-skip-browser-warning"] == "true"


def test_configurable_headers_support_custom_domains_and_explicit_overrides(monkeypatch):
    import config
    monkeypatch.setattr(config, "OLLAMA_HTTP_HEADERS", json.dumps({"Authorization": "Bearer private-fixture", "ngrok-skip-browser-warning": "configured"}))
    expected = {"headers": {"authorization": "Bearer private-fixture", "ngrok-skip-browser-warning": "configured"}}
    assert client_options("https://fixture.ngrok-free.app") == expected
    assert client_options("https://custom.example.test") == expected


@pytest.mark.parametrize("value", ["bad-json", "[]", '{"x":1}', '"secret-value"'])
def test_invalid_header_config_fails_without_echoing_values(monkeypatch, value):
    import config
    monkeypatch.setattr(config, "OLLAMA_HTTP_HEADERS", value)
    with pytest.raises(ValueError, match="OLLAMA_HTTP_HEADERS") as error:
        client_options("https://fixture.ngrok-free.app")
    assert value not in str(error.value)


def test_sdk_discovery_metadata_streaming_and_schema_requests_share_headers(monkeypatch):
    import config
    import ollama
    from agent.llm_provider import LLMProvider
    from agent.schema_understanding import _OwnedSchemaClient
    monkeypatch.setattr(config, "OLLAMA_HTTP_HEADERS", '{"X-Trace":"fixture"}')
    requests = []
    def handler(request):
        requests.append(request)
        assert request.headers["ngrok-skip-browser-warning"] == "true"
        assert request.headers["x-trace"] == "fixture"
        if request.url.path == "/api/tags": return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show": return httpx.Response(200, json={"model_info": {}})
        return httpx.Response(200, text='{"message":{"role":"assistant","content":"{}"},"done":true,"done_reason":"stop"}\n')
    sync, asynchronous = ollama.Client, ollama.AsyncClient
    monkeypatch.setattr(ollama, "Client", lambda **options: sync(**options, transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(ollama, "AsyncClient", lambda **options: asynchronous(**options, transport=httpx.MockTransport(handler)))
    provider = LLMProvider(host="https://fixture.ngrok-free.app")
    provider.client.list()
    provider.client.show("synthetic-model")
    assert provider.generate_analysis("system", "question", {}) == "{}"
    assert provider.generate_sql("system", "question") == "{}"
    assert json.loads(requests[-1].content)["model"] == provider.model
    owned = _OwnedSchemaClient("https://fixture.ngrok-free.app")
    assert owned.chat(model="synthetic-model", messages=[{"content": "system"}, {"content": "schema"}],
        keep_alive="0", options={"temperature": 0, "num_predict": 32, "num_ctx": 1024})["message"]["content"] == "{}"
    assert [request.url.path for request in requests] == ["/api/tags", "/api/show", "/api/chat", "/api/chat", "/api/chat"]
    provider.client._client.close()
    owned.provider.client._client.close()


@pytest.mark.parametrize("error,expected", [
    ("08001 SSL Provider: No credentials are available in the security package (-2146893042)", "security provider"),
    ("08001 Encryption not supported on the client (21)", "encrypted connection"),
    ("08001 certificate chain was issued by an authority that is not trusted", "certificate"),
    ("08001 cannot generate SSPI context", "security context"),
    ("08001 login timeout expired", "unreachable or timed out"),
    ("28000 login failed for user", "login was rejected"),
])
def test_odbc_diagnosis_preserves_specific_cause_before_generic_sqlstate(error, expected):
    result = diagnose_connection_failure(RuntimeError(error + " password=PRIVATE_FIXTURE"))
    assert expected in result and "PRIVATE_FIXTURE" not in result
