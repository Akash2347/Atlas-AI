"""Regression tests for analytical planning, grouping witnesses, context budgets, and environment permissions."""
import json

import pandas as pd
from test_atlas_v2 import associated_model_json, connector, grouped, plan, source, sql_schema

from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Requirement,
)
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.grouping import normalize_grouping
from agent.reasoning.requirements import RequirementExtractor
from agent.verification.plan_verifier import verify_plan
from metadata.schema_inspector import inspect_dataframe


def test_semantic_witness_for_transformed_and_computed_dimensions():
    """Requirement has no executable semantic witness is not raised for transformed dimension expressions."""
    p = plan([
        source(),
        Node(id="a", kind="aggregate", inputs=["s"],
             group_by=["clean_bucket"], grain=["clean_bucket"],
             expressions=[
                 N(name="clean_bucket", expression=E(kind="unary", op="lower", args=[col("s", "bucket")])),
                 N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))
             ])
    ], [("clean_bucket", "string"), ("total", "number")], grain=["clean_bucket"], unique=True)

    req = Requirement(id="req_dim", kind="dimension", text="Group by normalized bucket",
                      outputs=["clean_bucket"], evidence="bucket", source_clause_ids=["c0"])
    p.requirements.append(req)

    report, ctx = verify_plan(p, sql_schema())
    assert report.verified, [d.model_dump() for d in report.failures]
    assert not any(d.reason == "Requirement has no executable semantic witness" for d in report.failures)


def test_semantic_witness_for_empty_outputs_with_computed_dimension():
    """Dimension requirement without explicit outputs recognizes non-column grouping dimensions."""
    p = plan([
        source(),
        Node(id="a", kind="aggregate", inputs=["s"],
             group_by=["clean_bucket"], grain=["clean_bucket"],
             requirements=["req_dim"],
             expressions=[
                 N(name="clean_bucket", expression=E(kind="unary", op="lower", args=[col("s", "bucket")]),
                   requirements=["req_dim"]),
                 N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))
             ])
    ], [("clean_bucket", "string"), ("total", "number")], grain=["clean_bucket"], unique=True)

    req = Requirement(id="req_dim", kind="dimension", text="Group by normalized bucket",
                      outputs=[], evidence="bucket", source_clause_ids=["c0"])
    p.requirements.append(req)

    report, ctx = verify_plan(p, sql_schema())
    assert report.verified, [d.model_dump() for d in report.failures]


def test_nonaggregated_output_and_grain_established_from_declared_dimensions():
    """Nonaggregated output is absent from grouping and Declared grain is not established by output keys are repaired."""
    p = grouped()
    # Omit group_by while retaining declared grain and non-aggregate expression
    p.nodes[-1].group_by = []
    p.nodes[-1].grain = ["bucket"]

    # Before normalization, verify grouping fails with absent grouping and missing keys
    report_before, ctx_before = verify_plan(p, sql_schema())
    assert not report_before.verified
    reasons = {d.reason for d in report_before.failures}
    assert "Nonaggregated output is absent from grouping" in reasons
    assert "Declared grain is not established by output keys" in reasons

    # Normalize grouping
    normalize_grouping(p, ctx_before)

    # After normalization, group_by and grain are aligned and certified keys exist
    report_after, ctx_after = verify_plan(p, sql_schema())
    assert report_after.verified, [d.model_dump() for d in report_after.failures]
    assert p.nodes[-1].group_by == ["bucket"]
    assert p.nodes[-1].grain == ["bucket"]
    assert frozenset(["bucket"]) in ctx_after.shapes[p.nodes[-1].id].keys


def test_grouping_repair_never_invents_unrequested_dimensions():
    """Grouping repair never invents grouping dimensions for unrequested, undeclared non-aggregates."""
    p = grouped()
    # Add an unrequested non-aggregate that is neither in grain nor in contract
    p.nodes[-1].expressions.append(N(name="unrequested_col", expression=col("s", "parent_id")))
    p.nodes[-1].group_by = ["bucket"]
    p.nodes[-1].grain = ["bucket"]

    _, ctx = verify_plan(p, sql_schema())
    normalize_grouping(p, ctx)

    # unrequested_col is NOT invented into group_by
    assert "unrequested_col" not in p.nodes[-1].group_by
    report, _ = verify_plan(p, sql_schema())
    assert not report.verified
    assert any("Nonaggregated output is absent from grouping" in d.reason for d in report.failures)


def test_candidate_planning_context_budget_compacts_diagnostics_without_schema_truncation(monkeypatch):
    """ModelContextExceeded during candidate planning is averted by repair allowances and diagnostic compaction without truncating schema."""
    import agent.llm_provider as module
    import config

    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 4096)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    monkeypatch.setattr(config, "ATLAS_PLANNING_MAX_TOKENS", 3000)
    monkeypatch.setattr(config, "ATLAS_REPAIR_MAX_TOKENS", 1536)

    # Construct schema with tables
    schema = sql_schema()
    db = schema["sql"]["databases"]["synth"]
    for i in range(10):
        db["tables"][f"ExtraTable_{i}"] = {
            "columns": {f"col_{j}": {"type": "integer"} for j in range(15)}
        }

    # Construct a previous plan and diagnostics simulating candidate repair
    previous = grouped()
    from agent.verification.constraint_registry import Diagnostic, Status
    diagnostics = [
        Diagnostic(constraint="grain_consistency", node="a", status=Status.INVALID,
                   reason="Nonaggregated output is absent from grouping",
                   evidence=[f"Simulated evidence {k}" for k in range(5)])
    ]

    class MockProvider:
        compact_planning = False
        def __init__(self):
            self.requests = []
        def generate_analysis(self, prompt, request, grammar):
            self.requests.append(json.loads(request))
            return associated_model_json(previous, request)

    provider = MockProvider()
    extractor = RequirementExtractor(provider)
    # Populate prior repair failures
    extractor.repair_failures = [[{"reason": f"prior_failure_{m}"} for m in range(10)] for _ in range(3)]

    # Propose candidate repair - must NOT raise ModelContextExceeded
    candidate = extractor.propose("Analyze readings by bucket", schema, previous=previous, diagnostics=diagnostics)
    assert candidate is not None
    assert len(provider.requests) == 1
    req_payload = provider.requests[0]

    # Required schema tables and columns are not silently truncated
    assert "Observations" in req_payload["schema"]["sql"]["databases"]["synth"]["tables"]
    assert "reading" in req_payload["schema"]["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]
    # Output capacity was sized for repair rather than demanding 3000 tokens
    assert extractor.context_diagnostics[-1]["reason"] == "fits"


def test_end_to_end_planning_pipeline_with_transformed_dimension_and_repair(connector):
    """End-to-end planning pipeline verifies analytical plans and preserves semantics."""
    frame = pd.DataFrame({
        "region": ["North", "North", "South", "South"],
        "sales": [100.0, 200.0, 150.0, 250.0]
    })
    schema = {"sql": {"databases": {}}, "excel": {"sales_data": inspect_dataframe(frame, "sales_data")}}

    question = "Total sales for each region"
    ref = "s0"

    class ScriptedProvider:
        compact_planning = True
        def __init__(self):
            self.attempts = 0
        def generate_analysis(self, prompt, request, grammar):
            self.attempts += 1
            # Proposal with transformed dimension lower(region)
            return json.dumps({
                "wire_version": "atlas.compact.v1",
                "requirements": [
                    {"id": "req_1", "kind": "metric", "text": question, "source_clause_ids": [0]},
                    {"id": "req_2", "kind": "dimension", "text": "group by region", "source_clause_ids": [0]}
                ],
                "nodes": [
                    {
                        "id": "n1",
                        "kind": "aggregate",
                        "inputs": [ref],
                        "group_by": ["clean_region"],
                        "grain": ["clean_region"],
                        "expressions": {
                            "clean_region": ["lower", [ref, "region"]],
                            "total_sales": ["sum", [ref, "sales"]]
                        },
                        "requirements": ["req_1", "req_2"]
                    }
                ],
                "output": "n1",
                "contract": {
                    "grain": ["clean_region"],
                    "unique_grain": True,
                    "fields": [
                        {"name": "clean_region", "requirements": ["req_2"]},
                        {"name": "total_sales", "requirements": ["req_1"]}
                    ]
                }
            })

    engine = ReasoningEngine(ScriptedProvider())
    _, result, metrics = engine.run(question, schema, {}, {"sales_data": frame})
    assert result["verification"]["status"] == "VERIFIED", result.get("error")
    assert result["row_count"] == 2
    row_map = {r["clean_region"]: r["total_sales"] for r in result["rows"]}
    assert row_map == {"north": 300.0, "south": 400.0}
