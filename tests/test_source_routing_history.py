"""Offline regressions for mixed-source routing and stale chat context."""
import json
import sys
import types

import pytest

from agent.source_resolver import resolve_source


@pytest.fixture
def mixed_schema():
    return {
        "excel": {
            "Restaurant_Sales_ab12cd34.xlsx::Sheet1": {
                "columns": {"Order Total": {"type": "float"}}
            }
        },
        "sql": {
            "databases": {
                "db-1": {
                    "dialect": "sqlite",
                    "parameter_style": "named",
                    "tables": {"sales": {"columns": {"Qty": {"type": "integer"}}}},
                }
            }
        },
    }


def test_excel_full_name_outweighs_generic_sql_table(mixed_schema):
    assert resolve_source("show me all restaurant sales", mixed_schema)["source"] == "excel"


def test_two_typographical_errors_still_resolve_excel(mixed_schema):
    selected = resolve_source("show me all restraunt slaes", mixed_schema)
    assert selected == {"source": "excel", "name": "Restaurant_Sales_ab12cd34.xlsx::Sheet1"}


def test_shared_generic_name_does_not_guess(mixed_schema):
    with pytest.raises(ValueError, match="Both SQL and Excel"):
        resolve_source("show me all sales", mixed_schema)


def test_exact_same_name_across_sources_asks_for_clarification():
    schema = {
        "excel": {"restaurant_sales.xlsx::Sheet1": {}},
        "sql": {"databases": {"db": {"tables": {"restaurant_sales": {}}}}},
    }
    with pytest.raises(ValueError, match="Multiple connected sources"):
        resolve_source("show restaurant sales", schema)


def test_unrelated_question_does_not_force_source(mixed_schema):
    assert resolve_source("what is a relational database", mixed_schema) is None


def test_excel_context_excludes_previous_assistant_answer(monkeypatch):
    # The planner's import requires Ollama but this test never calls a model.
    pytest.importorskip("sqlglot")
    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(Client=object))
    from agent.planner import QueryPlanner

    history = [
        {"role": "user", "content": "calculate last month's totals"},
        {"role": "assistant", "content": "OLD_ANSWER_DO_NOT_REUSE"},
    ]
    prompt = json.loads(QueryPlanner._compact_prompt({}, "show me all restaurant sales", history))
    assert prompt["QUESTION"] == "show me all restaurant sales"
    assert "OLD_ANSWER_DO_NOT_REUSE" not in json.dumps(prompt)
    assert "PREVIOUS_USER_QUESTIONS_FOR_CONTEXT_ONLY" not in prompt


def test_explicit_followup_uses_only_previous_user_questions(monkeypatch):
    pytest.importorskip("sqlglot")
    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(Client=object))
    from agent.planner import QueryPlanner

    history = [
        {"role": "user", "content": "calculate last month's totals"},
        {"role": "assistant", "content": "OLD_ANSWER_DO_NOT_REUSE"},
    ]
    prompt = json.loads(QueryPlanner._compact_prompt({}, "now show the same for this month", history))
    assert prompt["PREVIOUS_USER_QUESTIONS_FOR_CONTEXT_ONLY"] == ["calculate last month's totals"]
    assert "OLD_ANSWER_DO_NOT_REUSE" not in json.dumps(prompt)
    assert prompt["QUESTION"] == "now show the same for this month"
