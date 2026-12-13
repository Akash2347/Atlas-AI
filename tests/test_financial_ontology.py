import json
import sqlite3
from string import Formatter

import pandas as pd
import pytest
from test_atlas_v2 import associated_model_json, plan
from test_atlas_v2_api import api_client, events

from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
    SourceReference,
)
from agent.reasoning.engine import ReasoningEngine
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import metric_resolution_schema
from metadata.ontology import ground_with_model, schema_fingerprint


@pytest.fixture(autouse=True)
def ontology(monkeypatch):
    import config
    monkeypatch.setattr(config, "ATLAS_FINANCIAL_ONTOLOGY_ENABLED", True)


def schema(**columns):
    return {"sql": {"databases": {}}, "excel": {"Journal": {"columns": {
        "venue": {"type": "text"}, **{name: {"type": "real", **info} for name, info in columns.items()}}}}}


def outcomes(question, value):
    return metric_resolution_schema(question, value).get("metric_resolution_outcomes", [])


def revenue_plan(source, amount="ticket_value", group="venue", metric="Revenue", op="sum", limit=None):
    return plan([Node(id="s", kind="source", source=source),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=[group], grain=[group], expressions=[
            N(name=group, expression=col("s", group)), N(name=metric, expression=E(kind="aggregate", op=op, args=[col("s", amount)]))]),
        Node(id="o", kind="sort", inputs=["a"], limit=limit, order_by=[Order(expression=col("a", metric), descending=True),
            Order(expression=col("a", group))])], [(group, "string"), (metric, "number")])


class Provider:
    def __init__(self, candidate=None, proposals=None):
        self.candidate, self.proposals, self.calls = candidate, proposals, []

    def generate_analysis(self, system, raw, grammar):
        self.calls.append(json.loads(raw))
        if "ontology" in self.calls[-1]:
            return json.dumps({"proposals": self.proposals or []})
        return associated_model_json(self.candidate, raw)


@pytest.mark.parametrize("name", ["Order_Total", "InvoiceTotal", "sales_amount", "gross_sales", "net_sales", "receipts"])
def test_revenue_proxy_is_inferred_and_never_implicitly_executable(name):
    value = schema(**{name: {"unit": "USD"}})
    found = outcomes("Which venue generated the most revenue?", value)
    assert len(found) == 1 and found[0]["semantic_state"] == "INFERRED"
    assert not found[0]["execution_authorized"]
    assert found[0]["physical_bindings"][0]["name"] == name
    assert not metric_resolution_schema("Show revenue by venue", value)["verified_definitions"]


@pytest.mark.parametrize("name,info", [
    ("revenue_target", {}), ("revenue_id", {}), ("Order_Total_Count", {}), ("sales_amount", {"type": "text"}),
    ("invoice_total", {"unit": "percent"}), ("invoice_total", {"unit": "USD/item"}),
    ("invoice_total", {"allowed_aggregations": ["avg"]}), ("invoice_total", {"aggregation": "avg"})])
def test_misleading_or_incompatible_fields_do_not_become_revenue(name, info):
    assert all(o["semantic_state"] == "UNSUPPORTED" for o in outcomes("Show revenue", schema(**{name: info})))


def test_source_approved_formula_wins_and_avoids_grounding_call():
    value = schema(ticket_value={"unit": "USD"})
    value["verified_definitions"] = {"r": "Revenue means SUM(ticket_value)"}
    found = outcomes("Show Revenue by venue", value)
    assert found[0]["semantic_state"] == "VERIFIED"
    provider = Provider()
    assert ground_with_model(provider, "Show Revenue by venue", value) is value
    assert not provider.calls


def test_deterministic_inferred_candidate_avoids_qwen_grounding():
    provider = Provider()
    value = schema(invoice_total={})
    assert ground_with_model(provider, "Show revenue", value) is value
    assert not provider.calls


def test_different_revenue_bases_require_selection():
    value = schema(gross_sales={"unit": "USD"}, net_sales={"unit": "USD"})
    found = outcomes("Show revenue", value)
    assert len(found) == 2 and all(o["outcome"] == "AMBIGUOUS" for o in found)
    chosen = next(o for o in found if o["physical_bindings"][0]["name"] == "net_sales")
    value["authorized_inferred_metrics"] = [chosen["candidate_id"]]
    selected = outcomes("Show revenue", value)
    assert len(selected) == 1 and selected[0]["execution_authorized"]
    assert selected[0]["semantic_state"] == "INFERRED"
    assert outcomes("Show gross revenue", schema(net_sales={}))[0]["outcome"] == "UNSUPPORTED"


@pytest.mark.parametrize("question", ["Show profit", "Show gross profit", "Show net profit", "Show profit margin"])
def test_missing_costs_never_authorize_profit(question):
    value = schema(invoice_total={"unit": "USD"})
    value["allow_inferred_metrics"] = True
    assert all(o["outcome"] == "UNSUPPORTED" for o in outcomes(question, value))


def test_units_grain_and_cross_source_operands_rejected():
    for info in [{"unit": "EUR"}, {"unit": "USD", "grain": ["month"]}]:
        value = schema(invoice_total={"unit": "USD", "grain": ["transaction"]}, cogs=info)
        assert outcomes("Show gross profit", value)[0]["outcome"] == "UNSUPPORTED"
    value = schema(invoice_total={"unit": "USD"})
    value["excel"]["Other"] = {"columns": {"cogs": {"type": "real", "unit": "USD"}}}
    assert outcomes("Show gross profit", value)[0]["outcome"] == "UNSUPPORTED"


def test_schema_change_and_revocation_invalidate_candidate():
    value = schema(invoice_total={"unit": "USD"})
    found = outcomes("Show revenue", value)[0]
    value["authorized_inferred_metrics"] = [found["candidate_id"]]
    assert outcomes("Show revenue", value)[0]["execution_authorized"]
    value["excel"]["Journal"]["columns"]["invoice_total"]["unit"] = "EUR"
    assert not outcomes("Show revenue", value)[0]["execution_authorized"]
    enriched = metric_resolution_schema("Show revenue", value)
    enriched["authorized_inferred_metrics"] = []
    assert not outcomes("Show revenue", enriched)[0]["execution_authorized"]


@pytest.mark.parametrize("defect", [None, "missing", "unit", "evidence", "join", "role", "expression"])
def test_conditional_qwen_proposal_is_untrusted(defect):
    value = schema(q17={"unit": "USD"})
    binding = {"role": "amount", "source": {"kind": "excel", "source_id": "Journal", "table": "Journal"}, "column": "q17"}
    proposal = {"concept_id": "finance.revenue", "template_id": "amount", "candidate_expression": "SUM({amount})", "bindings": [binding],
        "assumptions": ["q17 may represent recognized sales; confirm with the owner."],
        "evidence_refs": ["schema:excel:Journal:Journal:q17"]}
    if defect == "missing": binding["column"] = "absent"
    if defect == "unit": value["excel"]["Journal"]["columns"]["q17"]["unit"] = "count"
    if defect == "evidence": proposal["evidence_refs"] = ["invented approval"]
    if defect == "join": binding["source"]["source_id"] = "unknown"
    if defect == "role": binding["role"] = "wrong"
    if defect == "expression": proposal["candidate_expression"] = "SUM({amount}) * 2"
    provider = Provider(proposals=[proposal])
    grounded = ground_with_model(provider, "Show revenue", value)
    assert len(provider.calls) == 1 and provider.calls[0]["schema"]["excel"]["Journal"]
    found = outcomes("Show revenue", grounded)
    assert found[0]["semantic_state"] == ("INFERRED" if defect is None else "UNSUPPORTED")
    assert not found[0]["execution_authorized"] and not grounded.get("verified_definitions")


@pytest.mark.parametrize("backend", ["sql", "xlsx", "csv"])
def test_authorized_inference_executes_original_question_with_lineage(tmp_path, monkeypatch, backend):
    from metadata.schema_inspector import inspect_dataframe
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    frame = pd.DataFrame({"venue": ["A", "A", "B"], "invoice_total": [11., 7., 26.]})
    connector = None
    if backend == "sql":
        path = tmp_path / "ledger.db"
        with sqlite3.connect(path) as db:
            frame.to_sql("Journal", db, index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="fixture")
        value = {"sql": {"databases": {"fixture": connector.get_schema_metadata()}}, "excel": {}}
        source = SourceReference(kind="sql", source_id="fixture", table="Journal")
    else:
        path = tmp_path / ("ledger." + backend)
        if backend == "csv": frame.to_csv(path, index=False); frame = pd.read_csv(path)
        else: frame.to_excel(path, index=False); frame = pd.read_excel(path)
        value = {"sql": {"databases": {}}, "excel": {"Journal": inspect_dataframe(frame, "Journal")}}
        source = SourceReference(kind="excel", source_id="Journal", table="Journal")
    candidate = revenue_plan(source, "invoice_total", limit=1)
    question = "Which venue generated the most revenue?"
    assert not verify_plan(candidate, value, question)[0].verified
    value["authorized_inferred_metrics"] = [outcomes(question, value)[0]["candidate_id"]]
    assert verify_plan(candidate, value, question)[0].verified
    provider = Provider(candidate)
    try:
        _, result, metrics = ReasoningEngine(provider).run(question, value, {"fixture": connector} if connector else {},
                                                         {} if connector else {"Journal": frame})
        assert result["verification"]["status"] == "VERIFIED", result
        assert result["rows"] == [{"venue": "B", "Revenue": 26.}]
        assert result["metric_resolution"]["state"] == "INFERRED"
        assert metrics["model_calls"] == 1 and len(provider.calls) == 1
        assert not value.get("allow_inferred_metrics") and not value.get("verified_definitions")
    finally:
        if connector: connector.close()


def test_frontend_authorization_persists_one_candidate_and_reruns(api_client, monkeypatch):
    import config
    monkeypatch.setattr(config, "ATLAS_FINANCIAL_ONTOLOGY_ENABLED", True)
    client, server, user = api_client
    ws = server.workspace(user["id"])
    ws.sheets = {"Journal": pd.DataFrame({"venue": ["A", "B"], "invoice_total": [8., 19.]})}
    source = SourceReference(kind="excel", source_id="Journal", table="Journal")
    provider = Provider(revenue_plan(source, "invoice_total", limit=1))
    server.agent_for(ws).reasoning_engine = ReasoningEngine(provider)
    question = "Which venue generated the most revenue?"
    first = next(p for k, p in events(client.post("/api/chat/ask", json={"question": question})) if k == "answer")
    outcome = first["result"]["metric_resolution"]["outcomes"][0]
    assert not provider.calls and not first["result"]["rows"]
    response = client.post("/api/analytical-metadata/authorize-inference", json={
        "chat_id": first["chat_id"], "message_id": first["message_id"], "candidate_id": outcome["candidate_id"]})
    assert response.status_code == 200, response.text
    saved = client.get("/api/analytical-metadata").json()["metadata"]
    assert saved["authorized_inferred_metrics"] == [outcome["candidate_id"]] and not saved["allow_inferred_metrics"]
    final = next(p for k, p in events(client.post("/api/chat/ask", json={"question": response.json()["question"], "chat_id": first["chat_id"]})) if k == "answer")
    assert final["result"]["metric_resolution"]["state"] == "INFERRED", final
    assert final["result"]["rows"] == [{"venue": "B", "Revenue": 19.}]
    ws.sheets["Journal"]["other"] = 1
    stale = client.post("/api/analytical-metadata/authorize-inference", json={
        "chat_id": first["chat_id"], "message_id": first["message_id"], "candidate_id": outcome["candidate_id"]})
    assert stale.status_code == 409


def test_feature_flag_preserves_legacy_resolution(monkeypatch):
    import config
    monkeypatch.setattr(config, "ATLAS_FINANCIAL_ONTOLOGY_ENABLED", False)
    assert not outcomes("Show revenue", schema(invoice_total={}))


def test_financial_templates_validate_units_and_ratio_of_totals():
    assert outcomes("Show net revenue", schema(net_sales={"unit": "INR"}))[0]["outcome"] == "RESOLVED_INFERRED"
    assert outcomes("Show revenue", schema(invoice_total={"unit": "kg"}))[0]["outcome"] == "UNSUPPORTED"
    value = schema(unit_price={"unit": "USD/item"}, quantity={"unit": "item"})
    assert outcomes("Show revenue", value)[0]["candidate_expression"]["op"] == "sum"
    value = schema(invoice_total={"unit": "USD"}, cogs={"unit": "USD"}, operating_expenses={"unit": "USD"})
    margin = outcomes("Show net profit margin", value)[0]
    assert margin["outcome"] == "RESOLVED_INFERRED" and margin["candidate_expression"]["op"] == "div"
    assert margin["formula_template"].endswith("/ SUM({amount})")


def test_model_grounding_reuses_authorization_without_more_model_calls():
    from metadata.business_metadata import BusinessMetadata, apply_metadata
    value = schema(q17={"unit": "USD"})
    proposal = {"concept_id": "finance.revenue", "template_id": "amount", "candidate_expression": "SUM({amount})",
        "bindings": [{"role": "amount", "source": {"kind": "excel", "source_id": "Journal", "table": "Journal"}, "column": "q17"}],
        "assumptions": ["q17 may represent receipts"], "evidence_refs": ["schema:excel:Journal:Journal:q17"]}
    provider = Provider(proposals=[proposal])
    grounded = ground_with_model(provider, "Show revenue", value)
    metadata = BusinessMetadata.model_validate({"ontology_groundings": [proposal], "definition_schema_fingerprint": schema_fingerprint(value),
        "authorized_inferred_metrics": [outcomes("Show revenue", grounded)[0]["candidate_id"]]})
    applied = apply_metadata(value, {"version": 1, "metadata": metadata.model_dump()}, {})
    assert outcomes("Show revenue", applied)[0]["execution_authorized"]
    assert ground_with_model(provider, "Show revenue", applied) is applied and len(provider.calls) == 1


@pytest.mark.parametrize("dialect", ["mssql", "mysql"])
def test_inferred_ranking_compiles_and_verifies_for_existing_sql_dialects(dialect):
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    value = {"sql": {"databases": {"fixture": {"dialect": dialect, "tables": {"Bills": {
        "columns": {"venue": {"type": "varchar"}, "invoice_total": {"type": "decimal", "unit": "USD"}}}}}}}, "excel": {}}
    question = "Which venue generated the most revenue?"
    value["authorized_inferred_metrics"] = [outcomes(question, value)[0]["candidate_id"]]
    candidate = revenue_plan(SourceReference(kind="sql", source_id="fixture", table="Bills"), "invoice_total", limit=1)
    artifact = SQLCompiler().compile(candidate, value, question=question)
    verify_sql_artifact(artifact, candidate, value, question=question)
    assert "GROUP BY" in artifact.query.sql and "ORDER BY" in artifact.query.sql


def test_source_grain_metadata_survives_compaction():
    from metadata.schema_inspector import compact_schema
    from agent.reasoning.requirements import physical_schema
    value = schema(invoice_total={"unit": "USD", "grain": ["receipt_id"]})
    table = value["excel"]["Journal"]
    table.update(type="spreadsheet", row_grain=["receipt_id"])
    value["excel"]["Journal"] = compact_schema(table)
    physical = physical_schema(value)["excel"]["Journal"]
    assert physical["row_grain"] == ["receipt_id"]
    assert physical["columns"]["invoice_total"]["grain"] == ["receipt_id"]


def test_total_revenue_alias_and_wrong_expression_follow_existing_verifier():
    value = schema(invoice_total={"unit": "USD"})
    question = "Which venue generated the most revenue?"
    value["authorized_inferred_metrics"] = [outcomes(question, value)[0]["candidate_id"]]
    source = SourceReference(kind="excel", source_id="Journal", table="Journal")
    assert verify_plan(revenue_plan(source, "invoice_total", metric="Total Revenue", limit=1), value, question)[0].verified
    assert not verify_plan(revenue_plan(source, "invoice_total", metric="Total Revenue", op="avg", limit=1), value, question)[0].verified


def test_approved_entity_grain_definition_preserves_existing_resolution():
    value = schema(q17={"unit": "USD"})
    value["verified_definitions"] = {"revenue": "Revenue means SUM(Journal.q17) per venue."}
    provider = Provider()
    assert ground_with_model(provider, "Show revenue by venue", value) is value and not provider.calls
    assert outcomes("Show gross revenue by venue", value)[0]["outcome"] == "UNSUPPORTED"


def test_declarative_pack_references_and_templates_are_complete():
    from metadata.ontology import packs
    for pack in packs():
        identifiers = {c["id"] for c in pack["concepts"]}
        assert pack["version"].startswith("1.") and len(identifiers) == len(pack["concepts"])
        for concept in pack["concepts"]:
            assert set(concept["dependencies"]) <= identifiers
            assert concept["definition"] and concept["aliases"] and concept["aggregation"] and concept["ambiguities"]
            for template in concept["templates"]:
                assert set(template["operands"]) <= pack["roles"].keys()
                assert {name for _, name, _, _ in Formatter().parse(template["expression"]) if name} == set(template["operands"])


@pytest.mark.parametrize("label,expected", [("Gross Profit", 40.), ("Net Profit", 20.), ("Net Profit Margin", .2)])
def test_authorized_financial_formulas_execute_and_keep_zero_denominator_null(label, expected):
    value = schema(invoice_total={"unit": "USD"}, cogs={"unit": "USD"}, operating_expenses={"unit": "USD"})
    question = f"Show {label} by venue"
    selected = outcomes(question, value)[0]
    assert selected["semantic_state"] == "INFERRED" and not selected["execution_authorized"]
    value["authorized_inferred_metrics"] = [selected["candidate_id"]]
    resolved = metric_resolution_schema(question, value)["metric_resolutions"][0]
    expression = E.model_validate(resolved["expression"])
    for operand in expression.walk():
        if operand.kind == "column": operand.ref = "s"
    candidate = plan([Node(id="s", kind="source", source=SourceReference(kind="excel", source_id="Journal", table="Journal")),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["venue"], grain=["venue"], expressions=[
            N(name="venue", expression=col("s", "venue")), N(name=label, expression=expression)])], [("venue", "string"), (label, "number")])
    frame = pd.DataFrame({"venue": ["A", "B"], "invoice_total": [100., 0.], "cogs": [60., 0.], "operating_expenses": [20., 0.]})
    _, result, _ = ReasoningEngine(Provider(candidate)).run(question, value, {}, {"Journal": frame})
    assert result["verification"]["status"] == "VERIFIED", result
    rows = {r["venue"]: r[label] for r in result["rows"]}
    assert rows["A"] == pytest.approx(expected)
    assert rows["B"] is None if "Margin" in label else rows["B"] == 0


@pytest.mark.parametrize("unit", ["count", "kg", "USD/item"])
def test_exact_revenue_name_cannot_override_incompatible_inspected_units(unit):
    found = outcomes("Show revenue", schema(Revenue={"unit": unit}))
    assert found and all(o["outcome"] == "UNSUPPORTED" for o in found)


def test_reported_percentage_margin_remains_a_supported_source_measure():
    found = outcomes("Show profit margin", schema(Profit_Margin={"unit": "percent"}))
    assert found[0]["outcome"] == "RESOLVED_VERIFIED"
