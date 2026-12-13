"""No live Ollama, database, or dataset required."""
from __future__ import annotations

from sqlalchemy.exc import DBAPIError

from agent.orchestrator import _retryable_sql_error, DataAgent
from agent.schemas import ChatResponse


def test_sql_retries_only_when_query_is_repairable():
    def driver_error(state):
        return DBAPIError("SELECT 1", (), Exception(state, "driver failure"))
    assert _retryable_sql_error(ValueError("Invalid SQL identifier"), "validation")
    assert not _retryable_sql_error(ValueError("Unknown source"), "execution")
    assert _retryable_sql_error(driver_error("42S22"), "execution")
    assert not _retryable_sql_error(driver_error("08001"), "execution")
    assert not _retryable_sql_error(driver_error("28000"), "execution")


def test_schema_advisory_is_lazy_for_chat_but_available_to_schema_explorer(monkeypatch):
    import agent.orchestrator as orchestrator

    counts = {"inspect": 0, "understand": 0, "plan": 0}

    class FakeConnector:
        connection_id = "arbitrary-source-id"

    class FakePlanner:
        def __init__(self, provider):
            pass
        def create_plan(self, question, schema, history=None, selected_source=None):
            counts["plan"] += 1
            return ChatResponse(answer="ok")

    class FakeUnderstanding:
        last_status = "understood"
        last_error = None
        def __init__(self, model=None):
            self.activity_callback = None
        def understand(self, schema):
            counts["understand"] += 1
            return {"tables": {}}

    def inspect(connector, sample_size=0):
        counts["inspect"] += 1
        return {"tables": {"any_table": {"columns": {"any_col": {"type": "int"}}}},
                "relationships": []}

    monkeypatch.setattr(orchestrator, "QueryPlanner", FakePlanner)
    monkeypatch.setattr(orchestrator, "SchemaUnderstanding", FakeUnderstanding)
    monkeypatch.setattr(orchestrator, "inspect_sql_database_cached", inspect)
    monkeypatch.setattr(orchestrator, "compact_schema", lambda raw: raw)
    monkeypatch.setattr(orchestrator, "invalidate_cached_sql_schema", lambda conn: None)
    agent = DataAgent(sql_connector=FakeConnector())
    plan, result, timing = agent.ask("any question")
    assert result["answer"] == "ok"
    assert counts == {"inspect": 1, "understand": 0, "plan": 1}
    assert timing["sql_repair_attempts"] == 0
    agent.build_schema_context()  # Schema Explorer explicitly requests AI advisory.
    assert counts["understand"] == 1
    agent.build_schema_context()
    assert counts["understand"] == 1  # Repeated page visits do not call Ollama.
    agent.refresh_schema()
    assert counts["inspect"] == 2
    assert counts["understand"] == 2


def test_ollama_logs_metrics_without_leaking_question(monkeypatch, caplog):
    from agent.llm_provider import LLMProvider
    provider = object.__new__(LLMProvider)
    provider.model = "sql-model"
    provider.support_model = "schema-model"
    seen = []

    class FakeClient:
        def chat(self, **kwargs):
            seen.append(kwargs)
            return iter([
                {"message": {"content": "some "}},
                {"message": {"content": "answer"}, "eval_count": 2,
                 "prompt_eval_count": 11, "load_duration": 123000000,
                 "eval_duration": 450000000},
            ])

    provider.client = FakeClient()
    monkeypatch.setattr("agent.llm_provider.check_cancelled", lambda: None)
    with caplog.at_level("INFO", logger="atlas.performance"):
        response = provider.generate("system", "private question content")
    assert response == "some answer"
    assert len(seen) == 1
    assert "prompt_tokens=11" in caplog.text
    assert "private question content" not in caplog.text
