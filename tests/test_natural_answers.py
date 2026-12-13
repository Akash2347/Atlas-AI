"""Natural-language answers require no real Ollama or SQL Server."""
from web_api.formatters import format_answer, needs_local_explanation


def test_scalar_summary_uses_actual_value_and_alias():
    calls = []
    def forbidden(*args):
        calls.append(args)
        raise AssertionError("Simple totals must not invoke a model")
    result = {"rows": [{"Total_Revenue": 1254800.0}], "row_count": 1}
    answer = format_answer(result, "What is total revenue?", forbidden)
    assert "total Revenue" in answer or "Total Revenue" in answer or "total revenue" in answer
    assert "₹12.55 lakh" in answer
    assert not calls


def test_negative_profit_is_a_grounded_loss_without_internal_source_id():
    result = {"rows": [{"source_id": 7, "Profit": -524514100,
                         "Total Sales Value": 16002205900, "Total Estimated Cost": 16526720000}], "row_count": 1}
    answer = format_answer(result, "how much profit did we made from Casa marina villas")
    assert answer == ("Casa Marina Villas recorded an estimated loss of ₹52.45 crore. "
                      "Its estimated costs exceeded its total sales value by this amount.")
    assert "source_id" not in answer and "7" not in answer


def test_positive_profit_is_formatted_as_profit_without_inventing_currency():
    answer = format_answer(
        {"rows": [{"source_id": 7, "Profit": 524514100}], "row_count": 1},
        "How much profit did we make from Casa Marina Villas?",
    )
    assert "Casa Marina Villas recorded a profit of ₹52.45 crore." == answer
    assert "$" not in answer and "USD" not in answer and "source_id" not in answer


def test_direct_answer_uses_visible_entity_and_hides_internal_id_aliases():
    answer = format_answer(
        {"rows": [{"source_id": 7, "Project Name": "North Ridge", "Total_Revenue": 1254800}], "row_count": 1},
        "What is the total revenue for North Ridge?",
    )
    assert "North Ridge" in answer and "₹12.55 lakh" in answer
    assert "source_id" not in answer and "7" not in answer


def test_group_ranking_is_numeric_not_first_row():
    result = {"rows": [{"Region": "West", "Orders": 20}, {"Region": "East", "Orders": 120}]}
    answer = format_answer(result, "Which region has the highest order count?")
    assert "East" in answer and "120" in answer and "highest" in answer


def test_dataset_independent_names():
    result = {"rows": [{"Warehouse": "Warehouse A", "Total_Units": 82}]}
    assert "Warehouse A" in format_answer(result, "Units in each warehouse?")
    assert "82" in format_answer(result, "Units in each warehouse?")


def test_analytical_uses_local_explainer_only_when_needed():
    result = {"rows": [{"Period": "Jan", "Amount": 10}, {"Period": "Feb", "Amount": 20},
                       {"Period": "Mar", "Amount": 35}]}
    calls = []
    def explain(system, user):
        calls.append((system, user))
        return "Amounts increased from 10 to 35 across Jan to Mar."
    assert needs_local_explanation("Explain the trend in amounts", result)
    assert "increased" in format_answer(result, "Explain the trend in amounts", explain)
    assert len(calls) == 1
    assert not needs_local_explanation("What are the amounts?", result)


def test_analytical_rejects_unverified_numbers_and_falls_back():
    result = {"rows": [{"Period": "Jan", "Amount": 10}, {"Period": "Feb", "Amount": 20},
                       {"Period": "Mar", "Amount": 35}]}
    answer = format_answer(result, "Explain the trend", lambda *_: "Revenue grew 9,999%.")
    assert "9,999" not in answer
    assert "35" in answer


def test_truncated_result_never_misrepresents_full_data():
    result = {"rows": [{"Region": "West", "Revenue": 10}, {"Region": "East", "Revenue": 20}],
              "truncated": True, "row_count": 500}
    answer = format_answer(result, "Highest revenue?")
    assert "displayed rows" in answer


def test_empty_rows_no_invented_total():
    assert "No matching data" in format_answer({"rows": []}, "What was the revenue?")


def test_paginated_grouped_results_have_an_analytical_fallback():
    result = {
        "rows": [{"Project": "A", "Month": 1, "Bookings": 4}],
        "total_row_count": 636,
        "pagination": {"total_rows": 636},
        "profile": {
            "columns": {"Bookings": {"min": 1, "max": 12, "null_count": 0}},
            "groups": {"Project": [
                {"value": "A", "count": 3, "sums": {"Bookings": 20}},
                {"value": "B", "count": 3, "sums": {"Bookings": 35}},
            ]},
            "profiled_rows": 636,
            "complete": True,
        },
    }
    answer = format_answer(result, "Group bookings by month for each project")
    assert "636" in answer and "grouped by" in answer and "B" in answer and "35" in answer


def test_magnolia_crest_profit_regression_and_multi_column_focus():
    result = {
        "rows": [{
            "Project Name": "Magnolia Crest",
            "Total Sales Value": 50910166100.0,
            "Total Estimated Cost": 39602734080.0,
            "Profit": 11307432020.0,
        }],
        "row_count": 1,
    }
    answer = format_answer(result, "How much profit did we make from Magnolia Crest?")
    assert "Magnolia Crest" in answer
    assert "profit" in answer.casefold()
    assert "₹1,130.74 crore" in answer
    assert "11307432020" not in answer and "INR" not in answer
    # Underlying raw values remain untouched
    assert result["rows"][0]["Profit"] == 11307432020.0
    assert result["rows"][0]["Total Sales Value"] == 50910166100.0
    assert result["rows"][0]["Total Estimated Cost"] == 39602734080.0


def test_indian_number_compression_lakh_and_crore_magnitudes():
    cases = [
        (125000, "₹1.25 lakh"),
        (4500000, "₹45 lakh"),
        (12500000, "₹1.25 crore"),
        (11307432020, "₹1,130.74 crore"),
        (9999500, "₹1 crore"),
    ]
    for raw_val, expected_display in cases:
        answer = format_answer({"rows": [{"Revenue": raw_val}]}, "What was the total revenue?")
        assert expected_display in answer
        assert ".0 " not in answer and ".00 " not in answer


def test_revenue_cost_loss_and_zero_profit_break_even_sentences():
    rev = format_answer({"rows": [{"total_revenue": 457500000}]}, "What was the total revenue?")
    assert "total revenue" in rev.casefold() and "was" in rev.casefold() and "₹45.75 crore" in rev

    cost = format_answer({"rows": [{"total": 3240000}]}, "How much did we spend?")
    assert "total expenditure" in cost.casefold() and "was" in cost.casefold() and "₹32.4 lakh" in cost

    loss_col = format_answer({"rows": [{"Loss": 4525000}]}, "How much loss did this project make?")
    assert "The project incurred a loss of ₹45.25 lakh." == loss_col

    neg_profit = format_answer({"rows": [{"Profit": -4525000}]}, "How much loss did this project make?")
    assert "The project incurred a loss of ₹45.25 lakh." == neg_profit

    zero_profit = format_answer({"rows": [{"Profit": 0}]}, "How much profit did this project make?")
    assert zero_profit == "The project broke even, with no profit or loss."

    zero_entity = format_answer(
        {"rows": [{"Project Name": "Magnolia Crest", "Profit": 0.0}]},
        "How much profit did we make from Magnolia Crest?",
    )
    assert zero_entity == "Magnolia Crest broke even, with no profit or loss."


def test_other_currencies_and_unknown_currency_provenance():
    usd_explicit = {
        "rows": [{"Project": "Apex Tower", "Profit": 12500000}],
        "column_semantics": {"Profit": {"type": "currency", "currency": "USD"}},
    }
    ans_usd = format_answer(usd_explicit, "How much profit did we make from Apex Tower?")
    assert "$12.5 million" in ans_usd and "₹" not in ans_usd and "INR" not in ans_usd and "crore" not in ans_usd

    eur_row_col = {
        "rows": [{"Project": "Euro Park", "Revenue": 4500000, "Currency": "EUR"}],
    }
    ans_eur = format_answer(eur_row_col, "What was the revenue for Euro Park?")
    assert "€4.5 million" in ans_eur and "₹" not in ans_eur and "lakh" not in ans_eur

    unknown_sem = {
        "rows": [{"Project": "Global Site", "Profit": 11307432020}],
        "column_semantics": {"Profit": {"type": "currency"}},
    }
    ans_unknown = format_answer(unknown_sem, "How much profit did we make from Global Site?")
    assert "1,130.74 crore" in ans_unknown
    assert "₹" not in ans_unknown and "$" not in ans_unknown and "INR" not in ans_unknown

    unknown_explicit_none = {
        "rows": [{"Project": "Global Site", "Profit": 125000}],
        "column_semantics": {"Profit": {"type": "currency", "currency": None}},
    }
    ans_none = format_answer(unknown_explicit_none, "How much profit did we make from Global Site?")
    assert "1.25 lakh" in ans_none
    assert "₹" not in ans_none and "INR" not in ans_none


def test_decimals_whole_numbers_nulls_and_extreme_magnitudes():
    whole_small = format_answer({"rows": [{"Profit": 45000.0}]}, "How much profit did we make?")
    assert "₹45,000" in whole_small and ".0" not in whole_small

    dec_small = format_answer({"rows": [{"Profit": 1234.5}]}, "How much profit did we make?")
    assert "₹1,234.5" in dec_small

    tiny_val = format_answer({"rows": [{"Rate_Amount": 0.0045}]}, "What is the rate amount?")
    assert "0.0045" in tiny_val

    huge_val = format_answer({"rows": [{"Revenue": 5000000000000}]}, "What was the total revenue?")
    assert "₹5,00,000 crore" in huge_val

    null_single = format_answer(
        {"rows": [{"Project Name": "Magnolia Crest", "Profit": None}]},
        "How much profit did we make from Magnolia Crest?",
    )
    assert "No profit data is available" in null_single and "Magnolia Crest" in null_single

    null_group = format_answer(
        {"rows": [{"Project": "Alpha", "Profit": None}, {"Project": "Beta", "Profit": 12500000}]},
        "Which project had the highest profit?",
    )
    assert "Beta" in null_group and "₹1.25 crore" in null_group


def test_non_monetary_types_are_never_compressed_as_money():
    count_ans = format_answer({"rows": [{"Order_Count": 125000}]}, "What is the total order count?")
    assert "1,25,000" in count_ans
    assert "₹" not in count_ans and "lakh" not in count_ans

    pct_ans = format_answer({"rows": [{"Profit_Margin_Percent": 24.5}]}, "What is the profit margin percent?")
    assert "24.5%" in pct_ans
    assert "₹" not in pct_ans and "lakh" not in pct_ans

    ratio_ans = format_answer({"rows": [{"Quick_Ratio": 1.75}]}, "What is the quick ratio?")
    assert "1.75:1" in ratio_ans and "₹" not in ratio_ans

    id_ans = format_answer({"rows": [{"Project_ID": 125000}]}, "What is the project ID?")
    assert "125000" in id_ans and "₹" not in id_ans and "lakh" not in id_ans and "," not in id_ans


def test_multiple_entities_and_multiple_questions_in_one_request():
    multi_metric_row = {
        "rows": [{
            "Project Name": "Magnolia Crest",
            "Total Sales Value": 50910166100.0,
            "Total Estimated Cost": 39602734080.0,
            "Profit": 11307432020.0,
        }],
    }
    both_ans = format_answer(
        multi_metric_row,
        "What was the total sales value and how much profit did we make from Magnolia Crest?",
    )
    assert "Magnolia Crest" in both_ans
    assert "₹5,091.02 crore" in both_ans
    assert "₹1,130.74 crore" in both_ans

    multi_rows = {
        "rows": [
            {"Project Name": "Magnolia Crest", "Profit": 11307432020.0},
            {"Project Name": "Casa Marina Villas", "Profit": 524514100.0},
        ],
    }
    high_low_ans = format_answer(
        multi_rows,
        "Which project had the highest profit and which had the lowest profit?",
    )
    assert "Magnolia Crest" in high_low_ans and "₹1,130.74 crore" in high_low_ans
    assert "Casa Marina Villas" in high_low_ans and "₹52.45 crore" in high_low_ans
    assert "highest" in high_low_ans and "lowest" in high_low_ans


def test_the_aurelian_multi_metric_count_revenue_and_profit_regression():
    result = {
        "sql": 'SELECT "Project Name", COUNT(*) AS "number of sales", SUM(revenue) AS "total revenue", SUM(profit) AS profit FROM sales WHERE "Project Name" = :p0',
        "rows": [{
            "Project Name": "The Aurelian",
            "number of sales": 188,
            "total revenue": 103671606500,
            "profit": 33086910500,
        }],
        "row_count": 1,
    }
    question = "Now tell me how much profit, number of sales and revenue is made from The Aurelian?"
    answer = format_answer(result, question)
    assert answer == (
        "The Aurelian recorded 188 sales, generating total revenue of ₹10,367.16 crore and a profit of ₹3,308.69 crore."
    )
    assert "₹188" not in answer


def test_dynamic_semantic_classification_across_counts_margins_ratios_per_unit_and_unknowns():
    from web_api.formatters import column_semantics, field_semantics_summary

    result = {
        "sql": (
            "SELECT project_id, COUNT(sale_id) AS sales_count, SUM(units) AS units_sold, "
            "SUM(revenue) / COUNT(DISTINCT customer_id) AS revenue_per_customer, "
            "AVG(order_value) AS average_order_value, AVG(order_count) AS average_number_of_orders, "
            "profit_margin, growth_rate, conversion_ratio, custom_measurement "
            "FROM analytics_summary"
        ),
        "rows": [{
            "project_id": 188,
            "sales_count": 188,
            "units_sold": 4500,
            "revenue_per_customer": 250000,
            "average_order_value": 250000,
            "average_number_of_orders": 188,
            "profit_margin": 25.5,
            "growth_rate": 14.2,
            "conversion_ratio": 1.8,
            "custom_measurement": 188,
        }],
        "source_schema": {
            "tables": {
                "analytics_summary": {
                    "columns": {
                        "project_id": {"type": "INTEGER", "primary_key": True},
                        "sale_id": {"type": "INTEGER"},
                        "units": {"type": "INTEGER"},
                        "revenue": {"type": "DECIMAL"},
                        "customer_id": {"type": "INTEGER"},
                        "order_value": {"type": "DECIMAL"},
                        "order_count": {"type": "INTEGER"},
                        "profit_margin": {"type": "DECIMAL"},
                        "growth_rate": {"type": "DECIMAL"},
                        "conversion_ratio": {"type": "DECIMAL"},
                        "custom_measurement": {"type": "DECIMAL"},
                    }
                }
            }
        },
    }
    sem = column_semantics(result, "Summarize metrics")
    assert sem["project_id"]["type"] == "identifier"
    assert sem["sales_count"]["type"] == "count"
    assert sem["units_sold"]["type"] == "count"
    assert sem["revenue_per_customer"]["type"] == "currency"
    assert sem["average_order_value"]["type"] == "currency"
    assert sem["average_number_of_orders"]["type"] == "count"
    assert sem["profit_margin"]["type"] == "percentage"
    assert sem["growth_rate"]["type"] == "percentage"
    assert sem["conversion_ratio"]["type"] == "ratio"
    assert sem["custom_measurement"]["type"] == "unknown"

    summary = {item["field"]: item for item in field_semantics_summary(result, "Summarize metrics")}
    assert summary["sales_count"]["is_monetary"] is False
    assert summary["sales_count"]["formatted_value"] == "188"
    assert summary["units_sold"]["formatted_value"] == "4,500"
    assert summary["revenue_per_customer"]["is_monetary"] is True
    assert summary["revenue_per_customer"]["formatted_value"] == "₹2.5 lakh"
    assert summary["average_order_value"]["formatted_value"] == "₹2.5 lakh"
    assert summary["average_number_of_orders"]["is_monetary"] is False
    assert summary["average_number_of_orders"]["formatted_value"] == "188"
    assert summary["profit_margin"]["is_monetary"] is False
    assert summary["profit_margin"]["formatted_value"] == "25.5%"
    assert summary["project_id"]["is_monetary"] is False
    assert summary["project_id"]["formatted_value"] == "188"
    assert summary["custom_measurement"]["is_monetary"] is False
    assert summary["custom_measurement"]["formatted_value"] == "188"


def test_followup_question_retains_semantic_classifications():
    from web_api.currency import presentation_context

    history = [
        {"role": "user", "content": "How much profit, number of sales and revenue did we make from Magnolia Crest?"},
        {"role": "assistant", "content": "Magnolia Crest recorded 95 sales, generating total revenue of ₹5,091.02 crore and a profit of ₹1,130.74 crore."},
    ]
    followup_result = {
        "rows": [{
            "Project Name": "The Aurelian",
            "number of sales": 188,
            "total revenue": 103671606500,
            "profit": 33086910500,
        }],
    }
    ctx, limits = presentation_context(followup_result, "And from The Aurelian?", history=history)
    assert not limits
    assert ctx["column_semantics"]["number of sales"]["type"] == "count"
    assert "number of sales" not in ctx["conversions"]
    assert ctx["column_semantics"]["total revenue"]["type"] == "currency"
    assert ctx["column_semantics"]["profit"]["type"] == "currency"
    answer = format_answer(followup_result, "And from The Aurelian?")
    assert answer == (
        "The Aurelian recorded 188 sales, generating total revenue of ₹10,367.16 crore and a profit of ₹3,308.69 crore."
    )
