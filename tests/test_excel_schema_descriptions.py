"""Offline regression tests: Excel/CSV descriptions must reach the UI safely."""
import json

from agent.schema_understanding import SchemaUnderstanding
from web_api.formatters import public_schema


class FakeOllama:
    def __init__(self):
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        metadata = json.loads(kwargs["messages"][1]["content"])
        table, definition = next(iter(metadata["tables"].items()))
        columns = {name: "possible field" for name in definition["columns"]}
        columns["fabricated_column"] = "invented"
        return {"message": {"content": json.dumps({"tables": {
            table: {"columns": columns},
            "invented_table": {"columns": {"x": "invented"}},
        }})}}


def test_excel_columns_generate_hints_and_reach_public_schema(tmp_path):
    fake = FakeOllama()
    analyzer = SchemaUnderstanding(ollama_client=fake, cache_path=tmp_path / "cache.json")
    excel = {
        "source": "private-upload.xlsx::Sheet1",
        "columns": {"Net Sales": "float64", "Region": "object"},
        "sample_rows": [{"Net Sales": 123456789, "Region": "SECRET_REGION"}],
    }
    hints = analyzer.understand(excel)
    assert analyzer.last_status == "understood"
    assert hints == {"columns": {"Net Sales": "possible field", "Region": "possible field"}}
    assert len(fake.calls) == 1
    request_json = json.dumps(fake.calls)
    assert "SECRET_REGION" not in request_json
    assert "123456789" not in request_json
    assert "private-upload" not in request_json
    metadata = json.loads(fake.calls[0]["messages"][1]["content"])
    assert next(iter(metadata["tables"].values()))["columns"]["Net Sales"]["type"] == "float64"

    result = public_schema({"sql": {"databases": {}}, "excel": {
        "upload.xlsx::Sheet1": {**excel, "semantic_hints": hints}
    }})
    columns = result["excel"]["upload.xlsx::Sheet1"]["columns"]
    assert columns["Net Sales"] == {"type": "float64", "hint": "possible field"}
    assert columns["Region"] == {"type": "object", "hint": "possible field"}
    assert "sample_rows" not in json.dumps(result)

    assert analyzer.understand(excel) == hints
    assert analyzer.last_status == "cache_hit"
    assert len(fake.calls) == 1


def test_unavailable_spreadsheet_model_retains_column_types(tmp_path):
    class Broken:
        def chat(self, **kwargs):
            raise ConnectionError("Ollama offline")

    analyzer = SchemaUnderstanding(ollama_client=Broken(), cache_path=tmp_path / "cache.json")
    excel = {"columns": {"Qty": "int64"}, "sample_rows": [{"Qty": 3}]}
    hints = analyzer.understand(excel)
    assert hints == {"columns": {}}
    assert analyzer.last_status == "unavailable"
    result = public_schema({"sql": {"databases": {}}, "excel": {"file": {
        **excel, "semantic_hints": hints,
    }}})
    assert result["excel"]["file"]["columns"] == {"Qty": {"type": "int64"}}


def test_empty_spreadsheet_skips_ollama(tmp_path):
    fake = FakeOllama()
    analyzer = SchemaUnderstanding(ollama_client=fake, cache_path=tmp_path / "cache.json")
    assert analyzer.understand({"columns": {}}) == {"columns": {}}
    assert analyzer.last_status == "empty"
    assert not fake.calls
