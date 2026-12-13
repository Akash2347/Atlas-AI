"""Comprehensive tests for contextual BI Dashboard follow-ups and business answer generation.

Covers all 10 required scenarios:
1. Explain the entire dashboard.
2. Explain a specific chart (including large INR figures -> crore/lakh, zero scientific notation, zero raw SQL aliases).
3. Explain a specific KPI (counts formatted cleanly, no spurious currency).
4. Identify the highest-performing category.
5. Compare two named categories/projects.
6. Explain an unusual spike (without inventing unproven causation).
7. Ask a follow-up referring to a previous answer ("Why did that happen?").
8. Ask an ambiguous chart question ("Explain this chart" when 2+ charts exist with no prior focus).
9. Ask a question requiring new database data (cleanly falls back to normal verified SQL pipeline).
10. Ask a normal analytical / chart question outside dashboard context (never creates duplicate dashboards).
"""
from __future__ import annotations

import re
import time
from types import SimpleNamespace

import pytest

from agent.dashboard.intent import classify_dashboard_intent
from agent.dashboard.orchestrator import DashboardOrchestrator
from agent.orchestrator import DataAgent
from memory.dashboard_store import DashboardStore
from agent.runtime.result_store import ResultStore
from web_api.formatters import column_semantics


def _save_snapshot(result_store: ResultStore, columns: list[str], rows: list[dict], user_id: int) -> str:
    snap = result_store.materialize([{"columns": columns, "rows": rows}], owner=user_id)
    return snap["result_id"]


def _make_sample_dashboard(store: DashboardStore, result_store: ResultStore, user_id: int = 1, chat_id: int = 42):
    """Create a realistic persisted dashboard with cached ResultStore snapshots (no DB required)."""
    # 1. KPI: Total Bookings (count -> 8,012)
    r_kpi_bookings = _save_snapshot(result_store, ["total_bookings"], [{"total_bookings": 8012}], user_id)
    # 2. KPI: Total Sales Value (INR -> ₹1,548.53 crore)
    r_kpi_sales = _save_snapshot(result_store, ["total_sales_value"], [{"total_sales_value": 15485300000.0}], user_id)
    # 3. Time-series chart: Monthly Sales Trend (exact values from user report + a clear outlier spike)
    monthly_rows = [
        {"booking_month": "2021-04", "total_sales_value": 3398570000.0},   # ₹339.86 crore
        {"booking_month": "2021-10", "total_sales_value": 3120000000.0},   # ₹312 crore
        {"booking_month": "2022-04", "total_sales_value": 15485300000.0},  # ₹1,548.53 crore (massive spike)
        {"booking_month": "2022-10", "total_sales_value": 428465000.0},    # ₹42.85 crore (lowest)
        {"booking_month": "2023-04", "total_sales_value": 3569930000.0},   # ₹356.99 crore
    ]
    r_trend = _save_snapshot(result_store, ["booking_month", "total_sales_value"], monthly_rows, user_id)
    # 4. Categorical chart: Sales by Project
    project_rows = [
        {"project_name": "Project Alpha", "total_sales_value": 6400000000.0},
        {"project_name": "Project Beta", "total_sales_value": 4200000000.0},
        {"project_name": "Project Gamma", "total_sales_value": 2800000000.0},
        {"project_name": "Project Delta", "total_sales_value": 950000000.0},
    ]
    r_proj = _save_snapshot(result_store, ["project_name", "total_sales_value"], project_rows, user_id)

    widgets = [
        {
            "id": "w_kpi_bookings",
            "title": "Total Bookings",
            "widget_type": "kpi",
            "status": "ready",
            "result_id": r_kpi_bookings,
            "columns": ["total_bookings"],
            "column_semantics": column_semantics({"columns": ["total_bookings"], "rows": [{"total_bookings": 8012}]}),
            "sql": "SELECT COUNT(*) AS total_bookings FROM bookings",
            "source_id": "sales_db",
        },
        {
            "id": "w_kpi_sales",
            "title": "Total Sales Value",
            "widget_type": "kpi",
            "status": "ready",
            "result_id": r_kpi_sales,
            "columns": ["total_sales_value"],
            "column_semantics": column_semantics({"columns": ["total_sales_value"], "rows": [{"total_sales_value": 15485300000.0}]}),
            "sql": "SELECT SUM(sale_amount) AS total_sales_value FROM bookings",
            "source_id": "sales_db",
        },
        {
            "id": "w_trend_sales",
            "title": "Monthly Sales Trend",
            "widget_type": "chart",
            "status": "ready",
            "result_id": r_trend,
            "columns": ["booking_month", "total_sales_value"],
            "column_semantics": column_semantics({"columns": ["booking_month", "total_sales_value"], "rows": monthly_rows}),
            "visualization": {"recommended": True, "chart_type": "line", "x_column": "booking_month", "y_columns": ["total_sales_value"]},
            "sql": "SELECT strftime('%Y-%m', booking_date) AS booking_month, SUM(sale_amount) AS total_sales_value FROM bookings GROUP BY 1 ORDER BY 1",
            "source_id": "sales_db",
        },
        {
            "id": "w_proj_sales",
            "title": "Sales by Project",
            "widget_type": "chart",
            "status": "ready",
            "result_id": r_proj,
            "columns": ["project_name", "total_sales_value"],
            "column_semantics": column_semantics({"columns": ["project_name", "total_sales_value"], "rows": project_rows}),
            "visualization": {"recommended": True, "chart_type": "bar", "x_column": "project_name", "y_columns": ["total_sales_value"]},
            "sql": "SELECT project_name, SUM(sale_amount) AS total_sales_value FROM bookings GROUP BY project_name ORDER BY 2 DESC",
            "source_id": "sales_db",
        },
    ]

    dash = store.create_dashboard(
        owner_user_id=user_id,
        chat_id=chat_id,
        title="Executive Sales Dashboard",
        description="Overview of bookings, monthly sales value, and project contributions.",
        source_ids=["sales_db"],
        definition={"title": "Executive Sales Dashboard"},
        widgets=widgets,
        filters=[{"id": "f_proj", "column": "project_name", "label": "Project", "type": "select", "value": None}],
    )
    return dash


def _build_history_with_dashboard(dash: dict) -> list[dict]:
    return [
        {"role": "user", "content": "Create a sales dashboard."},
        {
            "role": "assistant",
            "content": f"Generated {dash['title']}.",
            "result": {"dashboard": dash},
        },
    ]


class _BoomProvider:
    """Fails immediately if any LLM call is attempted during cached dashboard explanation."""
    def generate_json(self, *args, **kwargs):
        raise AssertionError("No LLM call should occur when explaining cached dashboard results!")


class _StubPipeline:
    def __init__(self, result_store: ResultStore):
        self.result_store = result_store
        self.sql_provider = _BoomProvider()
        self.qwen = _BoomProvider()
        self.normal_runs = []

    def run(self, question, schema, **kwargs):
        self.normal_runs.append(question)
        return (
            SimpleNamespace(answer=f"Normal SQL pipeline answered: {question}"),
            {"rows": [{"value": 123}], "columns": ["value"], "row_count": 1, "answer": f"Normal SQL pipeline answered: {question}"},
            {"total_seconds": 0.05},
        )


def _make_agent(tmp_path):
    store = DashboardStore(str(tmp_path / "dash.db"))
    rstore = ResultStore(str(tmp_path / "results"))
    dash = _make_sample_dashboard(store, rstore, user_id=1, chat_id=42)

    agent = DataAgent(sql_connectors={}, excel_sources={})
    agent._schema = {"sql": {"databases": {}}, "excel": {}}

    # Fail loudly if build_schema_context(enrich=True) is called for cached dashboard explanations!
    schema_calls = []

    def _guarded_schema(enrich=True, **kwargs):
        schema_calls.append(enrich)
        if enrich:
            raise AssertionError("Schema enrichment must NOT run for cached dashboard explain follow-ups!")
        return agent._schema

    agent.build_schema_context = _guarded_schema
    agent.pipeline = _StubPipeline(rstore)

    def _ask(question: str, history: list[dict], *, user_id: int = 1, chat_id: int = 42):
        return agent.ask(
            question,
            history=history,
            authorization=str(user_id),
            chat_id=chat_id,
            dashboard_store=store,
            result_store=rstore,
        )

    return agent, _ask, dash, schema_calls


def _assert_clean_business_prose(text: str):
    """Guarantee no scientific notation, no raw SQL aliases, and no raw SQL statements appear."""
    assert not re.search(r"\d+(?:\.\d+)?e[+-]\d+", text, re.I), f"Scientific notation leaked: {text}"
    assert "total_sales_value" not in text, f"Raw SQL alias leaked: {text}"
    assert "booking_month" not in text, f"Raw SQL alias leaked: {text}"
    assert "project_name" not in text, f"Raw SQL alias leaked: {text}"
    assert not re.search(r"\bSELECT\b.+\bFROM\b", text, re.I | re.S), f"Raw SQL leaked: {text}"


def test_scenario_1_explain_entire_dashboard(tmp_path):
    agent, ask, dash, schema_calls = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, result, timing = ask("Summarize this dashboard.", history=history)
    ans = plan.answer
    _assert_clean_business_prose(ans)
    assert "Executive Summary" in ans
    assert "8,012" in ans
    assert "crore" in ans.lower()
    assert "Project Alpha" in ans
    assert schema_calls == []
    assert agent.pipeline.normal_runs == []
    assert timing["model_calls"] == 0
    assert "dashboard" not in result  # Does not recreate duplicate dashboard


def test_scenario_2_explain_key_trend_with_indian_currency_and_timing(tmp_path):
    agent, ask, dash, schema_calls = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    t0 = time.perf_counter()
    plan, result, timing = ask("Explain the key trend in this dashboard.", history=history)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    ans = plan.answer

    _assert_clean_business_prose(ans)
    assert "Monthly Sales Trend" in ans
    assert "April 2021" in ans
    assert "April 2023" in ans
    assert "₹339.86 crore" in ans
    assert "₹356.99 crore" in ans
    assert "₹1,548.53 crore" in ans
    assert "₹42.85 crore" in ans
    assert "5.0%" in ans  # (356.993 - 339.857) / 339.857 = 5.04% -> 5.0%
    assert result["analysis_context"]["explained_widget_id"] == "w_trend_sales"
    assert schema_calls == []
    assert agent.pipeline.normal_runs == []

    # Verify all required stage-level timings are present and fast (< 1 second locally)
    stages = timing["stages_ms"]
    for key in (
        "intent_classification_ms",
        "dashboard_context_resolution_ms",
        "result_retrieval_ms",
        "widget_identification_ms",
        "interpretation_ms",
        "response_generation_ms",
        "total_ms",
    ):
        assert key in stages and stages[key] >= 0.0
    assert elapsed_ms < 2000.0, f"Expected sub-2s cached follow-up, took {elapsed_ms:.1f}ms"
    print(f"\n[BENCHMARK] Cached 'Explain the key trend in this dashboard.' -> {stages}")


def test_scenario_3_explain_specific_kpi(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, result, _ = ask("Explain the Total Bookings KPI.", history=history)
    ans = plan.answer
    _assert_clean_business_prose(ans)
    assert "Total Bookings" in ans
    assert "8,012" in ans
    assert "₹" not in ans  # Count metric must NOT be formatted as currency
    assert result["analysis_context"]["explained_widget_id"] == "w_kpi_bookings"


def test_scenario_4_identify_highest_performing_category(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, result, _ = ask("Which project performed best?", history=history)
    ans = plan.answer
    _assert_clean_business_prose(ans)
    assert "Project Alpha" in ans
    assert "Project Delta" in ans
    assert "₹640 crore" in ans
    assert "%" in ans  # Share percentage included
    assert result["analysis_context"]["explained_widget_id"] == "w_proj_sales"


def test_scenario_5_compare_two_projects(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, result, _ = ask("Compare Project Alpha and Project Beta.", history=history)
    ans = plan.answer
    _assert_clean_business_prose(ans)
    assert "Project Alpha" in ans
    assert "Project Beta" in ans
    assert "₹640 crore" in ans
    assert "₹420 crore" in ans
    assert "52.4% higher" in ans
    assert result["analysis_context"]["explained_widget_id"] == "w_proj_sales"


def test_scenario_6_explain_unusual_spike(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, result, _ = ask("Explain the unusual spike in this chart.", history=history)
    ans = plan.answer
    _assert_clean_business_prose(ans)
    assert "April 2022" in ans
    assert "₹1,548.53 crore" in ans
    assert result["analysis_context"]["explained_widget_id"] == "w_trend_sales"


def test_scenario_7_followup_referring_to_previous_answer(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    # First ask about the trend so conversation focus locks onto w_trend_sales
    plan1, res1, _ = ask("Explain the monthly sales trend.", history=history)
    history.append({"role": "user", "content": "Explain the monthly sales trend."})
    history.append({"role": "assistant", "content": plan1.answer, "result": res1})

    # Now ask an anaphoric causal follow-up referring to the previous answer
    plan2, res2, _ = ask("Why did that happen?", history=history)
    ans2 = plan2.answer
    _assert_clean_business_prose(ans2)
    assert "Monthly Sales Trend" in ans2
    assert "Note on Root Cause" in ans2  # Distinguishes observed facts from unproven causation
    assert res2["analysis_context"]["explained_widget_id"] == "w_trend_sales"


def test_scenario_8_ambiguous_chart_question_requests_clarification(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, result, _ = ask("Explain this chart.", history=history)
    ans = plan.answer
    assert "Which chart" in ans
    assert "Monthly Sales Trend" in ans
    assert "Sales by Project" in ans
    assert result.get("clarification") is not None


def test_scenario_9_question_requiring_new_database_data_falls_back_to_normal_pipeline(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    # Allow schema build when falling back to the normal pipeline
    agent.build_schema_context = lambda enrich=True, **kwargs: agent._schema

    plan, result, _ = ask("Why did customer refund churn increase in Europe?", history=history)
    assert agent.pipeline.normal_runs == ["Why did customer refund churn increase in Europe?"]
    assert "Normal SQL pipeline answered" in plan.answer


def test_scenario_10_normal_analytical_and_chart_questions_remain_ordinary(tmp_path):
    agent, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)
    agent.build_schema_context = lambda enrich=True, **kwargs: agent._schema

    # Even with an active dashboard, ordinary standalone questions stay on normal chat pipeline
    r1 = classify_dashboard_intent("What is total revenue?", history)
    assert r1.intent == "ordinary_analysis"
    assert r1.requires_dashboard_pipeline is False

    r2 = classify_dashboard_intent("Show me a monthly revenue chart.", history)
    assert r2.intent == "ordinary_chart_or_table"
    assert r2.requires_dashboard_pipeline is False

    # And without dashboard context, "Compare two projects." stays ordinary_analysis
    r3 = classify_dashboard_intent("Compare two projects.", history=[])
    assert r3.intent == "ordinary_analysis"

    plan, _, _ = ask("What is total revenue?", history=history)
    assert agent.pipeline.normal_runs == ["What is total revenue?"]
    assert "Normal SQL pipeline answered" in plan.answer


def test_multi_user_isolation_blocks_cross_user_dashboard_explain(tmp_path):
    """User 2 must never be able to inspect or explain User 1's dashboard or ResultStore snapshots."""
    _, ask, dash, _ = _make_agent(tmp_path)
    history = _build_history_with_dashboard(dash)

    plan, _, _ = ask("Explain the key trend in this dashboard.", history=history, user_id=2, chat_id=99)
    assert "no active dashboard" in plan.answer.lower()
    assert "Project Alpha" not in plan.answer
    assert "339.86" not in plan.answer


def test_domain_agnostic_non_currency_percentage_and_negative_formatting(tmp_path):
    """Verify non-financial schemas (e.g., manufacturing defect rates) never get spurious currency symbols."""
    store = DashboardStore(str(tmp_path / "ops_dash.db"))
    rstore = ResultStore(str(tmp_path / "ops_results"))
    rows = [
        {"shift_month": "2024-01", "defect_rate_pct": 5.3},
        {"shift_month": "2024-02", "defect_rate_pct": 4.1},
        {"shift_month": "2024-03", "defect_rate_pct": 3.2},
    ]
    rid = _save_snapshot(rstore, ["shift_month", "defect_rate_pct"], rows, user_id=7)
    dash = store.create_dashboard(
        owner_user_id=7,
        chat_id=101,
        title="Plant Quality Monitor",
        description="Monthly defect rate tracking.",
        source_ids=["plant_db"],
        definition={"title": "Plant Quality Monitor"},
        widgets=[
            {
                "id": "w_defects",
                "title": "Monthly Defect Rate",
                "widget_type": "chart",
                "status": "ready",
                "result_id": rid,
                "columns": ["shift_month", "defect_rate_pct"],
                "column_semantics": column_semantics({"columns": ["shift_month", "defect_rate_pct"], "rows": rows}),
                "visualization": {"recommended": True, "chart_type": "line", "x_column": "shift_month", "y_columns": ["defect_rate_pct"]},
                "sql": "SELECT shift_month, defect_rate_pct FROM quality_metrics",
                "source_id": "plant_db",
            }
        ],
        filters=[],
    )
    agent = DataAgent(sql_connectors={}, excel_sources={})
    agent._schema = {"sql": {"databases": {}}, "excel": {}}
    agent.pipeline = _StubPipeline(rstore)
    history = _build_history_with_dashboard(dash)

    plan, _, _ = agent.ask(
        "Explain the key trend in this dashboard.",
        history=history,
        authorization="7",
        chat_id=101,
        dashboard_store=store,
        result_store=rstore,
    )
    ans = plan.answer
    _assert_clean_business_prose(ans)
    assert "₹" not in ans
    assert "January 2024" in ans
    assert "March 2024" in ans
    assert "5.3%" in ans
    assert "3.2%" in ans
    assert "decreased" in ans.lower()


def test_indian_currency_lakh_crore_parity_across_all_thresholds():
    """Verify backend dashboard formatter matches centralized Indian lakh/crore rules across all required test cases."""
    inr = {"total_sales_value": {"type": "currency", "currency": "INR"}}
    fmt = DashboardOrchestrator._format_business_value

    assert fmt(0, "total_sales_value", inr) == "₹0"
    assert fmt(75_000, "total_sales_value", inr) == "₹75,000"
    assert fmt(100_000, "total_sales_value", inr) == "₹1 lakh"
    assert fmt(2_500_000, "total_sales_value", inr) == "₹25 lakh"
    assert fmt(10_000_000, "total_sales_value", inr) == "₹1 crore"
    assert fmt(1_000_000_000, "total_sales_value", inr) == "₹100 crore"
    assert fmt(100_000_000_000, "total_sales_value", inr) == "₹10,000 crore"
    assert fmt(50_909_343_710, "total_sales_value", inr) == "₹5,090.93 crore"
    assert fmt(509_093_437_100, "total_sales_value", inr) == "₹50,909.34 crore"
    assert fmt(104_653_593_600, "total_sales_value", inr) == "₹10,465.36 crore"
    assert fmt(60_523_158_500, "total_sales_value", inr) == "₹6,052.32 crore"
    assert fmt(-450_000, "total_sales_value", inr) == "-₹4.5 lakh"
    assert fmt(12_345.678, "total_sales_value", inr) == "₹12,345.68"
    assert fmt(None, "total_sales_value", inr) == "N/A"

    # Non-financial counts & percentages never turn into lakh/crore or currency
    assert fmt(8012, "total_bookings", {"total_bookings": {"type": "count"}}) == "8,012"
    assert fmt(150_000, "total_bookings", {"total_bookings": {"type": "count"}}) == "1,50,000"
    assert fmt(26.8, "profit_margin", {"profit_margin": {"type": "percentage"}}) == "26.8%"


def test_public_dashboard_attaches_inr_currency_and_classifies_singular_sale_value_columns():
    """Regression guard for real DB schema columns (total_sale_value_sum, total_sale_value, total_brokerage_amount, project_name)."""
    from web_api.formatters import public_dashboard
    from agent.gemini_qwen_pipeline import ResultInterpreter

    raw_dash = {
        "dashboard_id": "dash-real-regression",
        "title": "Real Estate Business Overview",
        "version": 1,
        "widgets": [
            {
                "id": "kpi_total_sales",
                "widget_type": "kpi",
                "title": "Total Sales Value",
                "sql": "SELECT SUM(total_sale_value) AS total_sale_value_sum FROM bookings",
                "columns": ["total_sale_value_sum"],
                "rows": [{"total_sale_value_sum": 509_093_437_100}],
                "status": "ready",
            },
            {
                "id": "sales_by_project",
                "widget_type": "chart",
                "title": "Sales Value by Project",
                "sql": "SELECT p.project_name, SUM(b.total_sale_value) AS total_sale_value FROM bookings b JOIN projects p ON b.project_id = p.id GROUP BY p.project_name",
                "columns": ["project_name", "total_sale_value"],
                "rows": [{"project_name": "The Aurelian", "total_sale_value": 104_653_593_600}],
                "status": "ready",
            },
            {
                "id": "brokerage_by_status",
                "widget_type": "chart",
                "title": "Channel Partner Brokerage by Status",
                "sql": "SELECT status, SUM(brokerage_amount) AS total_brokerage_amount FROM brokerage GROUP BY status",
                "columns": ["status", "total_brokerage_amount"],
                "rows": [{"status": "Paid", "total_brokerage_amount": 3_562_187_671.25}],
                "status": "ready",
            },
        ],
    }
    pub = public_dashboard(raw_dash)
    by_id = {w["id"]: w for w in pub["widgets"]}

    assert by_id["kpi_total_sales"]["column_semantics"]["total_sale_value_sum"]["type"] == "currency"
    assert by_id["kpi_total_sales"]["column_semantics"]["total_sale_value_sum"]["currency"] == "INR"
    assert by_id["sales_by_project"]["column_semantics"]["total_sale_value"]["type"] == "currency"
    assert by_id["sales_by_project"]["column_semantics"]["total_sale_value"]["currency"] == "INR"
    # Text dimension project_name must NOT be misclassified as count!
    assert by_id["sales_by_project"]["column_semantics"]["project_name"]["type"] == "unknown"
    assert by_id["brokerage_by_status"]["column_semantics"]["total_brokerage_amount"]["type"] == "currency"
    assert by_id["brokerage_by_status"]["column_semantics"]["total_brokerage_amount"]["currency"] == "INR"

    # AI prose containing scientific notation is rejected by ResultInterpreter._grounded
    assert ResultInterpreter._grounded(
        "Sales rose from 3.39857e+09 to 3.56993e+09.",
        "Explain sales",
        [{"total_sale_value": 3398570000}],
    ) is False



