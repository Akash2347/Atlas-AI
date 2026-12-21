"""Automated AI Answer Reliability & Hallucination Prevention Test Suite.

Clearly separates:
  - SECTION A: Real Connected Datasource (`RealEstateDB`, strictly read-only)
    answer-grounding & claim-validation tests against actual live SQL results.
  - SECTION B: Controlled Hallucination, Claim Validation, Qwen Failure Fallback,
    Chart-Answer Consistency, and Follow-up Context Isolation Tests.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from agent.answer_validator import validate_answer_claims
from agent.gemini_qwen_pipeline import (
    ModelGatewayError,
    ResultInterpreter,
    SQLQuery,
    _active_analysis_context,
)


class _StubQwen:
    model = "qwen-test-stub"

    def __init__(self, payload: Any = None, exc: Exception | None = None):
        self._payload = payload
        self._exc = exc
        self.last_system = ""
        self.last_user = ""

    def generate_json(self, system: str, user: str) -> dict:
        self.last_system = system
        self.last_user = user
        if self._exc is not None:
            raise self._exc
        return self._payload


# =============================================================================
# SECTION A — REAL CONNECTED DATASOURCE TESTS (RealEstateDB, strictly read-only)
# =============================================================================

def _try_connect_realestate():
    try:
        from web_api.server import DBS
        rows = DBS.list_connections(1)
        target = next(
            (r for r in rows if "realestate" in str(r.get("label") or r.get("database") or "").lower()),
            rows[0] if rows else None,
        )
        if not target:
            return None
        conn = DBS.build_connector(1, str(target["id"]))
        if not conn.test_connection():
            return None
        return str(target["id"]), conn
    except Exception:
        return None


@pytest.fixture(scope="module")
def realestate_conn():
    env = _try_connect_realestate()
    if env is None:
        pytest.skip("Real connected datasource (RealEstateDB / MSSQL) is unreachable")
    return env


def test_real_datasource_ranking_and_causal_hallucination_caught_on_live_rows(realestate_conn):
    """RealEstateDB (read-only): Real top-5 project sales rows catch both a swapped ranking claim
    and an invented marketing-campaign causal explanation."""
    conn_id, conn = realestate_conn
    res = conn.execute_select(
        "SELECT TOP 5 p.project_name, SUM(b.total_sale_value) AS total_sale_value "
        "FROM booking b JOIN project p ON p.project_id = b.project_id "
        "GROUP BY p.project_name ORDER BY total_sale_value DESC",
        params=[],
    )
    rows = res["rows"]
    assert len(rows) == 5
    top_name = rows[0]["project_name"]
    second_name = rows[1]["project_name"]

    # 1. Swapped ranking claim (#2 claimed as highest) must trigger hard fallback to true #1
    interp_rank = ResultInterpreter(_StubQwen({
        "answer": f"{second_name} is the highest project by total sale value.",
        "description": f"{second_name} leads all projects.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp_rank.interpret(
        "Which project has the highest total sale value?",
        SQLQuery(sql="SELECT TOP 5 p.project_name, SUM(b.total_sale_value) AS total_sale_value FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name ORDER BY total_sale_value DESC", parameters=[], database_id=conn_id),
        res,
    )
    assert top_name.lower() in ans.lower()
    assert not ans.lower().startswith(f"{second_name.lower()} is the highest")

    # 2. Invented causal explanation on real rows must be stripped
    interp_causal = ResultInterpreter(_StubQwen({
        "answer": f"{top_name} leads total sale value because of superior digital advertising and luxury broker incentives.",
        "description": "Stronger marketing outreach drove bookings.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans_c, desc_c, _viz_c, _lim_c = interp_causal.interpret(
        "Why does the top project lead total sale value?",
        SQLQuery(sql="SELECT TOP 5 p.project_name, SUM(b.total_sale_value) AS total_sale_value FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name ORDER BY total_sale_value DESC", parameters=[], database_id=conn_id),
        res,
    )
    assert "digital advertising" not in (ans_c + " " + desc_c).lower()
    assert "broker incentives" not in (ans_c + " " + desc_c).lower()
    assert "do not establish" in ans_c.lower() or top_name.lower() in ans_c.lower()


def test_real_datasource_cleared_vs_bounced_prompt_compaction_and_grounding(realestate_conn):
    """RealEstateDB (read-only): Real cleared vs bounced receipt rows stay grounded and Qwen prompt
    payload is compacted (<= 25 rows, <= 10 formatted_rows, no prior prose)."""
    conn_id, conn = realestate_conn
    res = conn.execute_select(
        "SELECT receipt_status, COUNT(*) AS receipt_count, SUM(amount) AS total_amount "
        "FROM receipt GROUP BY receipt_status ORDER BY total_amount DESC",
        params=[],
    )
    stub = _StubQwen({
        "answer": "Cleared receipts total ₹36,983.25 crore across 62,039 receipts, while bounced receipts total ₹169.32 crore across 281 receipts.",
        "description": "Based on all receipts grouped by receipt_status.",
        "visualization": {"recommended": True, "chart_type": "bar", "category_field": "receipt_status", "value_field": "total_amount"},
        "follow_up_suggestions": [],
    })
    interp = ResultInterpreter(stub)
    ans, _desc, viz, _lim = interp.interpret(
        "Compare cleared vs bounced receipt amounts",
        SQLQuery(sql="SELECT receipt_status, COUNT(*) AS receipt_count, SUM(amount) AS total_amount FROM receipt GROUP BY receipt_status", parameters=[], database_id=conn_id),
        res,
        analysis_context={"question": "prior", "answer": "UNVERIFIED PROSE SHOULD BE STRIPPED", "previous": {"x": 1}},
    )
    assert "36,983.25" in ans
    assert "169.32" in ans
    assert viz["recommended"] is True and viz["chart_type"] == "bar"
    prompt_payload = json.loads(stub.last_user)
    assert "answer" not in prompt_payload["active_analysis"]
    assert "previous" not in prompt_payload["active_analysis"]
    assert len(prompt_payload["rows"]) <= 25
    assert len(prompt_payload["formatted_rows"]) <= 10


# =============================================================================
# SECTION B — CONTROLLED HALLUCINATION, VALIDATION & FALLBACK TESTS
# =============================================================================

def test_numeric_alteration_and_currency_mismatch_blocked():
    interp = ResultInterpreter(_StubQwen({
        "answer": "Total sales reached ₹999 crore.",
        "description": "Total sales was ₹999 crore.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp.interpret(
        "What is total sales?",
        SQLQuery(sql="SELECT SUM(total_sale_value) AS total_sales FROM booking", parameters=[], database_id="syn"),
        {"columns": ["total_sales"], "rows": [{"total_sales": 5000000000}], "row_count": 1},
    )
    assert "999" not in ans
    assert "500" in ans


def test_unsupported_causal_claim_and_recommendation_stripped():
    report = validate_answer_claims(
        answer="Sales increased by 20% because the marketing campaign performed better. You should immediately double ad spend.",
        description="Stronger consumer sentiment drove the jump.",
        question="Why did sales increase?",
        rows=[{"year": 2024, "pct_change": 20.0}],
        result={"columns": ["year", "pct_change"]},
        sql="SELECT year, pct_change FROM yearly_sales",
    )
    assert "unsupported_causal_claim" in report.issues
    assert "unsupported_recommendation" in report.issues
    assert "marketing campaign" not in report.sanitized_answer.lower()
    assert "double ad spend" not in report.sanitized_answer.lower()
    assert "do not establish" in report.sanitized_answer.lower()


def test_grounded_explanation_using_returned_columns_is_preserved():
    report = validate_answer_claims(
        answer="Gurugram leads total_sale_value because Gurugram has 36,005 cleared receipts.",
        description="Gurugram leads in both total_sale_value and cleared receipts.",
        question="Compare cities",
        rows=[
            {"city_name": "Gurugram", "total_sale_value": 313617378600, "cleared_receipts": 36005},
            {"city_name": "Mumbai", "total_sale_value": 101465053000, "cleared_receipts": 12000},
        ],
        result={"columns": ["city_name", "total_sale_value", "cleared_receipts"]},
        sql="SELECT city_name, total_sale_value, cleared_receipts FROM city_summary",
    )
    assert "unsupported_causal_claim" not in report.issues
    assert report.ranking_ok is True


def test_truncated_sample_superlative_qualified_and_disclosed():
    report = validate_answer_claims(
        answer="Project Alpha is the highest across the entire dataset at ₹50 crore.",
        description="Complete ranking across all records.",
        question="Show project sales",
        rows=[
            {"project_name": "Project Alpha", "sales": 500000000},
            {"project_name": "Project Beta", "sales": 300000000},
        ],
        result={"columns": ["project_name", "sales"], "truncated": True, "total_row_count": 5000},
        is_sampled=True,
        total_rows=5000,
        sampled_rows=2,
    )
    assert "missing_sample_disclosure" in report.issues
    assert "entire dataset" not in report.sanitized_answer.lower()
    assert "2 of 5,000" in report.sanitized_description
    assert report.extra_limitations


def test_null_scalar_never_reported_as_zero_and_empty_never_fabricated():
    null_report = validate_answer_claims(
        answer="The average discount is ₹0.",
        description="Discount is 0.",
        question="What is the average discount?",
        rows=[{"avg_discount": None}],
        result={"columns": ["avg_discount"]},
    )
    assert "null_as_zero_misrepresentation" in null_report.issues
    assert "null" in null_report.sanitized_answer.lower()
    assert "₹0" not in null_report.sanitized_answer

    empty_report = validate_answer_claims(
        answer="Sales in 2035 totaled ₹45 crore.",
        description="Sales were ₹45 crore.",
        question="What were sales in 2035?",
        rows=[],
        result={"columns": ["sales"]},
    )
    assert "empty_result_fabrication" in empty_report.issues
    assert empty_report.hard_fallback is True


def test_chart_answer_contradiction_detected():
    report = validate_answer_claims(
        answer="Total sales is ₹50 crore.",
        description="Single scalar row.",
        question="Total sales?",
        rows=[{"sales": 500000000}],
        result={"columns": ["sales"]},
        visualization={"recommended": True, "chart_type": "bar", "category_field": "missing_col", "value_field": "sales"},
    )
    assert report.chart_consistent is False
    assert "chart_answer_contradiction" in report.issues


@pytest.mark.parametrize("exc", [
    ModelGatewayError("invalid_request", provider="qwen", model="qwen3.5:27b", category="invalid_request"),
    ModelGatewayError("truncated", provider="qwen", model="qwen3.5:27b", category="truncated_response"),
    RuntimeError("connection reset"),
])
def test_qwen_failure_modes_fall_back_safely_without_fabrication(exc):
    interp = ResultInterpreter(_StubQwen(exc=exc))
    ans, _desc, viz, lim = interp.interpret(
        "What is total sale value for The Aurelian?",
        SQLQuery(sql="SELECT project_name, total_sale_value FROM proj", parameters=[], database_id="syn"),
        {"columns": ["project_name", "total_sale_value"], "rows": [{"project_name": "The Aurelian", "total_sale_value": 104653593600}], "row_count": 1},
    )
    assert "the aurelian" in ans.lower()
    assert "10,465.36" in ans
    assert viz is None
    assert lim


def test_followup_context_strips_unverified_prose_and_detects_user_correction():
    history = [
        {"role": "user", "content": "What are top 5 projects by sales?"},
        {
            "role": "assistant",
            "content": "The Aurelian led because of a viral marketing campaign.",
            "result": {
                "sql": "SELECT TOP 5 project_name, SUM(total_sale_value) FROM booking GROUP BY project_name",
                "columns": ["project_name", "total_sale_value"],
                "analysis_context": {
                    "question": "What are top 5 projects by sales?",
                    "sql": "SELECT TOP 5 project_name, SUM(total_sale_value) FROM booking GROUP BY project_name",
                    "answer": "The Aurelian led because of a viral marketing campaign.",
                    "description": "Speculative description",
                    "previous": {"old": "chain"},
                    "execution_status": "success",
                },
            },
        },
    ]
    ctx = _active_analysis_context("Now show only the top 3 for 2024.", history)
    assert "answer" not in ctx
    assert "description" not in ctx
    assert "previous" not in ctx
    assert "viral marketing" not in json.dumps(ctx).lower()

    ctx_corr = _active_analysis_context("Actually, include bounced receipts instead.", history)
    assert ctx_corr.get("correction_detected") is True
    assert "answer" not in ctx_corr
