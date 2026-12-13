"""Mocked local Ollama routing, without installing Ollama or contacting services."""
import importlib
import sys
import types


def test_model_routing_separates_sql_from_other_tasks(monkeypatch):
    calls = []
    class FakeClient:
        def __init__(self, host, **options):
            self.host = host
            from agent.ollama_transport import client_options
            assert options == client_options(host)
        def chat(self, **kwargs):
            calls.append(kwargs)
            return {"message": {"content": '{"source":"sql"}'}}
    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(Client=FakeClient))
    sys.modules.pop("agent.llm_provider", None)
    provider = importlib.import_module("agent.llm_provider").LLMProvider()
    provider.generate_sql("SQL", "question")
    provider.generate("conversation", "hello")
    provider.generate_excel_plan("excel", "question")
    assert calls[0]["model"] == provider.model
    assert calls[1]["model"] == provider.support_model
    assert calls[2]["model"] == provider.support_model
    assert calls[1]["keep_alive"] == "0"
