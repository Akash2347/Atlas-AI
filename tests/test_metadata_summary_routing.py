"""No live model or user data required for schema-summary regression tests."""
import pytest

from agent.metadata_summary import summarize_connected_sources


SCHEMA = {
    "sql": {"databases": {"db_id": {
        "label": "Example DB", "dialect": "sqlite",
        "tables": {"unusual entries": {"columns": {
            "Original Label": {"type": "text"},
            "Metric X": {"type": "integer"},
        }}},
        "relationships": [],
    }}},
    "excel": {"uploaded_file::Sheet1": {
        "columns": {"Sheet Column": "float64"},
    }},
}


def test_metadata_summary_uses_live_schema_only():
    result = summarize_connected_sources(SCHEMA)
    assert "Example DB" in result
    assert "unusual entries" in result
    assert "Original Label (text)" in result
    assert "uploaded_file::Sheet1" in result
    assert "Sheet Column (float64)" in result
    assert "Verified relationships: 0" in result


def test_empty_metadata_summary():
    assert "No data sources" in summarize_connected_sources({"sql": {"databases": {}}, "excel": {}})


def test_metadata_summary_has_bounded_output():
    result = summarize_connected_sources(SCHEMA, max_chars=95)
    assert len(result) < 200
    assert "schema explorer" in result


def test_summary_question_routes_without_model():
    pytest.importorskip("sqlglot")
    from agent.planner import QueryPlanner
    from agent.schemas import MetadataQuery

    planner = QueryPlanner.__new__(QueryPlanner)
    class ModelMustNotRun:
        def __getattr__(self, name):
            raise AssertionError("A metadata summary must not call an LLM")
    planner.llm = ModelMustNotRun()
    result = planner.create_plan(
        "Summarize the structure of my current data sources", SCHEMA,
        selected_source=None,
    )
    assert isinstance(result, MetadataQuery)
    assert result.operation == "summarize_sources"


def test_count_only_not_substituted_for_showing_rows():
    pytest.importorskip("sqlglot")
    from security.question_coverage import validate_question_coverage
    schema = {"tables": {"unusual entries": {"columns": {
        "Original Label": {"type": "text"}
    }}}}
    with pytest.raises(ValueError, match="row count"):
        validate_question_coverage(
            "Show me records in unusual entries",
            'SELECT COUNT(*) AS row_count FROM `unusual entries`',
            [], schema,
        )
    validate_question_coverage(
        "How many records in unusual entries?",
        'SELECT COUNT(*) AS row_count FROM `unusual entries`',
        [], schema,
    )
