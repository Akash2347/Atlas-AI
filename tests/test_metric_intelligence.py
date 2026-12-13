"""Declarative domain packs resolve only evidence-backed metrics."""
import sqlite3

import pytest

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression,
    NamedExpression,
    Node,
    OutputContract,
    OutputField,
    Requirement,
    SourceReference,
)
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import metric_resolution_schema
from metadata.metric_intelligence import registry


@pytest.fixture(autouse=True)
def metric_feature(monkeypatch):
    import config
    monkeypatch.setattr(config, "ATLAS_FINANCIAL_ONTOLOGY_ENABLED", True)


def schema(columns):
    return {"sql": {"databases": {}}, "excel": {"Events": {"columns": columns}}}


def test_registry_loads_versioned_domains_without_core_formula_branches():
    packs = {pack["pack_id"]: pack for pack in registry().packs()}
    assert {"base"} <= packs.keys()
    assert packs["base"]["version"] == "1.0.0"
    assert all(concept["templates"] is not None for pack in packs.values() for concept in pack["concepts"])


def test_marketing_ratio_binds_inspected_operands_and_hides_operand_metric():
    resolved = metric_resolution_schema("What is the click through rate?", schema({
        "clicks": {"type": "integer", "unit": "count"},
        "impressions": {"type": "integer", "unit": "count"},
    }))
    outcomes = resolved["metric_resolution_outcomes"]
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome["concept_id"] == "marketing.click_through_rate"
    assert outcome["semantic_state"] == "INFERRED"
    assert "SUM(\"clicks\") / SUM(\"impressions\")" == outcome["display_formula"]
    assert {binding["name"] for binding in outcome["physical_bindings"]} == {"clicks", "impressions"}


def test_order_value_requires_both_sales_and_order_operands():
    resolved = metric_resolution_schema("Calculate average order value", schema({
        "sales_amount": {"type": "real", "unit": "USD"},
    }))
    outcome = next(item for item in resolved["metric_resolution_outcomes"] if item.get("concept_id") == "commerce.average_order_value")
    assert outcome["outcome"] == "UNSUPPORTED"
    assert not outcome["execution_authorized"]
    assert outcome["candidate_expression"] is None


def test_cohort_metrics_request_missing_evidence_instead_of_inventing_formula():
    resolved = metric_resolution_schema("Show customer retention rate", schema({
        "customer_id": {"type": "text"},
    }))
    outcome = next(item for item in resolved["metric_resolution_outcomes"] if item.get("concept_id") == "customer.retention_rate")
    assert outcome["outcome"] == "UNSUPPORTED"
    assert "cohort" in " ".join(outcome["missing_information"]).casefold()


def test_metric_expression_cannot_bypass_immediate_input_lineage():
    source = SourceReference(kind="sql", source_id="sales", table="Restaurant_Sales")
    schema = {"sql": {"databases": {"sales": {"dialect": "mssql", "tables": {
        "Restaurant_Sales": {"columns": {
            "Restaurant_Location": {"type": "varchar"},
            "Unit_Price": {"type": "decimal"},
            "Quantity": {"type": "integer"},
        }}}}}}, "excel": {}}
    requirements = [Requirement(id="r", kind="output", text="analysis", evidence="analysis", source_clause_ids=["clause_0000000000000000"])]
    plan = AnalyticalPlan(
        question_clauses=[{"id": "clause_0000000000000000", "text": "analysis"}],
        requirements=requirements,
        nodes=[
            Node(id="s", kind="source", source=source),
            Node(id="a", kind="aggregate", inputs=["s"], group_by=["Restaurant_Location"], grain=["Restaurant_Location"], expressions=[
                NamedExpression(name="Restaurant_Location", expression=col("s", "Restaurant_Location")),
                NamedExpression(name="Revenue", expression=Expression(kind="aggregate", op="sum", args=[
                    Expression(kind="binary", op="mul", args=[col("s", "Unit_Price"), col("missing", "Quantity")])]))]),
        ],
        output="a",
        contract=OutputContract(fields=[OutputField(name="Restaurant_Location", dtype="string", requirements=["r"]), OutputField(name="Revenue", dtype="number", requirements=["r"])], grain=["Restaurant_Location"]),
    )
    report, _ = verify_plan(plan, schema, "Show revenue by restaurant")
    assert any(d.constraint == "schema_reference" and "immediate input" in d.reason for d in report.failures)


def test_authorized_metric_restores_raw_operands_dropped_by_projection():
    from agent.reasoning.clause_coverage import decompose_question
    question = "show all sites generated revenue"
    clause = decompose_question(question)[0]
    source = SourceReference(kind="sql", source_id="sales", table="Ledger_Facts")
    schema = {"sql": {"databases": {"sales": {"dialect": "sqlite", "tables": {
        "Ledger_Facts": {"columns": {
            "site_label": {"type": "text"},
            "unit_rate": {"type": "real", "unit": "USD/item", "aliases": ["unit price"]},
            "units_sold": {"type": "integer", "unit": "item", "aliases": ["units sold"]},
        }}}}}}, "excel": {}, "allow_inferred_metrics": True}
    requirements = [Requirement(id="r", kind="output", text="analysis", evidence=question,
                                source_clause_ids=[clause.id])]
    plan = AnalyticalPlan(
        question_clauses=[clause],
        requirements=requirements,
        nodes=[
            Node(id="s", kind="source", source=source),
            Node(id="p", kind="project", inputs=["s"], expressions=[
                NamedExpression(name="site_label", expression=col("s", "site_label"))]),
            Node(id="a", kind="aggregate", inputs=["p"], group_by=["site_label"], grain=["site_label"], expressions=[
                NamedExpression(name="site_label", expression=col("p", "site_label")),
                NamedExpression(name="Revenue", expression=Expression(kind="aggregate", op="sum", args=[
                    Expression(kind="binary", op="mul", args=[col("s", "unit_rate"), col("s", "units_sold")])]))]),
        ],
        output="a",
        contract=OutputContract(fields=[OutputField(name="site_label", dtype="string", requirements=["r"]),
                                        OutputField(name="Revenue", dtype="number", requirements=["r"])],
                                grain=["site_label"]),
    )
    before, _ = verify_plan(plan, schema, question)
    assert any(d.constraint == "schema_reference" for d in before.failures)
    from agent.reasoning.tot_controller import deterministic_repair
    fixed, _ = deterministic_repair(plan, before, schema, question)
    after, _ = verify_plan(fixed, schema, question)
    assert after.verified, [(d.constraint, d.reason) for d in after.failures]
    projection = next(node for node in fixed.nodes if node.id == "p")
    assert {named.name for named in projection.expressions} >= {"site_label", "unit_rate", "units_sold"}
    expression = next(named.expression for named in next(node for node in fixed.nodes if node.id == "a").expressions
                      if named.name == "Revenue")
    assert {value.ref for value in expression.walk() if value.kind == "column"} == {"p"}


def test_authorized_compound_metric_is_materialized_before_existing_aggregate(tmp_path, monkeypatch):
    from agent.compilation.sql_compiler import SQLCompiler
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from execution.sql_executor import SQLExecutor
    from agent.reasoning.clause_coverage import decompose_question
    from agent.reasoning.tot_controller import deterministic_repair
    question = "show all sites generated revenue"
    clause = decompose_question(question)[0]
    source = SourceReference(kind="sql", source_id="sales", table="Ledger_Facts")
    schema = {"sql": {"databases": {"sales": {"dialect": "sqlite", "tables": {
        "Ledger_Facts": {"columns": {
            "site_label": {"type": "text"},
            "unit_rate": {"type": "real", "unit": "USD/item", "aliases": ["unit price"]},
            "units_sold": {"type": "integer", "unit": "item", "aliases": ["units sold"]},
        }}}}}}, "excel": {}, "allow_inferred_metrics": True}
    requirement = Requirement(id="r", kind="output", text="analysis", evidence=question,
                              source_clause_ids=[clause.id])
    plan = AnalyticalPlan(question_clauses=[clause], requirements=[requirement], nodes=[
        Node(id="s", kind="source", source=source),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["site_label"], grain=["site_label"], expressions=[
            NamedExpression(name="site_label", expression=col("s", "site_label"))]),
        Node(id="d", kind="derive", inputs=["a"], expressions=[
            NamedExpression(name="site_label", expression=col("a", "site_label")),
            NamedExpression(name="Revenue", expression=Expression(kind="aggregate", op="sum", args=[
                Expression(kind="binary", op="mul", args=[col("s", "unit_rate"), col("s", "units_sold")])]))]),
    ], output="d", contract=OutputContract(fields=[
        OutputField(name="site_label", dtype="string", requirements=["r"]),
        OutputField(name="Revenue", dtype="number", requirements=["r"])], grain=["site_label"]))
    before, _ = verify_plan(plan, schema, question)
    fixed, _ = deterministic_repair(plan, before, schema, question)
    after, _ = verify_plan(fixed, schema, question)
    assert after.verified, [(d.constraint, d.reason) for d in after.failures]
    aggregate = next(node for node in fixed.nodes if node.id == "a")
    assert any(named.name.startswith("__metric_value_") for named in aggregate.expressions)
    assert next(named.expression for named in fixed.nodes[-1].expressions if named.name == "Revenue").kind == "column"
    database = str(tmp_path / "metrics.db")
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE Ledger_Facts (site_label TEXT, unit_rate REAL, units_sold INTEGER)")
        connection.executemany("INSERT INTO Ledger_Facts VALUES (?, ?, ?)", [("A", 10, 2), ("A", 5, 1), ("B", 7, 3)])
    connector = SQLAlchemyConnector("", 0, "", "", database, connection_id="sales", dialect="sqlite")
    try:
        artifact = SQLCompiler().compile(fixed, schema, question=question)
        rows = SQLExecutor(connector).execute(artifact.query, schema=schema["sql"]["databases"]["sales"])["rows"]
        assert {row["site_label"]: row["Revenue"] for row in rows} == {"A": 25, "B": 21}
    finally:
        connector.close()
