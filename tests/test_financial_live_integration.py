"""Live-shaped schemas and adversarial model bindings; all data here is synthetic."""
import copy
import json
import sqlite3

import pandas as pd
import pytest
from test_atlas_v2 import plan
from test_financial_ontology import api_client, outcomes, Provider, schema

from agent.compilation.excel_compiler import DataFrameCompiler
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
    SourceReference,
)
from agent.reasoning.engine import ReasoningEngine
from agent.verification.compiled_query_verifier import (
    verify_dataframe_artifact,
    verify_sql_artifact,
)
from agent.verification.plan_verifier import verify_plan
from metadata.business_metadata import apply_metadata, BusinessMetadata
from metadata.ontology import schema_fingerprint


@pytest.mark.parametrize("concept,template,roles", [
    ("finance.gross_profit", "reported", {"gross_income": "invoice_total"}),
    ("finance.net_profit", "reported", {"net_income": "invoice_total"}),
    ("finance.gross_profit", "revenue_cost", {"amount": "invoice_total", "cost": "observed"}),
    ("finance.profit_margin", "net", {"amount": "invoice_total", "net_income": "observed"}),
])
def test_model_cannot_relabel_sales_or_arbitrary_numbers_as_profit(concept, template, roles):
    from metadata.ontology import context
    question = "Show profit margin" if concept.endswith("margin") else "Show profit"
    value = schema(invoice_total={}, observed={})
    selected = next(t for _, c, _ in context(question) if c["id"] == concept for t in c["templates"] if t["id"] == template)
    value["_ontology_proposals"] = [{"concept_id": concept, "template_id": template,
        "candidate_expression": selected["expression"],
        "bindings": [{"role": role, "source": {"kind": "excel", "source_id": "Journal", "table": "Journal"}, "column": name}
                     for role, name in roles.items()], "assumptions": ["Untrusted claim that these numbers are profit"],
        "evidence_refs": [f"schema:excel:Journal:Journal:{name}" for name in roles.values()]}]
    value["allow_inferred_metrics"] = True
    found = outcomes(question, value)
    assert found and all(o["outcome"] == "UNSUPPORTED" and not o["execution_authorized"] for o in found)


@pytest.mark.parametrize("question", ["Show all restaurants' profit.", "Which restaurant has the highest profit margin?"])
def test_missing_profit_evidence_blocks_before_model_and_execution(question):
    value = schema(invoice_total={"unit": "USD"}, quantity={"unit": "item"}, unit_price={"unit": "USD/item"})
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run(question, value, {}, {})
    assert not provider.calls and metrics["model_calls"] == 0 and not result["rows"]
    assert result["metric_resolution"]["state"] == "UNSUPPORTED"
    assert "profit" in result["answer"].lower()
    assert any(word in result["answer"].lower() for word in ["cost", "numerator", "expense"])


def test_displayed_candidate_authorization_survives_advisory_refresh():
    value = schema(invoice_total={"unit": "USD"})
    selected = outcomes("Show revenue", value)[0]
    metadata = BusinessMetadata(authorized_inferred_metrics=[selected["candidate_id"]], definition_schema_fingerprint=schema_fingerprint(value))
    value["excel"]["Journal"]["semantic_hints"] = {"invoice_total": "AI-only advisory description"}
    value["excel"]["Journal"]["sample_rows"] = [{"invoice_total": 999}]
    applied = apply_metadata(value, {"version": 1, "metadata": metadata.model_dump()}, {})
    assert outcomes("Show revenue", applied)[0]["execution_authorized"]
    value["excel"]["Journal"]["columns"]["invoice_total"]["type"] = "text"
    changed = apply_metadata(value, {"version": 1, "metadata": metadata.model_dump()}, {})
    assert not changed["authorized_inferred_metrics"]


@pytest.mark.parametrize("denominator", ["reported", "other_profit", "observed"])
def test_margin_cannot_use_profit_or_unidentified_money_as_revenue(denominator):
    value = schema(reported={"unit": "USD", "description": "Net Profit", "aggregation": "sum"},
        other_profit={"unit": "USD", "description": "Net Profit"}, observed={"unit": "USD"})
    bindings = {"net_income": "reported", "amount": denominator}
    value["_ontology_proposals"] = [{"concept_id": "finance.profit_margin", "template_id": "net", "candidate_expression": "SUM({net_income}) / SUM({amount})",
        "bindings": [{"role": role, "source": {"kind": "excel", "source_id": "Journal", "table": "Journal"}, "column": name} for role, name in bindings.items()],
        "assumptions": ["Untrusted claim that this field is revenue"],
        "evidence_refs": list({f"schema:excel:Journal:Journal:{name}" for name in bindings.values()})}]
    value["allow_inferred_metrics"] = True
    found = [o for o in outcomes("Show Net Profit Margin", value) if o.get("concept_id") == "finance.profit_margin"]
    assert found and all(o["outcome"] == "UNSUPPORTED" and not o["execution_authorized"] for o in found)


def test_runtime_diagnostics_are_safe_and_show_effective_flag(api_client, monkeypatch):
    import config
    client, _, _ = api_client
    for enabled in (False, True):
        monkeypatch.setattr(config, "ATLAS_FINANCIAL_ONTOLOGY_ENABLED", enabled)
        health = client.get("/api/health").json()
        diagnostic = health["semantic_features"]["financial_ontology"]
        assert diagnostic["enabled"] is enabled and diagnostic["packs"] == [{"id": "base", "version": "1.0.0"}]
        assert not {"password", "host", "headers", "credentials"}.intersection(diagnostic)


def test_selected_sql_source_does_not_offer_unrelated_spreadsheet_operands():
    value = schema(invoice_total={"unit": "USD"})
    value["sql"]["databases"]["fixture"] = {"dialect": "mssql", "routing_selected_tables": ["Receipts"], "tables": {
        "Receipts": {"columns": {"venue": {"type": "varchar"}, "invoice_total": {"type": "float", "unit": "USD"}}}}}
    found = outcomes("Which venue generated the most revenue?", value)
    assert len(found) == 1 and found[0]["semantic_state"] == "INFERRED"
    assert all(s["kind"] == "sql" for s in found[0]["source_scope"].values())


@pytest.mark.parametrize("backend", ["sqlite", "excel", "mssql"])
@pytest.mark.parametrize("scenario,question,label", [
    ("revenue", "Which venue generated the most revenue?", "Revenue"),
    ("cost", "Show Gross Profit by venue", "Gross Profit"),
    ("gross", "Show Gross Profit by venue", "Gross Profit"),
    ("net", "Show Net Profit by venue", "Net Profit"),
    ("margin", "Show Net Profit Margin by venue", "Net Profit Margin"),
    ("ambiguous", "Which venue generated the most revenue?", "Revenue"),
])
def test_financial_operations_match_independent_oracle(tmp_path, monkeypatch, backend, scenario, question, label):
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from metadata.schema_inspector import inspect_dataframe
    frame = pd.DataFrame({"venue_id": [1, 2, 3, 4], "venue_name": ["Duplicate", "Duplicate", "Zero", "Missing"],
        "invoice_total": [100., 100., 0., None]})
    if scenario == "cost": frame["cost"] = [40., 30., 0., None]
    if scenario in {"gross", "net", "margin"}:
        frame["reported"] = [60., 70., 0., None] if scenario == "gross" else [30., 50., 0., None]
    if scenario == "net": frame["operating_expenses"] = [10., 20., 0., None]
    if scenario == "ambiguous":
        frame = frame.rename(columns={"invoice_total": "gross_sales"})
        frame["net_sales"] = [80., 90., 0., None]
    connector = None
    if backend == "excel":
        value = {"sql": {"databases": {}}, "excel": {"Venues": inspect_dataframe(frame, "Venues")}}
        source = SourceReference(kind="excel", source_id="Venues", table="Venues")
        table = value["excel"]["Venues"]
        table["unique_constraints"] = [{"column_names": ["venue_id"]}]
    else:
        path = tmp_path / "venues.db"
        with sqlite3.connect(path) as db:
            columns = ', '.join(f'"{name}" ' + ('INTEGER PRIMARY KEY' if name == 'venue_id' else 'TEXT' if name == 'venue_name' else 'REAL') for name in frame)
            db.execute(f'CREATE TABLE Venues ({columns})')
            frame.to_sql("Venues", db, index=False, if_exists="append")
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="fixture")
        value = {"sql": {"databases": {"fixture": connector.get_schema_metadata()}}, "excel": {}}
        table = value["sql"]["databases"]["fixture"]["tables"]["Venues"]
        source = SourceReference(kind="sql", source_id="fixture", table="Venues")
    table["columns"]["venue_id"].update(primary_key=True, nullable=False)
    for name, info in table["columns"].items():
        if name not in {"venue_id", "venue_name"}: info["unit"] = "USD"
    if "reported" in table["columns"]:
        table["columns"]["reported"].update(description="Gross Profit" if scenario == "gross" else "Net Profit", aggregation="sum")
    found = outcomes(question, value)
    selected = next(o for o in found if o["requested_metric"] == label and (scenario != "ambiguous" or any(b["name"] == "net_sales" for b in o["physical_bindings"])))
    if scenario == "ambiguous": assert all(o["outcome"] == "AMBIGUOUS" for o in found)
    if selected["semantic_state"] != "VERIFIED":
        assert not selected["execution_authorized"]
        value["authorized_inferred_metrics"] = [selected["candidate_id"]]
    resolved = next(o for o in outcomes(question, value) if o["requested_metric"] == label)
    assert resolved["execution_authorized"]
    expression = E.model_validate(resolved["candidate_expression"])
    for operand in expression.walk():
        if operand.kind == "column": operand.ref = "s"
    candidate = plan([Node(id="s", kind="source", source=source),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["venue_id", "venue_name"], grain=["venue_id", "venue_name"], expressions=[
            N(name="venue_id", expression=col("s", "venue_id")), N(name="venue_name", expression=col("s", "venue_name")), N(name=label, expression=expression)]),
        Node(id="o", kind="sort", inputs=["a"], limit=1 if scenario in {"revenue", "ambiguous"} else None,
             order_by=[Order(expression=col("a", label), descending=True), Order(expression=col("a", "venue_id"))])],
        [("venue_id", "integer"), ("venue_name", "string"), (label, "number")])
    if expression.kind == "binary":
        aggregate = candidate.nodes[1]
        aggregate.expressions = aggregate.expressions[:2]
        def staged(value):
            if value.kind == "aggregate":
                name = f"operand_{len(aggregate.expressions)}"
                aggregate.expressions.append(N(name=name, expression=value.model_copy(deep=True)))
                return col("a", name)
            result = value.model_copy(deep=True)
            result.args = [staged(arg) for arg in value.args]
            return result
        derived = staged(expression)
        candidate.nodes.insert(2, Node(id="d", kind="derive", inputs=["a"], requirements=["r"],
            expressions=[N(name=name, expression=col("a", name)) for name in ("venue_id", "venue_name")] + [N(name=label, expression=derived)]))
        candidate.nodes[-1].inputs = ["d"]
        for order in candidate.nodes[-1].order_by: order.expression.ref = "d"
    report, _ = verify_plan(candidate, value, question)
    assert report.verified, [(d.constraint, d.reason, d.evidence) for d in report.failures]
    if scenario == "ambiguous": expected = frame["net_sales"]
    elif scenario == "cost": expected = frame["invoice_total"] - frame["cost"]
    elif scenario in {"gross", "net"}: expected = frame["reported"]
    elif scenario == "margin": expected = frame["reported"] / frame["invoice_total"].replace(0, float("nan"))
    else: expected = frame["invoice_total"]
    try:
        if backend == "mssql":
            server_schema = copy.deepcopy(value)
            server_schema["sql"]["databases"]["fixture"]["dialect"] = "mssql"
            artifact = SQLCompiler().compile(candidate, server_schema, question=question)
            verify_sql_artifact(artifact, candidate, server_schema, question=question)
            assert "GROUP BY" in artifact.query.sql and "ORDER BY" in artifact.query.sql
            # SQL Server is compiled/certified; actual execution uses the independent SQLite fixture below.
        elif backend == "excel":
            artifact = DataFrameCompiler().compile(candidate, value, question=question)
            verify_dataframe_artifact(artifact, candidate, value, question=question)
            assert json.loads(artifact.operations)["nodes"]
        _, result, _ = ReasoningEngine(Provider(candidate)).run(question, value, {"fixture": connector} if connector else {},
            {} if connector else {"Venues": frame})
        assert result["verification"]["status"] == "VERIFIED", result
        expected_by_id = {int(frame.loc[i, "venue_id"]): None if pd.isna(v) else float(v) for i, v in expected.items()}
        if scenario in {"revenue", "ambiguous"}:
            assert result["rows"][0]["venue_id"] == (2 if scenario == "ambiguous" else 1)
        else:
            assert len([r for r in result["rows"] if r["venue_name"] == "Duplicate"]) == 2
        for row in result["rows"]:
            wanted = expected_by_id[row["venue_id"]]
            assert row[label] is None if wanted is None else row[label] == pytest.approx(wanted)
        if connector: assert "GROUP BY" in result["sql"]
    finally:
        if connector: connector.close()
