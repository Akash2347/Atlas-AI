"""Tests for strict, zero-LLM dashboard intent classification."""
from __future__ import annotations

import pytest

from agent.dashboard.intent import classify_dashboard_intent
from agent.orchestrator import DataAgent


@pytest.mark.parametrize(
    "prompt",
    [
        "Build a dashboard for this database.",
        "Create a sales dashboard.",
        "Generate a dashboard showing monthly revenue.",
        "Provide me with a dashboard.",
        "Show me a dashboard for this data.",
        "Create an executive dashboard.",
        "Build a dashboard with KPIs and charts.",
        "Can you put together an interactive operations dashboard?",
        "Make me a dashboard tracking orders by region.",
        "Design a BI dashboard for our connected tables.",
    ],
)
def test_explicit_dashboard_creation_triggers_create(prompt):
    res = classify_dashboard_intent(prompt)
    assert res.intent == "dashboard_create", f"Expected dashboard_create for {prompt!r}, got {res}"
    assert res.requires_dashboard_pipeline is True


@pytest.mark.parametrize(
    "prompt,expected",
    [
        ("What is a dashboard?", "dashboard_discussion"),
        ("Explain how dashboards work.", "dashboard_discussion"),
        ("What makes a good BI dashboard?", "dashboard_discussion"),
        ("Compare a dashboard vs report.", "dashboard_discussion"),
        ("Show me a chart of monthly revenue.", "ordinary_chart_or_table"),
        ("Give me a table of sales.", "ordinary_chart_or_table"),
        ("Create a bar chart of revenue by region.", "ordinary_chart_or_table"),
        ("Plot monthly orders as a line chart.", "ordinary_chart_or_table"),
        ("Analyze monthly revenue.", "ordinary_analysis"),
        ("What was the total profit?", "ordinary_analysis"),
        ("Compare two projects.", "ordinary_analysis"),
        ("Explain why revenue decreased.", "ordinary_analysis"),
    ],
)
def test_ordinary_queries_and_discussion_never_trigger_dashboard(prompt, expected):
    res = classify_dashboard_intent(prompt)
    assert res.intent == expected, f"Expected {expected} for {prompt!r}, got {res}"
    assert res.requires_dashboard_pipeline is False


def test_dashboard_followups_operate_on_active_dashboard_while_ordinary_questions_stay_normal():
    history = [
        {"role": "user", "content": "Build a sales dashboard."},
        {
            "role": "assistant",
            "content": "Created Sales Dashboard.",
            "result": {
                "dashboard": {
                    "dashboard_id": "dash-123",
                    "title": "Sales Dashboard",
                    "version": 1,
                    "widgets": [{"id": "w1", "title": "Profit by Month", "widget_type": "chart"}],
                }
            },
        },
    ]

    # Dashboard follow-ups must target dash-123
    r_add = classify_dashboard_intent("Add a monthly trend chart.", history)
    assert r_add.intent == "dashboard_modify"
    assert r_add.target_dashboard_id == "dash-123"
    assert r_add.modification_action == "add_widget"

    r_change = classify_dashboard_intent("Change the profit chart to a bar chart.", history)
    assert r_change.intent == "dashboard_modify"
    assert r_change.target_dashboard_id == "dash-123"
    assert r_change.modification_action == "change_chart_type"
    assert r_change.requested_chart_type == "bar"

    r_remove = classify_dashboard_intent("Remove this KPI.", history)
    assert r_remove.intent == "dashboard_modify"
    assert r_remove.target_dashboard_id == "dash-123"
    assert r_remove.modification_action == "remove_widget"

    r_filter = classify_dashboard_intent("Add a date filter.", history)
    assert r_filter.intent == "dashboard_modify"
    assert r_filter.target_dashboard_id == "dash-123"
    assert r_filter.modification_action == "add_filter"

    r_comp = classify_dashboard_intent("Add a comparison with the previous period.", history)
    assert r_comp.intent == "dashboard_modify"
    assert r_comp.target_dashboard_id == "dash-123"
    assert r_comp.modification_action == "add_comparison"

    r_refresh = classify_dashboard_intent("Refresh this dashboard.", history)
    assert r_refresh.intent == "dashboard_refresh"
    assert r_refresh.target_dashboard_id == "dash-123"

    r_retrieve = classify_dashboard_intent("Show the dashboard again.", history)
    assert r_retrieve.intent == "dashboard_retrieve"
    assert r_retrieve.target_dashboard_id == "dash-123"

    r_explain = classify_dashboard_intent("Explain why this chart is declining.", history)
    assert r_explain.intent == "dashboard_explain"
    assert r_explain.target_dashboard_id == "dash-123"

    # Explicit request for a NEW dashboard creates a new one
    r_new = classify_dashboard_intent("Build a new dashboard for inventory.", history)
    assert r_new.intent == "dashboard_create"

    # Ordinary analytical question right after a dashboard stays ordinary!
    r_normal = classify_dashboard_intent("What was the total revenue last year?", history)
    assert r_normal.intent == "ordinary_analysis"
    assert r_normal.requires_dashboard_pipeline is False


def test_dashboard_discussion_uses_zero_llm_calls():
    class BoomProvider:
        def generate_json(self, *args, **kwargs):
            raise AssertionError("LLM must not be called for general dashboard discussion")

    agent = DataAgent(sql_connectors={}, excel_sources={})
    agent.pipeline.sql_provider = BoomProvider()
    agent.pipeline.qwen = BoomProvider()
    plan, result, timing = agent.ask("What is a dashboard?", history=[])
    assert "dashboard" in plan.answer.lower()
    assert "dashboard" not in result
    assert timing.get("model_calls") == 0
