import json
import pytest

from agent.gemini_qwen_pipeline import QwenClient
from agent.gemini_qwen_pipeline import ResultInterpreter
from agent.schemas import SQLQuery
from agent.runtime.execution_budget import ExecutionBudget, active_budget


def test_qwen_interpretation_uses_bounded_json_output_and_records_substages(monkeypatch):
    seen = {}

    def fake_post(url, payload, headers, timeout, **kwargs):
        seen.update(payload)
        return {
            "message": {"content": json.dumps({"answer": "ok", "description": "One row.", "visualization": {}})},
            "prompt_eval_count": 40,
            "eval_count": 12,
            "load_duration": 1_000_000,
            "prompt_eval_duration": 2_000_000,
            "eval_duration": 3_000_000,
        }

    monkeypatch.setattr("agent.gemini_qwen_pipeline._post_json", fake_post)
    budget = ExecutionBudget()
    token = active_budget.set(budget)
    try:
        response = QwenClient(host="http://qwen.test", model="qwen-test").generate_json("system", "user")
    finally:
        active_budget.reset(token)

    assert response["answer"] == "ok"
    assert seen["options"]["num_predict"] > 0
    assert seen["options"]["num_ctx"] > 0
    assert {"qwen_token_estimation", "qwen_provider_request", "qwen_response_parsing"} <= budget.sub_stages.keys()
    assert budget.provider_calls == 1


def test_invalid_description_marks_qwen_validation_partial():
    class InvalidDescription:
        def generate_json(self, system, user):
            return {"answer": "1", "description": "```not grounded```", "visualization": {}}

    budget = ExecutionBudget()
    token = active_budget.set(budget)
    try:
        ResultInterpreter(InvalidDescription()).interpret(
            "Show values", SQLQuery(database_id="source", sql="SELECT value FROM records"),
            {"columns": ["value"], "rows": [{"value": 1}]},
        )
    finally:
        active_budget.reset(token)
    assert budget.sub_stage_statuses["qwen_validation"] == "PARTIAL"


def test_qwen_normalises_json_fences_parts_and_plain_text():
    client = QwenClient(host="http://qwen.test", model="qwen-test")
    assert client._normalise_response('```json\n{"answer":"ok"}\n```')["answer"] == "ok"
    assert client._normalise_response("A verified plain-text answer.")["answer"] == "A verified plain-text answer."
    assert client._content({"message": {"content": [{"text": '{"answer":"nested"}'}]}})[0] == '{"answer":"nested"}'
    assert client._content({"message": {"content": ""}, "output_text": '{"answer":"later"}'})[0] == '{"answer":"later"}'


def test_qwen_rejects_empty_malformed_and_truncated_responses(monkeypatch):
    client = QwenClient(host="http://qwen.test", model="qwen-test")
    with pytest.raises(Exception) as malformed:
        client._normalise_response("{not json")
    assert malformed.value.category == "malformed_response"
    monkeypatch.setattr("agent.gemini_qwen_pipeline._post_json", lambda *args, **kwargs: {
        "message": {"content": ""}, "done_reason": "length"})
    with pytest.raises(Exception) as truncated:
        client.generate_json("system", "user")
    assert truncated.value.category == "truncated_response"


def test_numeric_grounding_normalises_scales_rounding_percentages_and_currency_provenance():
    rows = [{"profit": 11307432020, "ratio": 0.5, "loss": -100, "zero": 0}]
    grounded = ResultInterpreter._grounded
    assert grounded("11,307,432,020", "", rows)
    assert grounded("1,130.743202 crore", "", rows)
    assert grounded("1,130.74 crore", "", rows)
    assert grounded("50%", "", rows)
    assert grounded("-100 and 0", "", rows)
    assert not grounded("999 crore", "", rows)
    assert not grounded("21", "", [{"left": 10, "right": 11}])
    known = {"column_semantics": {"profit": {"type": "currency", "currency": "INR"}}}
    unknown = {"column_semantics": {"profit": {"type": "currency"}}}
    mixed = {"column_semantics": {"profit": {"type": "currency", "currency": "INR"},
                                  "other": {"type": "currency"}}}
    assert ResultInterpreter._currency_status(mixed) == "known=INR;unknown=true"
    mixed_usd = {"column_semantics": {"profit": {"type": "currency", "currency": "USD"},
                                       "cost": {"type": "currency"}}}
    assert not grounded("$100", "", [{"profit": 100, "cost": 100}], mixed_usd)
    assert grounded("profit was $100", "", [{"profit": 100, "cost": 100}], mixed_usd)
    assert grounded("₹1,130.74 crore", "", rows, known)
    assert not grounded("₹1,130.74 crore", "", rows, unknown)


def test_qwen_receives_resolved_currency_context_and_validates_the_display_value():
    class Qwen:
        def generate_json(self, system, user):
            assert "never invent exchange rates or convert again" in system
            assert '"target_currency": "USD"' in user
            return {"answer": "Profit was $1,200.", "description": "The returned result contains the converted profit.", "visualization": {}}

    result = {"columns": ["profit"], "rows": [{"profit": 1200}],
              "column_semantics": {"profit": {"type": "currency", "currency": "USD"}}}
    answer, description, _, limitations = ResultInterpreter(Qwen()).interpret(
        "Show profit in USD", SQLQuery(database_id="source", sql="SELECT profit FROM records"), result,
        {"currency": {"default_currency": "INR", "target_currency": "USD", "conversions": {"profit": {"source_currency": "INR", "target_currency": "USD", "rate": "0.012", "timestamp": "2026-01-01", "provider": "fixture"}}}},
    )
    assert answer == "Profit was $1,200."
    assert description and not limitations


def test_validator_accepts_compressed_sentence_with_period_and_rejects_raw_numeric_inr_dump():
    rows = [{
        "Project Name": "Magnolia Crest",
        "Total Sales Value": 50910166100.0,
        "Total Estimated Cost": 39602734080.0,
        "Profit": 11307432020.0,
    }]
    result = {
        "columns": list(rows[0].keys()),
        "rows": rows,
        "column_semantics": {
            "Total Sales Value": {"type": "currency", "currency": "INR"},
            "Total Estimated Cost": {"type": "currency", "currency": "INR"},
            "Profit": {"type": "currency", "currency": "INR"},
        },
    }
    question = "How much profit did we make from Magnolia Crest?"

    # 1. Properly compressed sentence with trailing period is accepted
    valid_sentence = "Magnolia Crest generated a profit of ₹1,130.74 crore."
    assert ResultInterpreter._grounded(valid_sentence, question, rows, result)
    assert ResultInterpreter._answer_issues(valid_sentence, question, rows, result) == []

    # 2. Raw database float dump "11307432020.0 INR" is rejected and recovered
    assert ResultInterpreter._answer_issues("11307432020.0 INR", question, rows, result) != []
    assert ResultInterpreter._answer_issues("11307432020.0", question, rows, result) != []
    assert ResultInterpreter._answer_issues("Profit: 11307432020.0 INR", question, rows, result) != []
    assert ResultInterpreter._answer_issues("Magnolia Crest made 11307432020.0 INR.", question, rows, result) != []
    assert ResultInterpreter._answer_issues("Magnolia Crest generated a profit of ₹1,130.74 crore INR.", question, rows, result) == ["redundant_currency_code"]

    class RawDumpQwen:
        def generate_json(self, system, user):
            return {"answer": "11307432020.0 INR", "description": "The returned row reports profit for Magnolia Crest.", "visualization": {}}

    recovered, _, _, _ = ResultInterpreter(RawDumpQwen()).interpret(
        question, SQLQuery(database_id="source", sql="SELECT * FROM projects"), result,
    )
    assert "Magnolia Crest" in recovered
    assert "profit" in recovered.casefold()
    assert "₹1,130.74 crore" in recovered
    assert "11307432020" not in recovered and "INR" not in recovered


def test_validator_handles_break_even_zero_profit_and_sign_mismatch():
    zero_rows = [{"Project Name": "Magnolia Crest", "Profit": 0.0}]
    zero_result = {
        "columns": ["Project Name", "Profit"],
        "rows": zero_rows,
        "column_semantics": {"Profit": {"type": "currency", "currency": "INR"}},
    }
    q = "How much profit did we make from Magnolia Crest?"
    assert ResultInterpreter._answer_issues("Magnolia Crest broke even, with no profit or loss.", q, zero_rows, zero_result) == []

    loss_rows = [{"Project Name": "Casa Marina", "Profit": -4525000.0}]
    loss_result = {
        "columns": ["Project Name", "Profit"],
        "rows": loss_rows,
        "column_semantics": {"Profit": {"type": "currency", "currency": "INR"}},
    }
    q_loss = "How much profit did we make from Casa Marina?"
    # Calling a negative profit a "profit of ₹45.25 lakh" without "loss" must be rejected
    assert "profit_sign_mismatch" in ResultInterpreter._answer_issues(
        "Casa Marina generated a profit of ₹45.25 lakh.", q_loss, loss_rows, loss_result
    )
    assert ResultInterpreter._answer_issues(
        "Casa Marina incurred a loss of ₹45.25 lakh.", q_loss, loss_rows, loss_result
    ) == []


def test_qwen_receives_field_semantics_and_validator_rejects_currency_on_counts():
    rows = [{
        "Project Name": "The Aurelian",
        "number of sales": 188,
        "total revenue": 103671606500,
        "profit": 33086910500,
    }]
    result = {
        "columns": list(rows[0].keys()),
        "rows": rows,
        "sql": 'SELECT "Project Name", COUNT(*) AS "number of sales", SUM(revenue) AS "total revenue", SUM(profit) AS profit FROM projects',
    }
    question = "Now tell me how much profit, number of sales and revenue is made from The Aurelian?"

    # Attaching ₹ to the count value 188 must be rejected even though INR is valid for revenue and profit
    bad_answer = "The result for The Aurelian includes number of sales: ₹188; total revenue: ₹10,367.16 crore; profit: ₹3,308.69 crore."
    assert not ResultInterpreter._grounded(bad_answer, question, rows, result)
    assert ResultInterpreter._answer_issues(bad_answer, question, rows, result) == ["ungrounded_numeric_claim"]

    bad_prose_currency_count = "The Aurelian recorded ₹188 sales, generating total revenue of ₹10,367.16 crore and a profit of ₹3,308.69 crore."
    assert not ResultInterpreter._grounded(bad_prose_currency_count, question, rows, result)

    good_answer = "The Aurelian recorded 188 sales, generating total revenue of ₹10,367.16 crore and a profit of ₹3,308.69 crore."
    assert ResultInterpreter._grounded(good_answer, question, rows, result)
    assert ResultInterpreter._answer_issues(good_answer, question, rows, result) == []

    seen_prompts = []

    class MisformattedCountQwen:
        def generate_json(self, system, user):
            seen_prompts.append((system, json.loads(user)))
            return {"answer": bad_answer, "description": "Summary for The Aurelian.", "visualization": {}}

    recovered, _, _, _ = ResultInterpreter(MisformattedCountQwen()).interpret(
        question, SQLQuery(database_id="source", sql=result["sql"]), result,
    )
    assert recovered == good_answer
    assert "₹188" not in recovered
    assert len(seen_prompts) == 1
    sent_payload = seen_prompts[0][1]
    field_sem_by_name = {f["field"]: f for f in sent_prompts[0][1]["field_semantics"]} if False else {f["field"]: f for f in sent_payload["field_semantics"]}
    assert field_sem_by_name["number of sales"]["semantic_type"] == "count"
    assert field_sem_by_name["number of sales"]["is_monetary"] is False
    assert field_sem_by_name["number of sales"]["formatted_value"] == "188"
    assert field_sem_by_name["total revenue"]["is_monetary"] is True
    assert field_sem_by_name["profit"]["is_monetary"] is True
