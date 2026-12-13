from __future__ import annotations

import json

import agent.gemini_qwen_pipeline as pipeline
from agent.gemini_qwen_pipeline import DynamicSchemaBuilder
from web_api.formatters import public_schema


class DescribingQwen:
    def __init__(self):
        self.calls = 0

    def generate_json(self, system, user):
        self.calls += 1
        assert "Each table hint contains only" in system
        return {"hints": {"tables": {
            "orders": {
                "description": "Each row is one customer order.",
            },
            "invented_table": {"description": "Must be ignored."},
        }}, "unresolved": []}


def _schema():
    return {"sql": {"databases": {"source": {
        "label": "Orders database", "dialect": "sqlite", "tables": {"orders": {
            "columns": {"order_id": {"type": "INTEGER"}, "total": {"type": "REAL"}},
        }}, "relationships": [],
    }}}, "excel": {}}


def test_qwen_descriptions_reach_the_public_schema_and_refresh(monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "schema-cache.json"))
    qwen = DescribingQwen()
    builder = DynamicSchemaBuilder(qwen)

    enriched = builder.build(_schema())
    hints = enriched["sql"]["databases"]["source"]["semantic_hints"]
    assert hints == {"tables": {"orders": {"description": "Each row is one customer order."}}}
    public = public_schema(enriched)
    table = public["sql"]["source"]["tables"]["orders"]
    assert table["description"] == "Each row is one customer order."
    assert "hint" not in table["columns"]["order_id"]
    assert "invented" not in str(public)

    assert DynamicSchemaBuilder(qwen).build(_schema())["sql"]["databases"]["source"]["semantic_hints"] == hints
    assert qwen.calls == 1

    refreshed = _schema()
    refreshed["sql"]["databases"]["source"]["tables"]["orders"]["columns"]["created_at"] = {"type": "TEXT"}
    builder.force_refresh = True
    builder._cache.clear()
    builder.build(refreshed)
    assert qwen.calls == 2


def test_v2_empty_cache_is_regenerated_and_not_reported_ready(monkeypatch, tmp_path):
    cache_path = tmp_path / "schema-cache.json"
    monkeypatch.setattr(pipeline, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(cache_path))
    schema = _schema()
    source = next(iter(pipeline._source_records(schema)))
    source_key = DynamicSchemaBuilder._source_key(source)
    fingerprint = pipeline.hashlib.sha256(pipeline.json.dumps(
        {key: value for key, value in source.items() if key not in {"source_id", "label"}},
        sort_keys=True, default=str,
    ).encode()).hexdigest()
    cache_path.write_text(pipeline.json.dumps({"dynamic_schema": {
        source_key: {"version": 2, "fingerprint": fingerprint, "metadata": source["tables"], "hints": {"tables": {}}},
    }}), encoding="utf-8")
    qwen = DescribingQwen()
    result = DynamicSchemaBuilder(qwen).build(schema)
    assert qwen.calls == 1
    assert result["qwen_schema"]["status"] == "ready"


def test_multi_table_schema_is_batched_and_partial_failure_keeps_other_hints(monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(tmp_path / "schema-cache.json"))

    class BatchingQwen:
        def __init__(self):
            self.requests = []
        def generate_json(self, _system, user):
            self.requests.append(user)
            if len(self.requests) == 2:
                raise TimeoutError("fixture timeout")
            source = json.loads(user)["sources"][0]
            return {"hints": {source["source_id"]: {"tables": {
                name: {"description": f"Description for {name}", "columns": {
                    column: f"Description for {column}" for column in table["columns"]
                }} for name, table in source["tables"].items()
            }}}}

    tables = {f"table_{index}": {"columns": {f"column_{column}": {"type": "TEXT"}
              for column in range(16)}} for index in range(30)}
    schema = {"sql": {"databases": {"multi": {
        "dialect": "sqlite", "tables": tables,
        "relationships": [{"from_table": "table_0", "to_table": "table_1"}],
    }}}, "excel": {}}
    qwen = BatchingQwen()
    builder = DynamicSchemaBuilder(qwen)
    result = builder.build(schema)
    hints = result["sql"]["databases"]["multi"]["semantic_hints"]["tables"]
    assert len(qwen.requests) > 2
    assert result["qwen_schema"]["status"] == "partial"
    assert 0 < len(hints) < len(tables)
    assert "batch 2/" in builder.last_errors["multi"]
    budget = int((pipeline.OLLAMA_INTERPRETATION_NUM_CTX - pipeline.OLLAMA_INTERPRETATION_MAX_TOKENS) * .70)
    assert all((len(request) + 3) // 4 <= budget + 300 for request in qwen.requests)
    assert all(table.get("description") for table in hints.values())


def test_public_schema_omits_unavailable_descriptions_without_fabricating_them():
    table = public_schema(_schema())["sql"]["source"]["tables"]["orders"]
    assert "description" not in table
    assert "hint" not in table["columns"]["order_id"]
