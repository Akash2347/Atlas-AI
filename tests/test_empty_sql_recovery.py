"""An Ollama SQL refusal must not surface as a generic ValueError."""
import json

import pytest

from agent import planner as planner_module
from agent.planner import QueryPlanner, SQLPlanningClarification
from agent.schemas import ChatResponse, SQLQuery


SCHEMA = {"sql": {"databases": {"db_custom": {
    "database_name": "live_db",
    "tables": {"test_entity_x": {
        "columns": {"attribute_x": {"type": "varchar"}}
    }},
    "relationships": [],
}}}, "excel": {}}


class FakeLLM:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def generate_sql(self, system, prompt):
        self.calls.append((system, prompt))
        return json.dumps(next(self.responses))


def new_planner(responses):
    planner = QueryPlanner.__new__(QueryPlanner)
    planner.llm = FakeLLM(responses)
    return planner


def test_first_sql_empty_retries_and_succeeds(monkeypatch):
    monkeypatch.setattr(planner_module, "SQL_REPAIR_ATTEMPTS", 1)
    planner = new_planner([
        {"source": "sql", "database_id": "db_custom", "sql": "", "parameters": []},
        {"source": "sql", "database_id": "db_custom",
         "sql": "SELECT * FROM `test_entity_x` WHERE `attribute_x` = %s",
         "parameters": ["asked_value"]},
    ])
    plan = planner.create_plan("show rows for asked_value from test_entity_x", SCHEMA)
    assert isinstance(plan, SQLQuery)
    assert plan.parameters == ["asked_value"]
    assert len(planner.llm.calls) == 2
    assert "correction_needed" in planner.llm.calls[1][1]


def test_persistent_empty_returns_safe_clarification(monkeypatch):
    monkeypatch.setattr(planner_module, "SQL_REPAIR_ATTEMPTS", 1)
    planner = new_planner([
        {"source": "sql", "database_id": "db_custom", "sql": "", "parameters": []},
        {"source": "sql", "database_id": "db_custom", "sql": "", "parameters": []},
    ])
    result = planner.create_plan("show records in test_entity_x", SCHEMA)
    assert isinstance(result, ChatResponse)
    assert "test_entity_x" in result.answer
    assert "No safe SQL can be formed" not in result.answer
    assert len(planner.llm.calls) == 2


def test_missing_sql_key_is_retried(monkeypatch):
    monkeypatch.setattr(planner_module, "SQL_REPAIR_ATTEMPTS", 1)
    planner = new_planner([
        {"source": "sql", "database_id": "db_custom"},
        {"source": "sql", "database_id": "db_custom",
         "sql": "SELECT COUNT(*) FROM `test_entity_x`", "parameters": []},
    ])
    assert isinstance(planner.generate_sql_plan("count test_entity_x", SCHEMA), SQLQuery)
    assert len(planner.llm.calls) == 2


def test_no_repair_config_still_returns_clarification(monkeypatch):
    monkeypatch.setattr(planner_module, "SQL_REPAIR_ATTEMPTS", 0)
    planner = new_planner([
        {"source": "sql", "database_id": "db_custom", "sql": "", "parameters": []}
    ])
    result = planner.create_plan("list test_entity_x", SCHEMA)
    assert isinstance(result, ChatResponse)
    assert len(planner.llm.calls) == 1


def test_empty_schema_clarifies_without_requesting_model():
    planner = new_planner([])
    with pytest.raises(SQLPlanningClarification, match="queryable tables"):
        planner.generate_sql_plan("show any data", {"sql": {"databases": {}}, "excel": {}})
    assert planner.llm.calls == []


def test_valid_sql_does_not_retry(monkeypatch):
    monkeypatch.setattr(planner_module, "SQL_REPAIR_ATTEMPTS", 1)
    planner = new_planner([{
        "source": "sql", "database_id": "db_custom",
        "sql": "SELECT COUNT(*) FROM `test_entity_x`", "parameters": []
    }])
    plan = planner.generate_sql_plan("count test_entity_x", SCHEMA)
    assert plan.sql.startswith("SELECT")
    assert len(planner.llm.calls) == 1
