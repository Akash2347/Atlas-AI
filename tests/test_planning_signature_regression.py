"""Regression coverage for the engine/extractor clarification contract."""
import json

import pytest
from test_atlas_v2 import (
    associated_model_json,
    connector,
    excel_schema,
    frame_sources,
    grouped,
    sql_schema,
)

from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.requirements import RequirementExtractor


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_engine_model_proposal_reaches_execution(backend, connector):
    class Provider:
        calls = 0
        def generate_analysis(self, system, request, grammar):
            self.calls += 1
            return associated_model_json(grouped(backend), request)

    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run(
        "analysis", sql_schema() if backend == "sql" else excel_schema(),
        {"synth": connector} if backend == "sql" else {},
        frame_sources() if backend == "excel" else {})
    assert provider.calls == 1
    assert result["verification"]["status"] == "VERIFIED", result
    assert result["rows"]
    assert metrics["execution_seconds"] > 0


def test_clarification_evidence_and_history_reach_model():
    captured = {}
    class Provider:
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)

    clarification = {"kind": "metric_definition", "targets": ["metric"],
                     "value": "Use the sum of reading"}
    history = [{"role": "user", "content": "Analyze observations"}]
    RequirementExtractor(Provider()).propose("analysis", sql_schema(), history,
                                             clarifications=[clarification])
    assert captured["clarifications"] == [clarification]
    assert captured["conversation"] == history


def test_invalid_clarification_is_rejected_before_model():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        RequirementExtractor(object()).propose("analysis", sql_schema(),
                                               clarifications=[{"kind": "invalid"}])


def test_invalid_column_lineage_remains_rejected():
    from agent.verification.plan_verifier import verify_plan
    candidate = grouped()
    candidate.nodes[-1].expressions[1].expression.args[0].name = "missing_column"
    report, _ = verify_plan(candidate, sql_schema())
    assert not report.verified
    assert any(d.constraint == "schema_reference" for d in report.failures)


def test_ambiguous_preview_returns_terminal_evidence_explanation():
    schema = {"sql": {"databases": {}}, "excel": {
        "Observations": {"columns": {"reading": {"type": "number"}}}}}
    _, result, metrics = ReasoningEngine(object()).run(
        "Show the last 10 records from Observations", schema, {}, {})
    assert result["verification"]["status"] == "UNRESOLVED" and not result.get("clarification")
    assert metrics["workflow_state"] == "UNRESOLVED" and "?" not in result["answer"]
    assert metrics["model_calls"] == 0
    assert metrics["execution_seconds"] == 0
