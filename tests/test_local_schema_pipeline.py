"""Offline tests for the single schema-understanding stage; no Ollama server."""
import json

from agent.schema_understanding import (
    sanitized_schema_metadata,
    SchemaUnderstanding,
    verify_schema_hints,
)


def source():
    return {
        "database_name": "private", "password": "DO_NOT_SHARE",
        "tables": {
            "constellation": {"columns": {
                "opaque_measure": {"type": "decimal(12,2)", "sample_values": ["SECRETDATA"],
                                   "default": "TOP_SECRET"},
                "opaque_status": {"type": "enum('SENSITIVE')", "nullable": False},
            }}},
        "relationships": [], "sample_rows": [{"sensitive": "SECRETDATA"}],
    }


class FakeOllama:
    def __init__(self):
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        request = json.loads(kwargs["messages"][1]["content"])
        result = {"tables": {table: {"columns": {col: "possible measure or label"
            for col in meta["columns"]}} for table, meta in request["tables"].items()}}
        result["tables"]["not_a_table"] = {"columns": {"fake": "something"}}
        return {"message": {"content": json.dumps(result)}}


def test_sanitization_is_allowlist_only():
    serialized = json.dumps(sanitized_schema_metadata(source()))
    for disallowed in ["SECRETDATA", "SENSITIVE", "TOP_SECRET", "DO_NOT_SHARE", "password", "sample_rows"]:
        assert disallowed not in serialized
    assert '"type": "enum"' in serialized


def test_one_schema_model_used_and_result_cached(tmp_path):
    fake = FakeOllama()
    path = tmp_path / "cache.json"
    analyzer = SchemaUnderstanding(model="qwen2.5-coder:7b", ollama_client=fake, cache_path=path)
    first = analyzer.understand(source())
    assert analyzer.last_status == "understood"
    assert len(fake.calls) == 1
    assert fake.calls[0]["model"] == "qwen2.5-coder:7b"
    assert fake.calls[0]["keep_alive"] == "0"
    assert "not_a_table" not in first["tables"]
    assert "SECRETDATA" not in json.dumps(fake.calls)
    assert analyzer.understand(source()) == first
    assert len(fake.calls) == 1
    assert analyzer.last_status == "cache_hit"
    assert path.exists()


def test_cache_invalidated_on_actual_column_or_model_change(tmp_path):
    fake = FakeOllama()
    path = tmp_path / "cache.json"
    analyzer = SchemaUnderstanding(model="coder_a", ollama_client=fake, cache_path=path)
    db = source()
    analyzer.understand(db)
    db["tables"]["constellation"]["columns"]["added_column"] = {"type": "int"}
    analyzer.understand(db)
    assert len(fake.calls) == 2
    second = SchemaUnderstanding(model="coder_b", ollama_client=fake, cache_path=path)
    second.understand(db)
    assert len(fake.calls) == 3


def test_model_cannot_invent_columns_or_keys():
    safe = sanitized_schema_metadata(source())
    proposed = {"tables": {"constellation": {"columns": {
        "opaque_measure": "possibly decimal measure",
        "unknown": "invented",
    }}, "made_up": {"columns": {"id": "key"}}}}
    assert verify_schema_hints(proposed, safe) == {"tables": {"constellation": {"columns": {
        "opaque_measure": "possibly decimal measure"}}}}


def test_disabled_does_not_call_model(tmp_path):
    fake = FakeOllama()
    analyzer = SchemaUnderstanding(enabled=False, ollama_client=fake, cache_path=tmp_path / "cache.json")
    assert analyzer.understand(source()) == {"tables": {}}
    assert analyzer.last_status == "disabled"
    assert fake.calls == []


def test_unavailable_model_preserves_physical_schema(tmp_path):
    class BrokenOllama:
        def chat(self, **_):
            raise OSError("Ollama not responding")
    analyzer = SchemaUnderstanding(ollama_client=BrokenOllama(), cache_path=tmp_path / "cache.json")
    assert analyzer.understand(source()) == {"tables": {}}
    assert analyzer.last_status == "unavailable"
