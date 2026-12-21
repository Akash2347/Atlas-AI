import pandas as pd

from agent.followup_suggestions import generate_follow_up_suggestions
from agent.gemini_qwen_pipeline import AtlasPipeline, _active_analysis_context
from web_api.formatters import public_result


def _projects_schema() -> dict:
    return {
        "sql": {
            "databases": {
                "real_estate": {
                    "label": "Portfolio Analytics",
                    "dialect": "mssql",
                    "tables": {
                        "projects": {
                            "columns": {
                                "project_id": {"type": "INT", "primary_key": True},
                                "project_name": {"type": "NVARCHAR(120)"},
                                "product_type": {"type": "NVARCHAR(60)"},
                                "number_of_sales": {"type": "INT"},
                                "revenue": {"type": "DECIMAL(18,2)"},
                                "total_estimated_cost": {"type": "DECIMAL(18,2)"},
                                "profit": {"type": "DECIMAL(18,2)"},
                            }
                        }
                    },
                    "relationships": [],
                }
            }
        },
        "excel": {},
    }


def test_project_details_suggestions_are_contextual_and_diverse():
    schema = _projects_schema()
    rows = [
        {"project_name": f"Project {i}", "product_type": "Villas" if i % 2 == 0 else "Apartments",
         "number_of_sales": 20 + i, "revenue": 1_000_000 * i, "total_estimated_cost": 700_000 * i, "profit": 300_000 * i}
        for i in range(1, 16)
    ]
    result = {
        "rows": rows,
        "columns": list(rows[0].keys()),
        "row_count": 15,
        "total_row_count": 15,
        "sql": "SELECT project_name, product_type, number_of_sales, revenue, total_estimated_cost, profit FROM projects",
        "source_schema": schema["sql"]["databases"]["real_estate"],
        "provenance": [{"source_id": "real_estate", "table": "projects"}],
    }
    suggestions = generate_follow_up_suggestions(
        "Show me all project's details.",
        "The returned result contains 15 records across projects.",
        result,
        schema=schema,
    )
    assert 3 <= len(suggestions) <= 4
    joined = " | ".join(suggestions).lower()
    assert "profit" in joined
    assert "revenue" in joined or "sales" in joined
    assert "top 5" in joined or "highest" in joined
    assert "project_id" not in joined and "project id" not in joined


def test_entity_profit_suggestions_explore_sibling_metrics_comparison_and_ranking():
    schema = _projects_schema()
    rows = [{"project_name": "Magnolia Crest", "profit": 11307432020.0}]
    result = {
        "rows": rows,
        "columns": ["project_name", "profit"],
        "row_count": 1,
        "total_row_count": 1,
        "sql": "SELECT project_name, profit FROM projects WHERE project_name = :p0",
        "analysis_context": {"parameters": ["Magnolia Crest"], "source_id": "real_estate"},
        "source_schema": schema["sql"]["databases"]["real_estate"],
        "provenance": [{"source_id": "real_estate", "table": "projects"}],
    }
    suggestions = generate_follow_up_suggestions(
        "How much profit did we make from Magnolia Crest?",
        "Magnolia Crest generated a profit of ₹1,130.74 crore.",
        result,
        schema=schema,
    )
    assert 3 <= len(suggestions) <= 4
    joined = " | ".join(suggestions).lower()
    assert "magnolia crest" in joined
    assert "revenue" in joined or "cost" in joined
    assert "compare" in joined
    assert "highest profit" in joined


def test_sales_performance_distinguishes_counts_from_monetary_metrics():
    schema = _projects_schema()
    rows = [
        {"project_name": "Alpha", "number_of_sales": 188, "revenue": 50_000_000},
        {"project_name": "Beta", "number_of_sales": 94, "revenue": 28_000_000},
        {"project_name": "Gamma", "number_of_sales": 140, "revenue": 41_000_000},
    ]
    result = {
        "rows": rows,
        "columns": ["project_name", "number_of_sales", "revenue"],
        "row_count": 3,
        "total_row_count": 3,
        "sql": "SELECT project_name, number_of_sales, revenue FROM projects",
        "source_schema": schema["sql"]["databases"]["real_estate"],
        "provenance": [{"source_id": "real_estate", "table": "projects"}],
    }
    suggestions = generate_follow_up_suggestions(
        "Show me the sales performance of all projects.",
        "Alpha recorded 188 sales and ₹5 crore in revenue.",
        result,
        schema=schema,
    )
    assert 3 <= len(suggestions) <= 4
    joined = " | ".join(suggestions).lower()
    assert "number of sales" in joined
    assert "revenue" in joined or "product types" in joined
    for item in suggestions:
        assert "₹" not in item and "inr" not in item.lower()


def test_non_monetary_schema_never_suggests_monetary_analysis_or_identifiers():
    schema = {
        "sql": {},
        "excel": {
            "support_ops": {
                "columns": {
                    "ticket_id": {"type": "int64", "primary_key": True},
                    "department": {"type": "object"},
                    "priority_tier": {"type": "object"},
                    "number_of_tickets": {"type": "int64"},
                    "resolution_hours": {"type": "float64"},
                }
            }
        },
    }
    rows = [
        {"department": "Billing", "number_of_tickets": 42, "resolution_hours": 6.5},
        {"department": "Engineering", "number_of_tickets": 19, "resolution_hours": 14.2},
        {"department": "Operations", "number_of_tickets": 31, "resolution_hours": 8.0},
    ]
    result = {
        "rows": rows,
        "columns": list(rows[0].keys()),
        "row_count": 3,
        "total_row_count": 3,
        "sql": 'SELECT department, number_of_tickets, resolution_hours FROM "support_ops"',
        "provenance": [{"source_id": "support_ops", "table": "support_ops"}],
    }
    # Inject bad model candidates claiming unavailable monetary/time/id concepts
    bad_candidates = [
        "Which department generated the highest revenue?",
        "Compare profit margin across departments.",
        "Show monthly ticket trends over the year.",
        "What is the highest ticket id by department?",
    ]
    suggestions = generate_follow_up_suggestions(
        "Show support metrics by department.",
        "Billing has 42 tickets.",
        result,
        schema=schema,
        model_candidates=bad_candidates,
    )
    assert len(suggestions) >= 3
    for s in suggestions:
        low = s.lower()
        assert not any(word in low for word in ("revenue", "profit", "margin", "cost", "monthly", "ticket id"))


def test_suggestions_evolve_across_turns_without_repeating_answered_questions():
    schema = _projects_schema()
    rows = [
        {"project_name": f"Project {i}", "revenue": 1_000_000 * i}
        for i in range(1, 8)
    ]
    result = {
        "rows": rows,
        "columns": ["project_name", "revenue"],
        "row_count": 7,
        "total_row_count": 7,
        "sql": "SELECT project_name, revenue FROM projects",
        "source_schema": schema["sql"]["databases"]["real_estate"],
        "provenance": [{"source_id": "real_estate", "table": "projects"}],
    }
    turn1 = generate_follow_up_suggestions(
        "Show me total revenue by project.",
        "Returned revenue for 7 projects.",
        result,
        schema=schema,
    )
    assert len(turn1) >= 3
    picked = turn1[0]

    history = [
        {"role": "user", "content": "Show me total revenue by project."},
        {"role": "assistant", "content": "Returned revenue for 7 projects.", "result": result},
    ]
    turn2 = generate_follow_up_suggestions(
        picked,
        "Project 7 generated the highest revenue.",
        result,
        schema=schema,
        history=history,
    )
    assert picked not in turn2
    assert "Show me total revenue by project." not in turn2
    assert len(turn2) >= 3


def test_active_analysis_context_preserves_clicked_followup_entity_and_anaphora():
    history = [
        {"role": "user", "content": "How much profit did we make from Magnolia Crest?"},
        {
            "role": "assistant",
            "content": "Magnolia Crest generated a profit of ₹1,130.74 crore.",
            "result": {
                "sql": "SELECT profit FROM projects WHERE project_name = :p0",
                "columns": ["profit"],
                "provenance": [{"source_id": "real_estate"}],
                "analysis_context": {
                    "question": "How much profit did we make from Magnolia Crest?",
                    "source_id": "real_estate",
                    "sql": "SELECT profit FROM projects WHERE project_name = :p0",
                    "parameters": ["Magnolia Crest"],
                    "columns": ["profit"],
                    "execution_status": "success",
                },
            },
        },
    ]
    # Anaphoric follow-up ("its") preserves context
    ctx_anaphora = _active_analysis_context("What was its total estimated cost?", history)
    assert ctx_anaphora.get("source_id") == "real_estate"

    # Explicit entity continuation preserves source context across multi-source workspaces
    ctx_entity = _active_analysis_context("How much revenue did Magnolia Crest generate?", history)
    assert ctx_entity.get("source_id") == "real_estate"

    # Unrelated question does not inherit context
    assert _active_analysis_context("What is customer 104's email?", history) == {}


def test_pipeline_and_public_result_expose_validated_follow_up_suggestions():
    frame = pd.DataFrame({
        "project_name": ["Magnolia Crest", "Oakridge", "Cedar Park", "Pine Valley", "Maple Grove"],
        "product_type": ["Villa", "Apartment", "Villa", "Plot", "Apartment"],
        "number_of_sales": [42, 65, 31, 19, 54],
        "revenue": [52000000, 48000000, 31000000, 15000000, 44000000],
        "profit": [12000000, 9500000, 6200000, 3100000, 8800000],
    })
    physical = {
        "sql": {"databases": {}},
        "excel": {
            "portfolio::projects": {
                "source": "portfolio::projects",
                "type": "spreadsheet",
                "columns": {col: {"type": str(frame[col].dtype)} for col in frame.columns},
            }
        },
    }

    class FakeSQL:
        def generate_json(self, system, user):
            if "Review whether" in system:
                return {"satisfied": True, "feedback": []}
            return {
                "source_id": "portfolio::projects",
                "sql": 'SELECT project_name, revenue FROM "portfolio::projects"',
                "parameters": [],
            }

    class FakeQwenWithSuggestions:
        model = "qwen-local"

        def generate_json(self, system, user):
            if "schema evidence" in system:
                return {"hints": {}, "unresolved": []}
            return {
                "answer": "Magnolia Crest leads revenue among the 5 projects.",
                "description": "The returned table lists revenue for five projects.",
                "visualization": {"recommended": True, "chart_type": "bar", "x_axis": "project_name", "y_axis": "revenue"},
                "follow_up_suggestions": [
                    "Which project generated the highest profit?",
                    "Compare revenue and profit across projects.",
                    "Compare revenue across product types.",
                    "What is employee salary by region?",  # ungrounded -> must be filtered out!
                ],
            }

    pipeline = AtlasPipeline({}, {"portfolio::projects": frame}, qwen=FakeQwenWithSuggestions(), gemini=FakeSQL())
    _, raw_result, _ = pipeline.run("Show me total revenue by project.", physical, owner="test", scope="chat1")
    pub = public_result(raw_result)
    assert pub is not None
    suggestions = pub["follow_up_suggestions"]
    assert 3 <= len(suggestions) <= 4
    assert all("salary" not in s.lower() for s in suggestions)
    assert any("profit" in s.lower() for s in suggestions)


def test_dashboard_followups_use_real_dashboard_metrics_dimensions_and_filters():
    from agent.followup_suggestions import generate_dashboard_follow_up_suggestions

    dashboard = {
        "dashboard_id": "dash_sales_1",
        "title": "Real Estate Business Overview",
        "widgets": [
            {
                "id": "w_kpi",
                "type": "kpi",
                "title": "Total Booking Value",
                "columns": ["total_booking_value"],
                "rows": [{"total_booking_value": 125000000}],
            },
            {
                "id": "w_proj",
                "type": "bar",
                "title": "Booking Value by Project",
                "columns": ["project_name", "booking_value", "cancellation_rate"],
                "rows": [
                    {"project_name": "Magnolia Crest", "booking_value": 42000000, "cancellation_rate": 4.2},
                    {"project_name": "Cedar Ridge", "booking_value": 31000000, "cancellation_rate": 6.1},
                ],
            },
        ],
    }

    suggestions = generate_dashboard_follow_up_suggestions(
        dashboard,
        question="Show me the Real Estate Business Overview dashboard",
        active_filters=[{"label": "Status", "value": "Confirmed"}],
    )
    assert len(suggestions) >= 2
    joined = " | ".join(suggestions).lower()
    assert "real estate business overview" in joined
    assert "booking value" in joined
    assert "project" in joined
    assert "add a date filter" not in joined
    assert "refresh this dashboard" not in joined
    assert "by city" not in joined


def test_dashboard_and_recovery_never_invent_generic_fallback_suggestions():
    from agent.followup_suggestions import (
        generate_dashboard_follow_up_suggestions,
        generate_follow_up_suggestions,
        generate_recovery_follow_up_suggestions,
    )

    # Empty dashboard with no title or widgets -> no invented generic suggestions
    assert generate_dashboard_follow_up_suggestions({}) == []

    # Recovery path never returns generic unrelated prompts
    assert generate_recovery_follow_up_suggestions("What were total sales?", error_category="ai_provider") == []

    # Generic boilerplate model candidates are stripped out
    suggestions = generate_follow_up_suggestions(
        "Show me total revenue by project.",
        "Magnolia Crest leads.",
        {"rows": [], "columns": [], "row_count": 0},
        schema=None,
        model_candidates=[
            "Should I retry this analysis?",
            "Would you like to examine another metric?",
            "Refresh this dashboard",
            "Tell me something interesting.",
        ],
    )
    assert suggestions == []

