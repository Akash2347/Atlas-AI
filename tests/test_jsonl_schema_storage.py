import json

from agent.schema_understanding import _read_cache, _write_cache
from web_api.formatters import public_result


def test_schema_cache_round_trips_one_table_per_jsonl_line_and_relationships(tmp_path):
    path = tmp_path / "schema.jsonl"
    entries = {"source-hash": {
        "source_id": "warehouse",
        "tables": {
            "orders": {"description": "orders", "columns": {"order_id": {"type": "INTEGER", "pk": True}},
                       "unique_constraints": [{"column_names": ["order_id"]}]},
            "customers": {"columns": {"customer_id": {"type": "INTEGER", "nullable": False}}},
        },
        "relationships": [{"from_table": "orders", "from_columns": ["customer_id"],
                            "to_table": "customers", "to_columns": ["customer_id"]}],
    }}

    _write_cache(path, entries)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert {json.loads(line)["table_name"] for line in lines} == {"orders", "customers"}
    loaded = _read_cache(path)["source-hash"]
    assert loaded["source_id"] == "warehouse"
    assert loaded["tables"]["orders"]["unique_constraints"][0]["column_names"] == ["order_id"]
    assert loaded["relationships"]


def test_public_result_hides_ordering_diagnostic_but_keeps_other_limitations():
    result = public_result({"rows": [], "limitations": [
        "A unique total ordering is not established; tied rows may vary.",
        "Comparison scope is limited to recorded periods.",
    ]})
    assert result["limitations"] == ["Comparison scope is limited to recorded periods."]


def test_public_result_hides_interpretation_diagnostic_but_keeps_answer_and_real_limitations():
    result = public_result({
        "rows": [{"value": 1}],
        "answer": "The value is 1.",
        "limitations": [
            "Additional interpretation was unavailable; the answer is based on the returned rows.",
            "The comparison covers recorded periods only.",
        ],
    })
    assert result["answer"] == "The value is 1."
    assert result["limitations"] == ["The comparison covers recorded periods only."]
