"""Exploratory policy, primary SQL proposals, snapshots and owned full export."""
import asyncio
from copy import deepcopy
import copy
import csv
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import io
import json
import re
import sqlite3
import time

import pytest
from test_atlas_v2 import associated_model_json, connector, grouped, sql_schema
from test_atlas_v2_api import api_client, events

from agent.compilation.model_sql import (
    generate_verified_sql,
    SQLMeaningUnresolved,
    verify_generated_sql,
)
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.requirements import deterministic_plan
from agent.runtime.execution_budget import ExecutionBudget
from agent.runtime.result_store import ResultStore, ResultUnavailable
from agent.schemas import SQLQuery
from agent.verification.compiled_query_verifier import verify_sql_artifact
from agent.verification.result_verifier import ResultVerificationError


def test_default_budget_has_no_overall_deadline_even_with_legacy_environment(monkeypatch):
    monkeypatch.setenv("ATLAS_ANALYSIS_TIMEOUT_SECONDS", "240")
    budget = ExecutionBudget.configured()
    budget.started -= 1_000_000
    budget.check()
    assert budget.timeout_seconds is None
    assert budget.can_start_model(repair=True)
    assert budget.model_deadline < float("inf")  # Separate external-operation guard.


def test_overview_restores_persisted_excel_before_reporting_source_availability(api_client):
    import pandas as pd
    client, server, user = api_client
    content = io.BytesIO()
    pd.DataFrame({"Reading": [2, 5]}).to_excel(content, index=False)
    response = client.post("/api/files", files={"file": ("Persisted.xlsx", content.getvalue())})
    assert response.status_code == 200
    ws = server.workspace(user["id"])
    ws.sheets.clear()
    ws.agent = None
    overview = client.get("/api/overview").json()
    assert overview["loaded_sheets"] == 1 and len(ws.sheets) == 1
    assert overview["sources"][0]["label"].startswith("Persisted_")


def test_mssql_and_mysql_are_offered_and_unsupported_database_types_are_rejected(api_client):
    client, server, user = api_client
    assert {t["id"] for t in client.get("/api/database-types").json()} == {"mssql", "mysql"}
    payload = {"label": "Disabled source", "host": "unused", "username": "", "password": "", "database": "unused"}
    for dialect in ("sqlite", "postgresql", "mariadb", "duckdb"):
        assert client.post("/api/databases", json={**payload, "dialect": dialect}).status_code == 422
    assert server.DBS.list_connections(user["id"]) == []


def test_legacy_mysql_settings_can_activate_without_changing_credentials(api_client, monkeypatch):
    from email_service.crypto import encrypt
    client, server, user = api_client
    password = encrypt("synthetic credential")
    with server.DBS._connect() as connection:
        connection.execute("INSERT INTO database_connections VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("historical-source", user["id"], "Historical", "unused", 3306, "fixture", "fixture", password, "mysql", "2020-01-01"))
    captured = {}
    def construct(*args, **kwargs):
        captured.update(args=args,kwargs=kwargs)
        return object()
    monkeypatch.setattr("connectors.database_store.SQLAlchemyConnector", construct)
    listed = client.get("/api/databases").json()
    assert listed[0]["supported"] is True and listed[0]["connected"] is False
    server.DBS.build_connector(user["id"], "historical-source")
    assert captured['kwargs']['dialect']=='mysql'
    assert captured['args'][2:5]==('fixture','synthetic credential','fixture')
    with server.DBS._connect() as connection:
        assert connection.execute("SELECT password_enc FROM database_connections").fetchone()[0] == password


def test_csv_upload_and_cold_restoration_preserve_files_and_rows(api_client):
    client, server, user = api_client
    upload = client.post("/api/files", files={"file": ("input.csv", b"Reading\n2\n")})
    assert upload.status_code == 200
    directory = server.UPLOAD_ROOT / str(user["id"])
    directory.mkdir(parents=True, exist_ok=True)
    legacy = directory / "historical.csv"
    legacy.write_bytes(b"Reading\n2\n")
    server.workspace(user["id"]).sheets.clear()
    files = client.get("/api/files").json()
    assert len(files["sheets"]) == 2 and all(f["supported"] for f in files["files"])
    assert client.get("/api/overview").json()["loaded_sheets"] == 2
    assert all(frame['Reading'].tolist()==[2] for frame in server.workspace(user['id']).sheets.values())
    assert legacy.read_bytes() == b"Reading\n2\n"
    from agent.orchestrator import DataAgent
    from agent.reasoning.engine import ReasoningEngine
    sheets=server.workspace(user['id']).sheets
    agent=DataAgent(excel_sources=sheets)
    schema=agent.build_schema_context(enrich=False)
    _,result,_=ReasoningEngine(object()).run('Count rows in historical.csv',schema,{},sheets)
    assert result['verification']['status']=='VERIFIED' and result['rows']==[{'count':1}]


def test_omnisql_receives_adapter_owned_tsql_rules_and_server_capabilities():
    schema = sql_schema("mssql")
    schema["sql"]["databases"]["synth"]["server_version"] = "17.0.1000.7"
    p = grouped()
    expected = SQLCompiler().compile(p, schema)
    class Provider:
        def generate_sql(self, system, payload):
            context = json.loads(payload)
            assert context["sql_syntax"] == "tsql" and context["server_version"] == "17.0.1000.7"
            assert any("T-SQL" in rule for rule in context["dialect_rules"])
            assert any("TOP" in rule for rule in context["dialect_rules"])
            return expected.query.model_dump_json()
    artifact, failures = generate_verified_sql(Provider(), p, schema, expected, ExecutionBudget(max_sql_calls=1))
    assert not failures
    assert artifact.generation == "omnisql"
    verify_sql_artifact(artifact, p, schema)


@pytest.mark.parametrize("operator", ["avg", "max", "sum"])
def test_inflected_metric_labels_retain_the_declared_formula(operator):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from agent.verification.question_constraints import metric_label_matches
    from test_atlas_v2 import source, plan
    schema = sql_schema()
    schema["verified_definitions"] = {"scoring": "Scoring means AVG(Observations.reading)."}
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"],
        expressions=[N(name="score", expression=E(kind="aggregate", op=operator, args=[col("s", "reading")]))])], [("score", "number")])
    report, _ = verify_plan(p, schema, "What is the average scored value?")
    assert report.verified == (operator == "avg")
    if operator != "avg":
        assert any(d.constraint == "defined_metric" for d in report.failures)
    assert not metric_label_matches({"thing"}, "the measure")
    assert not metric_label_matches({"spring"}, "spread measure")


@pytest.mark.parametrize("alias", ["score", "max_score"])
def test_ranked_formula_repair_requires_a_verified_entity_key(connector, alias):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.reasoning.schema_repairs import repair_ranked_metric_formula
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    schema = sql_schema()
    schema["verified_definitions"] = {"scoring": "Group scoring means AVG(Observations.reading) per group."}
    p = plan([source("g", "Groups"), source(), Node(id="j", kind="join", inputs=["g", "s"],
        predicate=E(kind="binary", op="eq", args=[col("g", "id"), col("s", "parent_id")]),
        expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["key", "title"], grain=["key", "title"], nulls="ignore",
            expressions=[N(name="key", expression=col("j", "key")), N(name="title", expression=col("j", "title")), N(name="score", expression=E(kind="aggregate", op="max", args=[col("j", "reading")]))]),
        Node(id="rank", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "score"), descending=True)], limit=1)],
        [("key", "integer"), ("title", "string"), ("score", "number")])
    if alias != "score":
        p.nodes[3].expressions[-1].name = alias
        p.nodes[4].order_by[0].expression.name = alias
        p.contract.fields[-1].name = alias
    p.requirements[0].outputs = [alias]
    question = "Show the 1 highest-scored group"
    report, _ = verify_plan(p, schema, question)
    assert any(d.aggregate_binding for d in report.failures)
    fixed, changed = deterministic_repair(p, report, schema, question)
    assert changed and verify_plan(fixed, schema, question)[0].verified
    expected_alias = "avg_score" if alias == "max_score" else alias
    assert execute_sql(fixed, connector, schema)["rows"] == [{"key": 1, "title": "a", expected_alias: 5}]
    assert fixed.requirements[0].outputs == [expected_alias]
    schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["id"]["primary_key"] = False
    report, ctx = verify_plan(p, schema, question)
    assert not repair_ranked_metric_formula(p, schema, ctx, report, question)


@pytest.mark.parametrize("reconstruct", [False, "entity_filter", "disconnected_time", "unrelated_time", "invalid_temporal_join"])
def test_structurally_incomplete_repairs_preserve_requirements_without_copying_failed_graph(reconstruct):
    from agent.reasoning.requirements import RequirementExtractor
    from agent.reasoning.analytical_ir import AnalyticalPlan, Definition
    from agent.verification.constraint_registry import Diagnostic, Status
    p, captured = grouped(), {}
    p.definitions = [Definition(id="declared", text="A stated rule", evidence="A stated rule", origin="question")]
    diagnostics = [Diagnostic(constraint="schema_reference", status=Status.INVALID, reason="Missing immediate input")]
    if reconstruct:
        diagnostics += [Diagnostic(constraint=c, status=Status.INVALID, reason="Missing required operation")
                        for c in (("entity_grain", "question_values") if reconstruct == "entity_filter"
                                  else ("dependency_validity" if reconstruct == "disconnected_time" else "join_relationship", "time_window"))]
        if reconstruct == "invalid_temporal_join": diagnostics.pop(0)
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            assert schema == AnalyticalPlan.model_json_schema()
            return associated_model_json(p, request)
    RequirementExtractor(Provider()).propose("A stated rule. Analyze readings", sql_schema(), previous=p, diagnostics=diagnostics)
    if reconstruct:
        assert "previous_plan" not in captured
        context = captured["reconstruction_context"]
        assert context["requirements"] == p.model_dump(mode="json", exclude_defaults=True)["requirements"]
        assert context["definitions"][0]["text"] == "A stated rule"
    else:
        assert "previous_plan" in captured and "reconstruction_context" not in captured
    assert len(captured["repair_diagnostics"]) == len(diagnostics)
    assert captured["clauses"] and captured["schema"]["sql"]["databases"]


@pytest.mark.parametrize("question,periods", [
    ("Compare this month with the previous month", ["this month", "previous month"]),
    ("Show records from the past 2 days", ["past 2 days"]),
    ("Show all observations", [])])
def test_explicit_period_context_uses_only_inspected_typed_dates(question, periods):
    from agent.reasoning.requirements import RequirementExtractor
    captured, p = {}, grouped()
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(p, request)
    RequirementExtractor(Provider()).propose(question, sql_schema())
    if periods:
        evidence = captured["temporal_evidence"]
        assert evidence["explicit_periods"] == periods
        assert evidence["typed_date_candidates"] == [{"source": {"kind": "sql", "source_id": "synth", "table": "Observations"}, "column": "recorded"}]
        assert "temporal_evidence" not in p.model_dump()
    else:
        assert "temporal_evidence" not in captured


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_explicit_iso_date_constant_is_losslessly_normalized_and_executed(connector, backend):
    from agent.reasoning.requirements import normalize_expression_wire
    from agent.reasoning.analytical_ir import AnalyticalPlan, Node, Expression as E, NamedExpression as N, col, literal
    from test_atlas_v2 import source, plan, execute_sql, execute_frame
    p = plan([source(backend=backend), Node(id="f", kind="filter", inputs=["s"],
        predicate=E(kind="binary", op="ge", args=[col("s", "recorded"), literal("2025-02-01")])),
        Node(id="o", kind="project", inputs=["f"], expressions=[N(name="id", expression=col("f", "id"))])], [("id", "integer")])
    raw = p.model_dump(mode="json", exclude_defaults=True)
    raw["nodes"][1]["predicate"]["args"][1]["kind"] = "date"
    assert normalize_expression_wire(raw) == 1
    normalized = AnalyticalPlan.model_validate(raw)
    assert normalized == p
    result = execute_sql(normalized, connector) if backend == "sql" else execute_frame(normalized)
    assert [row["id"] for row in result["rows"]] == [3, 4]


@pytest.mark.parametrize("constant", ["previous month", "2025-99-99"])
def test_relative_or_invalid_date_constant_is_not_invented(constant):
    from agent.reasoning.requirements import normalize_expression_wire
    raw = {"kind": "date", "value": constant}
    assert normalize_expression_wire(raw) == 0 and raw == {"kind": "date", "value": constant}


@pytest.mark.parametrize("case", ["bound", "compound", "missing_column", "ambiguous_source", "raw_grain"])
def test_planning_metric_bindings_share_verifier_evidence_without_discarding_definitions(case):
    from agent.reasoning.requirements import RequirementExtractor
    captured, p, schema = {}, grouped(), sql_schema()
    definitions = {"volume": "Total volume means SUM(Observations.reading) for each group.",
                   "size": "Average size means AVG(Observations.id) for each group."}
    question = "Compare total volume with the previous month"
    if case == "compound": definitions["volume"] = "Volume means SUM(Observations.reading) / COUNT(Observations.reading)."
    if case == "missing_column": definitions["volume"] = "Volume means SUM(Observations.unavailable)."
    if case == "ambiguous_source": schema["sql"]["databases"]["other"] = deepcopy(schema["sql"]["databases"]["synth"])
    if case == "raw_grain": question = "Show raw individual volume records"
    schema["verified_definitions"] = definitions
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(p, request)
    RequirementExtractor(Provider()).propose(question, schema)
    if case == "bound":
        assert captured["metric_bindings"] == [{"definition": "volume", "source": {"kind": "sql", "source_id": "synth", "table": "Observations"}, "column": "reading", "operator": "sum"}]
    else:
        assert not captured.get("metric_bindings")
    assert captured["schema"]["verified_definitions"] == definitions


@pytest.mark.parametrize("operator,explicit_entity,expected", [("SUM", False, []), ("SUM", True, ["Groups"]), ("AVG", False, ["Groups"]), ("SUM(DISTINCT", False, ["Groups"])])
def test_explicit_period_totals_override_only_additive_metadata_entity_defaults(operator, explicit_entity, expected):
    from agent.verification.entity_grain import requested_entity_sources
    schema = sql_schema()
    formula = "SUM(DISTINCT Observations.reading)" if operator == "SUM(DISTINCT" else operator + "(Observations.reading)"
    schema["verified_definitions"] = {"volume": "Group volume means " + formula + " per group."}
    question = "Compare this month's group volume with the previous month's volume"
    if explicit_entity: question += " for each group"
    assert [source.table for source, _ in requested_entity_sources(schema, question)] == expected


def calendar_equality_candidate(backend="excel", unit="month"):
    from agent.reasoning.analytical_ir import Node, Expression as E, NamedExpression as N, col, literal
    from test_atlas_v2 import source, plan, excel_schema
    current = date.today().replace(day=1, **({"month": 1} if unit == "year" else {}))
    previous = (current - timedelta(days=1)).replace(day=1, **({"month": 1} if unit == "year" else {}))
    nodes = [source(backend=backend)]
    for label, boundary in (("current", current), ("previous", previous)):
        nodes += [Node(id=label, kind="filter", inputs=["s"], predicate=E(kind="binary", op="eq", args=[col("s", "recorded"), literal(boundary.isoformat())])),
                  Node(id=label + "_sum", kind="aggregate", inputs=[label], expressions=[N(name="value", expression=E(kind="aggregate", op="sum", args=[col(label, "reading")]))])]
    nodes.append(Node(id="comparison", kind="join", inputs=["current_sum", "previous_sum"], predicate=literal(True), expressions=[
        N(name=label + "_total", expression=col(label + "_sum", "value")) for label in ("current", "previous")]))
    p = plan(nodes, [("current_total", "number"), ("previous_total", "number")])
    schema = excel_schema() if backend == "excel" else sql_schema()
    question = "Compare this " + unit + "'s reading with the previous " + unit + "'s reading"
    return p, schema, question, current, previous


@pytest.mark.parametrize("unit", ["month", "year"])
def test_calendar_equality_repair_preserves_complete_requested_periods_in_excel(unit):
    import pandas as pd
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.compilation.excel_compiler import DataFrameCompiler
    from agent.verification.plan_verifier import verify_plan
    from agent.verification.compiled_query_verifier import verify_dataframe_artifact
    from agent.verification.result_verifier import verify_result
    from test_atlas_v2 import frame_sources
    p, schema, question, current, previous = calendar_equality_candidate(unit=unit)
    report, _ = verify_plan(p, schema, question)
    assert any("one raw date" in d.reason for d in report.failures)
    original = p.canonical()
    fixed, _ = deterministic_repair(p, report, schema, question)
    assert p.canonical() == original and fixed and verify_plan(fixed, schema, question)[0].verified
    frames = frame_sources()
    frames["Observations"]["recorded"] = pd.to_datetime([current + timedelta(days=9), previous + timedelta(days=9), current + timedelta(days=19), current + timedelta(days=19)])
    artifact = DataFrameCompiler().compile(fixed, schema, question=question)
    verify_dataframe_artifact(artifact, fixed, schema, question=question)
    result = verify_result(fixed, DataFrameCompiler().execute(artifact, frames, schema))
    assert result["rows"] == [{"current_total": 14.0, "previous_total": 6.0}]
    assert "Calendar " + unit + " boundaries are used for period filters." in result["assumptions"]


@pytest.mark.parametrize("blocked", ["wrong_boundary", "fiscal", "explicit_day"])
def test_calendar_equality_repair_never_rounds_dates_or_overrides_business_days(blocked):
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from agent.verification.question_constraints import calendar_period_equalities
    p, schema, question, current, _ = calendar_equality_candidate()
    if blocked == "wrong_boundary": p.nodes[1].predicate.args[1].value = (current + timedelta(days=1)).isoformat()
    if blocked == "fiscal": schema["verified_definitions"] = {"calendar": "Use the fiscal calendar."}
    if blocked == "explicit_day": question = "Show this month's readings on " + current.isoformat() + " exactly"
    report, context = verify_plan(p, schema, question)
    if blocked == "explicit_day":
        assert not list(calendar_period_equalities(context))
    else:
        assert any(d.constraint == "time_window" for d in report.failures)
        fixed, _ = deterministic_repair(p, report, schema, question)
        assert not fixed or not verify_plan(fixed, schema, question)[0].verified
        assert (fixed or p).nodes[1].predicate.args[0].kind == "column"


@pytest.mark.parametrize("rows,correct", [
    ([{"this_month_revenue": 14, "previous_month_revenue": 6}], True),
    ([{"this_month_revenue": 6, "previous_month_revenue": 14}], False),
    ([{"current": 14, "prior": 7}], False),
    ([{"a": 14, "b": 6}], False),
    ([{"current": 14, "previous": 6, "unrequested": 20}], False),
    ([{"period": "2025-01-01", "total": 6}, {"period": "2025-02-01", "total": 14}], True),
    ([{"period": "2025-01-10", "total": 6}, {"period": "2025-02-10", "total": 14}], False)])
def test_period_comparison_oracle_checks_values_and_their_date_associations(rows, correct):
    from scripts.validate_live_restoration import period_comparison_answer_matches
    assert period_comparison_answer_matches(rows, [("2025-01", 6), ("2025-02", 14)], today=date(2025, 2, 15)) is correct


def test_inactive_business_metadata_is_preserved_but_never_verified_for_active_sources():
    from metadata.business_metadata import apply_metadata
    from test_atlas_v2 import excel_schema, frame_sources
    source = {"kind": "excel", "source_id": "retired.csv::CSV", "table": "retired.csv::CSV"}
    envelope = {"version": 4, "metadata": {"keys": [{"source": source, "columns": ["retired_key"]}]}}
    schema = excel_schema()
    with pytest.raises(ValueError, match="unavailable source"):
        apply_metadata(schema, envelope, frame_sources())  # New API metadata must remain strict.
    scoped = apply_metadata(schema, envelope, frame_sources(), allow_inactive=True)
    assert scoped["inactive_business_metadata_sources"] == [source]
    assert scoped["verified_relationships"] == [] and scoped["business_metadata_version"] == 4
    assert envelope["metadata"]["keys"][0]["source"] == source
    bad = {"version": 5, "metadata": {"keys": [{"source": {"kind": "excel", "source_id": "Groups", "table": "Groups"}, "columns": ["nonexistent"]}]}}
    with pytest.raises(ValueError, match="unknown physical column"):
        apply_metadata(schema, bad, frame_sources(), allow_inactive=True)


def test_repair_prompt_compaction_preserves_all_nodes_clauses_and_authoritative_evidence():
    from agent.reasoning.requirements import RequirementExtractor
    from agent.reasoning.analytical_ir import AnalyticalPlan, Definition
    from agent.reasoning.clause_coverage import decompose_question
    from agent.verification.constraint_registry import Diagnostic, Status
    from test_atlas_v2 import source
    question = "Analyze readings"
    schema = sql_schema()
    schema["verified_definitions"] = {"catalog": "An authoritative definition retained exactly in the lookup catalog."}
    previous = grouped()
    previous.question_clauses = decompose_question(question)
    previous.requirements[0].source_clause_ids = [c.id for c in previous.question_clauses]
    previous.definitions = [Definition(id="catalog", origin="metadata", evidence="verified metadata", text=schema["verified_definitions"]["catalog"]),
        Definition(id="unknown", origin="unresolved", evidence="", text="This unresolved text must remain intact.")]
    previous.nodes.extend(source(f"spare_{i}") for i in range(4))
    diagnostics = [Diagnostic(constraint="dependency_validity", status=Status.INVALID, node=f"spare_{i}",
        reason="Disconnected operation cannot contribute to the answer", evidence=[f"Operation spare_{i}: source; inputs=[]"]) for i in range(4)]
    captured = {}
    class Provider:
        def generate_analysis(self, system, payload, canonical):
            assert canonical == AnalyticalPlan.model_json_schema()
            captured.update(json.loads(payload))
            return associated_model_json(grouped(), payload)
    RequirementExtractor(Provider()).propose(question, schema, previous=previous, diagnostics=diagnostics)
    old = captured["previous_plan"]
    assert len(old["nodes"]) == len(previous.nodes) and "question_clauses" not in old
    assert old["requirements"][0]["source_clause_ids"] == [c["id"] for c in captured["clauses"]]
    assert captured["schema"]["verified_definitions"] == schema["verified_definitions"]
    assert old["definitions"][0]["text"] == "" and old["definitions"][1]["text"] == previous.definitions[1].text
    assert previous.definitions[0].text == schema["verified_definitions"]["catalog"]
    compressed = captured["repair_diagnostics"]
    assert len(compressed) == 1
    assert {compressed[0]["node"], *compressed[0]["also_affects_nodes"]} == {f"spare_{i}" for i in range(4)}


def test_model_grammar_keeps_requirement_references_out_of_definition_namespace():
    from agent.reasoning.analytical_ir import AnalyticalPlan, REQUIREMENT_ID_PATTERN
    definitions = AnalyticalPlan.model_json_schema()["$defs"]
    assert definitions["Requirement"]["properties"]["id"]["pattern"] == REQUIREMENT_ID_PATTERN
    for model in ("NamedExpression", "Definition", "OutputField"):
        assert definitions[model]["properties"]["requirements"]["items"]["pattern"] == REQUIREMENT_ID_PATTERN
    for branch in definitions["Node"]["oneOf"]:
        assert branch["properties"]["requirements"]["items"]["pattern"] == REQUIREMENT_ID_PATTERN
        if branch["properties"]["kind"]["enum"] == ["source"]:
            assert branch["properties"]["expressions"]["maxItems"] == 0
            assert branch["properties"]["predicate"] == {"type": "null"}
        if branch["properties"]["kind"]["enum"] == ["join"]:
            projected = branch["properties"]["expressions"]["items"]["properties"]["expression"]
            assert projected["properties"]["kind"]["const"] == "column"
            assert set(projected["required"]) == {"kind", "ref", "name"}
    assert re.fullmatch(REQUIREMENT_ID_PATTERN, "req_1")
    assert not re.fullmatch(REQUIREMENT_ID_PATTERN, "business-definition")
    assert not re.fullmatch(REQUIREMENT_ID_PATTERN, "clause_0123456789abcdef")
    assert AnalyticalPlan.model_validate_json(grouped().model_dump_json()).requirements[0].id == "r"  # Historical IR remains readable.


def test_malformed_join_is_a_repairable_plan_error_not_missing_relationship_evidence():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=col("s", "parent_id"), expressions=[N(name="reading", expression=col("s", "reading"))])], [("reading", "number")])
    report, _ = verify_plan(p, sql_schema())
    failures = [d for d in report.failures if d.constraint == "join_relationship"]
    assert failures and all(d.status.value == "INVALID" for d in failures)
    from agent.reasoning.schema_repairs import complete_bare_join_key
    repaired = p.model_copy(deep=True)
    assert complete_bare_join_key(repaired, sql_schema()) == {"j"}
    assert verify_plan(repaired, sql_schema())[0].verified
    # A bare non-key or multiple FK choices cannot choose a relationship.
    different = p.model_copy(deep=True)
    different.nodes[-1].predicate.name = "reading"
    assert not complete_bare_join_key(different, sql_schema())
    ambiguous = sql_schema()
    ambiguous["sql"]["databases"]["synth"]["relationships"].append({"from_table": "Observations", "from_columns": ["parent_id"], "to_table": "Groups", "to_columns": ["title"]})
    assert not complete_bare_join_key(p.model_copy(deep=True), ambiguous)
    p.nodes[-1].predicate = E(kind="binary", op="eq", args=[col("s", "reading"), col("g", "id")])
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["relationships"] = []
    report, _ = verify_plan(p, schema)
    assert any(d.constraint == "join_relationship" and d.status.value == "UNRESOLVED" for d in report.failures)


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_source_column_declarations_lift_to_explicit_projections_without_changing_rows(connector, backend):
    from agent.reasoning.analytical_ir import NamedExpression as N, col
    from agent.reasoning.schema_repairs import lift_source_projections
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import execute_sql, execute_frame, excel_schema
    p = grouped(backend)
    p.nodes[0].expressions = [N(name="reading", expression=col("s", "reading"))]
    schema = sql_schema() if backend == "sql" else excel_schema()
    assert not verify_plan(p, schema)[0].verified
    assert lift_source_projections(p, schema)
    assert not p.nodes[0].expressions and verify_plan(p, schema)[0].verified
    result = execute_sql(p, connector) if backend == "sql" else execute_frame(p)
    assert {r["bucket"]: (r["total"], r["records"]) for r in result["rows"]} == {"x": (10, 2), "y": (None, 1), None: (10, 1)}


@pytest.mark.parametrize("blocked", ["distinct", "filter", "unknown"])
def test_source_projection_repair_does_not_discard_filters_or_widen_distinct_inputs(blocked):
    from agent.reasoning.analytical_ir import NamedExpression as N, Expression as E, col, literal
    from agent.reasoning.schema_repairs import lift_source_projections
    p = grouped()
    p.nodes[0].expressions = [N(name="reading", expression=col("s", "reading"))]
    if blocked == "distinct": p.nodes[1].duplicates = "distinct"
    if blocked == "filter": p.nodes[0].predicate = E(kind="binary", op="gt", args=[col("s", "reading"), literal(5)])
    if blocked == "unknown": p.nodes[0].expressions[0].expression.name = "unavailable"
    before = p.canonical()
    assert not lift_source_projections(p, sql_schema())
    assert p.canonical() == before


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_qualified_grouping_reference_becomes_an_explicit_typed_projection(connector, backend):
    from agent.reasoning.schema_repairs import normalize_group_references
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import execute_sql, execute_frame, excel_schema
    p = grouped(backend)
    aggregate = p.nodes[-1]
    aggregate.expressions = [e for e in aggregate.expressions if e.name != "bucket"]
    aggregate.group_by = aggregate.grain = ["s.bucket"]
    schema = sql_schema() if backend == "sql" else excel_schema()
    assert not verify_plan(p, schema)[0].verified
    assert normalize_group_references(p, schema) == {"a"}
    assert verify_plan(p, schema)[0].verified
    rows = (execute_sql(p, connector) if backend == "sql" else execute_frame(p))["rows"]
    assert {r["bucket"]: (r["total"], r["records"]) for r in rows} == {"x": (10, 2), "y": (None, 1), None: (10, 1)}


def test_explicit_grouping_label_is_restored_to_contract_without_exposing_unrequested_keys(connector):
    from agent.reasoning.schema_repairs import restore_requested_group_contract
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import execute_sql
    p = grouped()
    p.contract.fields = [field for field in p.contract.fields if field.name != "bucket"]
    _, ctx = verify_plan(p, sql_schema())
    assert not restore_requested_group_contract(p.model_copy(deep=True), ctx, "Analyze readings")
    assert restore_requested_group_contract(p, ctx, "Show total reading and record count for each bucket") == {"a"}
    assert verify_plan(p, sql_schema())[0].verified
    assert {r["bucket"]: r["total"] for r in execute_sql(p, connector)["rows"]} == {"x": 10, "y": None, None: 10}


@pytest.mark.parametrize("display_metric", [True, False])
def test_explicit_ranking_dimension_overrides_metric_entity_name_and_repairs_node_group_tokens(connector, display_metric):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.schema_repairs import normalize_group_references
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.entity_grain import metadata_entity_sources
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["g", "g"], grain=["title"], expressions=[
            N(name="score", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="rank", kind="sort", inputs=["a"], expressions=[N(name="score", expression=col("a", "score"))],
             order_by=[Order(expression=col("a", "score"), descending=True)], limit=1)],
        [("title", "string"), ("score", "number")])
    schema = sql_schema()
    if not display_metric:
        p.contract.fields = [field for field in p.contract.fields if field.name != "score"]
    schema["verified_definitions"] = {"group-reading": "Group reading means AVG(Observations.reading) per group."}
    question = "Which title has the highest average group reading?"
    assert metadata_entity_sources(schema, question) == []
    assert metadata_entity_sources(schema, "Show average group reading")
    uncertain = p.model_copy(deep=True)
    uncertain.nodes[-2].group_by = ["unknown"]
    assert not normalize_group_references(uncertain, schema, question)
    assert not normalize_group_references(p.model_copy(deep=True), schema, "Analyze readings")
    fixed, _ = deterministic_repair(p, verify_plan(p, schema, question)[0], schema, question)
    assert fixed and verify_plan(fixed, schema, question)[0].verified
    assert execute_sql(fixed, connector, schema)["rows"] == ([{"title": "a", "score": 5}] if display_metric else [{"title": "a"}])
    # A per-entity aggregate followed by displaying its label is a different
    # analysis when that label is not a certified unique entity key.
    wrong = fixed.model_copy(deep=True)
    join = next(node for node in wrong.nodes if node.kind == "join")
    aggregate = next(node for node in wrong.nodes if node.kind == "aggregate")
    join.expressions.append(N(name="key", expression=col("g", "id")))
    aggregate.expressions.append(N(name="key", expression=col(join.id, "key")))
    aggregate.group_by.append("key")
    aggregate.grain.append("key")
    assert any(d.constraint == "question_operations" and "requested dimension grain" in d.reason
               for d in verify_plan(wrong, schema, question)[0].failures)


@pytest.mark.parametrize("question,entity", [
    ("Show the top 1 groups by average reading", "Groups"),
    ("Which title has the highest average group reading?", None),
])
def test_planning_context_preserves_explicit_entity_keys_without_overriding_ranked_dimensions(question, entity):
    from agent.reasoning.requirements import RequirementExtractor
    schema = sql_schema()
    schema["verified_definitions"] = {"group-reading": "Group reading means AVG(Observations.reading) per group."}
    class Provider:
        def generate_analysis(self, system, payload, output_schema):
            decoded = json.loads(payload)
            assert decoded["selection_evidence"][0]["operation"] == "sort_limit"
            assert decoded["selection_evidence"][0]["count"] == 1
            evidence = decoded.get("entity_grain_evidence", [])
            if entity:
                assert len(evidence) == 1 and evidence[0]["source"]["table"] == entity
                assert evidence[0]["inspected_unique_keys"] == [["id"]]
            else:
                assert not evidence
                assert decoded["dimension_grain_evidence"][0]["column"] == "title"
            return associated_model_json(grouped(), payload)
    RequirementExtractor(Provider()).propose(question, schema)


@pytest.mark.parametrize("condition", [None, "positive", "not_positive", "or_true"])
def test_boolean_projection_and_predicate_keep_three_valued_logic_across_dialects(connector, condition):
    import sqlglot
    from sqlglot import exp
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), Node(id="b", kind="project", inputs=["s"], expressions=[
        N(name="id", expression=col("s", "id")),
        N(name="positive", expression=E(kind="binary", op="gt", args=[col("s", "reading"), literal(5)]))])],
        [("id", "integer"), ("positive", "boolean")])
    if condition:
        predicate = col("b", "positive")
        if condition == "not_positive": predicate = E(kind="unary", op="not", args=[predicate])
        if condition == "or_true": predicate = E(kind="binary", op="or", args=[predicate, literal(True)])
        p.nodes.append(Node(id="f", kind="filter", inputs=["b"], predicate=predicate, requirements=["r"]))
        p.output = "f"
    expected = {1: False, 2: True, 3: None, 4: True}
    if condition == "positive": expected = {2: True, 4: True}
    if condition == "not_positive": expected = {1: False}
    assert {r["id"]: r["positive"] for r in execute_sql(p, connector)["rows"]} == expected
    for dialect in ("mssql", "mysql"):
        schema = sql_schema(dialect)
        artifact = SQLCompiler().compile(p, schema)
        verify_sql_artifact(artifact, p, schema)
        tree = sqlglot.parse_one(artifact.query.sql, read="tsql" if dialect == "mssql" else dialect)
        if dialect == "mssql":
            assert any(isinstance(c.this, exp.Case) and c.to.sql() == "BIT" for c in tree.find_all(exp.Cast))
            if condition:
                where = next(tree.find_all(exp.Where))
                assert list(where.find_all(exp.EQ))  # BIT values are tested against 1.


def test_mssql_calendar_truncation_uses_native_datetrunc_and_requires_inspected_version():
    import sqlglot
    from sqlglot import exp
    from agent.compilation.dialect_registry import CapabilityError
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["month"], grain=["month"], expressions=[
        N(name="month", expression=E(kind="date", op="date_trunc", unit="month", args=[col("s", "recorded")])),
        N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])],
        [("month", "datetime"), ("total", "number")])
    schema = sql_schema("mssql")
    schema["sql"]["databases"]["synth"]["server_version"] = "16.0.1000.6"
    artifact = SQLCompiler().compile(p, schema)
    verify_sql_artifact(artifact, p, schema)
    tree = sqlglot.parse_one(artifact.query.sql, read="tsql")
    assert len(list(tree.find_all(exp.TimestampTrunc))) == 2
    assert "DATE_TRUNC" not in artifact.query.sql and "DATETRUNC(MONTH," in artifact.query.sql
    for version in (None, "15.0.1000.0"):
        schema["sql"]["databases"]["synth"]["server_version"] = version
        with pytest.raises((ValueError, CapabilityError)):
            SQLCompiler().compile(p, schema)


@pytest.mark.parametrize("binding", ["j.title", "j.id", "j.unknown", "missing.title", "distinct"])
def test_qualified_grouping_can_restore_only_one_inspected_lossless_binding(connector, binding):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.reasoning.schema_repairs import normalize_group_references
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=[binding], grain=[binding],
            expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "reading")]))])],
        [("title", "string"), ("total", "number")])
    if binding == "distinct":
        p.nodes[-1].group_by = p.nodes[-1].grain = ["j.title"]
        p.nodes[-2].duplicates = "distinct"
    schema = sql_schema()
    report, _ = verify_plan(p, schema)
    if binding != "j.title":
        before = p.canonical()
        assert not normalize_group_references(p, schema)
        assert p.canonical() == before
        return
    fixed, affected = deterministic_repair(p, report, schema)
    assert fixed and {"j", "a"} <= affected
    assert verify_plan(fixed, schema)[0].verified
    assert {r["title"]: r["total"] for r in execute_sql(fixed, connector)["rows"]} == {"a": 10, "b": None}


def test_group_node_token_and_dropped_output_repair_require_proven_grain(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.schema_repairs import repair_group_node_identifiers, restore_declared_output_columns
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source("g", "Groups"), source(), Node(id="j", kind="join", inputs=["g", "s"],
        predicate=E(kind="binary", op="eq", args=[col("g", "id"), col("s", "parent_id")]),
        expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["j", "key", "title"], grain=["j", "key", "title"], nulls="ignore",
            expressions=[N(name="key", expression=col("j", "key")), N(name="title", expression=col("j", "title")), N(name="score", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="rank", kind="sort", inputs=["a"], expressions=[N(name="score", expression=col("a", "score"))],
            order_by=[Order(expression=col("a", "score"), descending=True)], limit=1)],
        [("title", "string"), ("score", "number")])
    question = "Show top 1 groups by mean reading"
    schema = sql_schema()
    uncertain = sql_schema()
    uncertain["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["id"]["primary_key"] = False
    assert not repair_group_node_identifiers(p.model_copy(deep=True), uncertain, question)
    assert repair_group_node_identifiers(p, schema, question) == {"a"}
    _, ctx = verify_plan(p, schema, question)
    assert restore_declared_output_columns(p, ctx) == {"rank"}
    assert verify_plan(p, schema, question)[0].verified
    assert execute_sql(p, connector)["rows"] == [{"title": "a", "score": 5}]


@pytest.mark.parametrize("blocked", [None, "boolean_contract", "distinct"])
@pytest.mark.parametrize("count", [1, 2])
def test_join_predicate_key_projection_and_hidden_lookup_key_are_repaired_only_safely(connector, blocked, count):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, OutputField, col
    from agent.reasoning.schema_repairs import repair_join_key_projections
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    first = E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")])
    last = E(kind="binary", op="eq", args=[col("rank", "id"), col("g", "id")])
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"], predicate=first,
        expressions=[N(name="id", expression=first.model_copy(deep=True)), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["id"], grain=["id"], expressions=[
            N(name="id", expression=col("j", "id")), N(name="score", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="rank", kind="sort", inputs=["a"], expressions=[N(name="score", expression=col("a", "score"))],
             order_by=[Order(expression=col("a", "score"), descending=True)], limit=count),
        Node(id="o", kind="join", inputs=["rank", "g"], predicate=last,
             expressions=[N(name="id", expression=last.model_copy(deep=True)), N(name="score", expression=col("rank", "score")), N(name="title", expression=col("g", "title"))])],
        [("title", "string"), ("score", "number")])
    schema, question = sql_schema(), f"Show top {count} groups by mean reading"
    if blocked == "boolean_contract":
        p.contract.fields.append(OutputField(name="id", dtype="boolean", requirements=["r"]))
        assert not repair_join_key_projections(p, schema, question)
        assert p.nodes[2].expressions[0].expression.kind == "binary"
        return
    if blocked == "distinct": p.nodes[4].duplicates = "distinct"
    fixed, affected = deterministic_repair(p, verify_plan(p, schema, question)[0], schema, question)
    if blocked:
        assert not fixed or not verify_plan(fixed, schema, question)[0].verified
        return
    assert fixed and {"j", "rank", "o"} <= affected
    assert verify_plan(fixed, schema, question)[0].verified
    assert execute_sql(fixed, connector)["rows"] == ([{"title": "a", "score": 5}] if count == 1 else [{"title": "a", "score": 5}, {"title": "b", "score": None}])


@pytest.mark.parametrize("host,port,expected", [("dbhost", 0, 1433), (r"dbhost\INSTANCE", 0, None),
    (r"lpc:.\INSTANCE", 0, None), (r"dbhost\INSTANCE", 1500, 1500)])
def test_sql_server_named_instance_does_not_receive_an_unrequested_tcp_port(monkeypatch, host, port, expected):
    import connectors.sqlalchemy_connector as module
    captured = {}
    def create(url, **options):
        captured["url"] = url
        return object()
    monkeypatch.setattr(module, "create_engine", create)
    module.SQLAlchemyConnector(host, port, "", "", "fixture", dialect="mssql")
    assert captured["url"].port == expected
    assert captured["url"].query["Trusted_Connection"] == "yes"


def test_optional_memory_telemetry_tracks_pressure_without_changing_budgets(monkeypatch):
    import agent.runtime.execution_budget as runtime
    snapshots = iter([{"available_ram_bytes": 500, "ram_load_percent": 60},
                      {"available_ram_bytes": 100, "ram_load_percent": 90}, {}])
    monkeypatch.setattr(runtime, "memory_snapshot", lambda: next(snapshots))
    budget = ExecutionBudget()
    for name in ("schema_discovery", "structured_planning", "sql_execution"):
        with budget.stage(name):
            budget.check()
    assert budget.resource_metrics == {"minimum_available_ram_bytes": 100, "peak_ram_load_percent": 90}
    assert budget.reasoning_calls == 0 and budget.sql_calls == 0 and budget.deadline == float("inf")
    assert set(budget.stages) == {"schema_discovery", "structured_planning", "sql_execution"}


def test_ranking_policy_clarification_uses_current_metadata_and_preserves_supplied_priority():
    from agent.reasoning.deterministic_planner import resolve_deterministic
    schema = sql_schema()
    schema["verified_definitions"] = {
        "quality": "Group quality means AVG(Observations.reading).",
        "throughput": "Group throughput means COUNT(Observations.id).",
        "historical-quality": "Historical quality trend means a change in group quality over time."}
    question = "Rank groups using group quality and group throughput"
    decision = resolve_deterministic(question, schema)
    assert decision.questions and decision.strategy == "ranking_policy_clarification" and decision.plan is None
    assert not resolve_deterministic(question, schema, history=[{"role": "user", "content": "Quality first, throughput second"}]).questions
    assert not resolve_deterministic("Rank groups using group quality then group throughput", schema).questions
    assert not resolve_deterministic("Rank groups by ratio of group quality and group throughput", schema).questions
    assert not resolve_deterministic("Rank groups by group quality and unknown measure", schema).questions
    assert not resolve_deterministic("Rank groups using group quality and group quality", schema).questions
    schema["verified_definitions"]["priority"] = "Rank by group quality then group throughput."
    assert not resolve_deterministic(question, schema).questions


def test_material_ranking_policy_ambiguity_never_calls_models_or_executes():
    from agent.reasoning.engine import ReasoningEngine
    schema = sql_schema()
    schema["verified_definitions"] = {
        "quality": "Group quality means AVG(Observations.reading).",
        "throughput": "Group throughput means COUNT(Observations.id)."}
    class NoInference:
        def generate_analysis(self, *args):
            raise AssertionError("Unspecified ranking priorities need evidence, not inference")
    response, result, metrics = ReasoningEngine(NoInference()).run("Rank groups using group quality and group throughput", schema, {}, {})
    assert response.answer and result["rows"] == [] and not result.get("clarification") and result["verification"]["status"] == "UNRESOLVED"
    assert metrics["workflow_state"] == "UNRESOLVED" and "?" not in response.answer
    assert metrics["model_calls"] == 0 and metrics["planning_strategy"] == "ranking_policy_clarification"


def test_question_literals_are_proposed_as_unbound_hints_and_still_require_verification():
    from agent.reasoning.requirements import RequirementExtractor
    from agent.reasoning.analytical_ir import AnalyticalPlan
    from agent.verification.plan_verifier import verify_plan
    question = "Show bucket totals in 'x' with total reading above 4"
    captured = {}
    class Provider:
        def generate_analysis(self, system, payload, schema):
            captured.update(json.loads(payload))
            assert schema == AnalyticalPlan.model_json_schema()
            return associated_model_json(grouped(), payload)  # Deliberately omits both predicates.
    p = RequirementExtractor(Provider()).propose(question, sql_schema())
    assert {(h["operator"], h["value"]) for h in captured["unbound_question_filters"]} == {("eq", "x"), ("gt", 4)}
    assert all(h["column_binding"] == "unresolved" for h in captured["unbound_question_filters"])
    assert any(d.constraint == "question_values" for d in verify_plan(p, sql_schema(), question)[0].failures)


@pytest.mark.parametrize("notation", ["1,000", "1e3"])
def test_complete_numeric_notation_is_not_mistaken_for_a_prefix_literal(notation):
    from agent.verification.question_constraints import _numeric_facts, _token
    facts = list(_numeric_facts("Show readings above " + notation))
    assert len(facts) == 1 and facts[0][2] == _token(Decimal(notation.replace(",", "")))
    assert facts[0][2] != _token(1)


def test_large_integer_filter_evidence_preserves_exact_user_value():
    from agent.verification.question_constraints import question_filter_hints
    hints = question_filter_hints("Find readings above 9007199254740993", sql_schema())
    assert hints[0]["value"] == 9007199254740993 and isinstance(hints[0]["value"], int)


def test_calendar_breakdown_is_explicit_in_model_context_and_cannot_be_omitted():
    from agent.reasoning.requirements import RequirementExtractor
    from agent.verification.plan_verifier import verify_plan
    captured = {}
    class Provider:
        def generate_analysis(self, system, payload, schema):
            captured.update(json.loads(payload))
            return associated_model_json(grouped(), payload)
    question = "Show monthly reading totals"
    p = RequirementExtractor(Provider()).propose(question, sql_schema())
    assert captured["calendar_breakdown"]["unit"] == "month"
    assert captured["calendar_breakdown"]["requires_full_calendar_period"] is True
    assert captured["calendar_breakdown"]["typed_date_candidates"][0]["column"] == "recorded"
    assert any(d.constraint == "time_window" and "absent" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)


def test_month_number_alone_is_not_a_calendar_period_but_year_and_month_are():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["month"], grain=["month"], expressions=[
        N(name="month", expression=E(kind="date", op="date_part", unit="month", args=[col("s", "recorded")])),
        N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])], [("month", "integer"), ("total", "number")])
    question = "Show monthly reading totals"
    assert any(d.constraint == "time_window" and "absent" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)
    p.nodes[-1].expressions.insert(0, N(name="year", expression=E(kind="date", op="date_part", unit="year", args=[col("s", "recorded")]), requirements=["r"]))
    p.nodes[-1].group_by.insert(0, "year")
    p.nodes[-1].grain.insert(0, "year")
    p.contract.fields.insert(0, p.contract.fields[0].model_copy(update={"name": "year"}))
    assert verify_plan(p, sql_schema(), question)[0].verified


def test_each_entity_report_preserves_entities_without_facts(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source("g", "Groups"), source(), Node(id="j", kind="join", inputs=["g", "s"],
        predicate=E(kind="binary", op="eq", args=[col("g", "id"), col("s", "parent_id")]),
        expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["key", "title"], grain=["key", "title"], nulls="ignore",
            expressions=[N(name="key", expression=col("j", "key")), N(name="title", expression=col("j", "title")), N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "reading")]))]),
        Node(id="o", kind="project", inputs=["a"], expressions=[N(name="title", expression=col("a", "title")), N(name="total", expression=col("a", "total"))])],
        [("title", "string"), ("total", "number")])
    question = "Calculate total reading for each group"
    assert any(d.constraint == "missing_preservation" for d in verify_plan(p, sql_schema(), question)[0].failures)
    p.nodes[2].join_type = "left"
    assert verify_plan(p, sql_schema(), question)[0].verified
    assert {r["title"]: r["total"] for r in execute_sql(p, connector)["rows"]} == {"a": 10, "b": None, "c": None}


def test_fact_groups_alone_cannot_establish_the_complete_entity_roster(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["parent_id"], grain=["parent_id"],
        expressions=[N(name="parent_id", expression=col("s", "parent_id")), N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])],
        [("parent_id", "integer"), ("total", "number")])
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.reasoning.schema_repairs import preserve_entity_roster
    from test_atlas_v2 import execute_sql
    question = "Calculate total reading for each group"
    report, _ = verify_plan(p, sql_schema(), question)
    assert any(d.constraint == "missing_preservation" for d in report.failures)
    repaired, changed = deterministic_repair(p, report, sql_schema(), question)
    assert changed and verify_plan(repaired, sql_schema(), question)[0].verified
    assert {r["parent_id"]: r["total"] for r in execute_sql(repaired, connector)["rows"]} == {1: 10, 2: None, 3: None}
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["relationships"] = []
    report, ctx = verify_plan(p, schema, question)
    assert not preserve_entity_roster(p, schema, ctx, report, question)


def test_inner_lookup_preserves_every_entity_only_with_nonnullable_complete_fk():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="id", expression=col("s", "id")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["id"], grain=["id"], expressions=[
            N(name="id", expression=col("j", "id")), N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "reading")]))])],
        [("id", "integer"), ("total", "number")])
    schema = sql_schema()
    question = "Calculate total reading for each observation"
    assert any(d.constraint == "missing_preservation" for d in verify_plan(p, schema, question)[0].failures)
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["parent_id"]["nullable"] = False
    assert verify_plan(p, schema, question)[0].verified


def test_declared_entity_reports_preserve_roster_and_complete_keys(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.entity_grain import metadata_entity_sources
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    schema = sql_schema()
    schema["verified_definitions"] = {"quality": "Group quality means AVG(Observations.reading) per group."}
    question = "Compare group quality with group totals"
    assert metadata_entity_sources(schema, question)[0][0].table == "Groups"
    for other in ("Compare quality", "Show raw group records", "Compare group quality by bucket", "Show monthly group quality"):
        assert not metadata_entity_sources(schema, other)
    p = plan([source("g", "Groups"), source(), Node(id="j", kind="join", inputs=["g", "s"],
        predicate=E(kind="binary", op="eq", args=[col("g", "id"), col("s", "parent_id")]),
        expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["key", "title"], grain=["key", "title"], nulls="ignore",
            expressions=[N(name="key", expression=col("j", "key")), N(name="title", expression=col("j", "title")), N(name="quality", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="out", kind="project", inputs=["a"], expressions=[N(name="title", expression=col("a", "title")), N(name="quality", expression=col("a", "quality"))])],
        [("title", "string"), ("quality", "number")])
    assert any(d.constraint == "missing_preservation" for d in verify_plan(p, schema, question)[0].failures)
    p.nodes[2].join_type = "left"
    assert verify_plan(p, schema, question)[0].verified
    assert {r["title"]: r["quality"] for r in execute_sql(p, connector, schema)["rows"]} == {"a": 5, "b": None, "c": None}
    p.nodes[3].group_by = p.nodes[3].grain = ["title"]
    p.nodes[3].expressions = p.nodes[3].expressions[1:]
    assert any(d.constraint == "entity_grain" for d in verify_plan(p, schema, question)[0].failures)


def test_request_elapsed_includes_completed_schema_and_queue_time(connector):
    from agent.reasoning.engine import ReasoningEngine
    from agent.runtime.execution_budget import active_budget
    budget = ExecutionBudget()
    budget.started -= 12
    token = active_budget.set(budget)
    try:
        _, result, metrics = ReasoningEngine(object()).run("count rows in Observations", sql_schema(), {"synth": connector}, {})
    finally:
        active_budget.reset(token)
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["total_seconds"] >= 12 and metrics["engine_seconds"] < 12


def test_sqlite_nullable_primary_keys_are_not_claimed_unique(tmp_path, monkeypatch):
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from agent.reasoning.deterministic_planner import verified_keys
    path = tmp_path / "key-proof.db"
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE RowKeys (entry INTEGER PRIMARY KEY, value REAL);
            CREATE TABLE TextKeys (entry TEXT PRIMARY KEY, value REAL);
            CREATE TABLE PairKeys (a TEXT, b TEXT, PRIMARY KEY(a,b));
            CREATE TABLE FirmKeys (a TEXT NOT NULL, b TEXT NOT NULL, PRIMARY KEY(a,b));
            INSERT INTO TextKeys VALUES(NULL,1),(NULL,2);
            INSERT INTO PairKeys VALUES(NULL,'x'),(NULL,'x');''')
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="keys")
    try:
        tables = connector.get_schema_metadata()["tables"]
        assert verified_keys(tables["RowKeys"]) == [["entry"]]
        assert not tables["RowKeys"]["columns"]["entry"]["nullable"]
        assert not verified_keys(tables["TextKeys"])
        assert not verified_keys(tables["PairKeys"])
        assert verified_keys(tables["FirmKeys"]) == [["a", "b"]]
    finally:
        connector.close()


def test_entity_ranking_rejects_global_count_and_repeated_fact_rows():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    question = "Which group has the most observations?"
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"],
        expressions=[N(name="records", expression=E(kind="aggregate", op="count"))]),
        Node(id="ranked", kind="sort", inputs=["a"], limit=1,
            order_by=[Order(expression=col("a", "records"), descending=True)])], [("records", "integer")])
    assert any(d.constraint == "entity_grain" for d in verify_plan(p, sql_schema(), question)[0].failures)
    aggregate = p.nodes[1]
    aggregate.expressions.insert(0, N(name="parent_id", expression=col("s", "parent_id")))
    aggregate.group_by = aggregate.grain = ["parent_id"]
    p.contract.fields.insert(0, p.contract.fields[0].model_copy(update={"name": "parent_id"}))
    assert verify_plan(p, sql_schema(), question)[0].verified
    # Joining the grouped totals back onto individual facts repeats entities.
    p.nodes.insert(2, Node(id="repeated", kind="join", inputs=["s", "a"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("a", "parent_id")]),
        expressions=[N(name="parent_id", expression=col("s", "parent_id")), N(name="records", expression=col("a", "records"))]))
    p.nodes[-1].inputs = ["repeated"]
    p.nodes[-1].order_by[0].expression.ref = "repeated"
    assert any(d.constraint == "entity_grain" for d in verify_plan(p, sql_schema(), question)[0].failures)


def test_wrong_join_keys_use_model_repair_when_metadata_already_establishes_a_path():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "id"), col("g", "id")]),
        expressions=[N(name="value", expression=col("s", "reading"))])], [("value", "number")])
    report, _ = verify_plan(p, sql_schema())
    diagnostic = next(d for d in report.failures if d.constraint == "join_relationship")
    assert diagnostic.status.value == "INVALID" and "inspected" in diagnostic.reason
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["relationships"] = []
    report, _ = verify_plan(p, schema)
    assert next(d for d in report.failures if d.constraint == "join_relationship").status.value == "UNRESOLVED"


@pytest.mark.parametrize("hide_metric", [False, True])
def test_entity_name_ranking_retains_inspected_identity_without_extra_model_calls(connector, hide_metric):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="id", expression=col("s", "parent_id")), N(name="id", expression=col("g", "id")),
                    N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["title"], grain=["title"],
            expressions=[N(name="title", expression=col("j", "title")),
                         N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="ranked", kind="sort", inputs=["a"], limit=2,
             order_by=[Order(expression=col("a", "mean"), descending=True)])], [("title", "string"), ("mean", "number")])
    if hide_metric:
        p.contract.fields = p.contract.fields[:1]
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    selected, result, metrics = ReasoningEngine(Provider()).run("Show the top 2 groups by mean reading", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert result["rows"] == ([{"title": "a"}, {"title": "b"}] if hide_metric else [{"title": "a", "mean": 5}, {"title": "b", "mean": None}])
    assert metrics["reasoning_model_calls"] == 1 and metrics["tot_branches"] == 0
    assert set(next(n for n in selected.nodes if n.id == "a").group_by) == {"title", "id"}


def test_live_ranking_oracle_checks_identity_order_and_optional_scores(tmp_path, monkeypatch):
    from scripts import validate_live_restoration as live
    monkeypatch.setattr(live, "DIRECTORY", tmp_path)
    path = live.prepare()
    with sqlite3.connect(path) as db:
        assert live.ranking_answer_matches(8, [{"city": "Summit"}], db)
        assert not live.ranking_answer_matches(8, [{"city": "Cedar"}], db)
        assert not live.ranking_answer_matches(8, [{"city": "Summit", "score": -1}], db)
        winners = db.execute("SELECT r.location,AVG(v.customer_score) FROM Restaurants r JOIN CustomerReviews v USING(restaurant_id) GROUP BY r.restaurant_id ORDER BY AVG(v.customer_score) DESC LIMIT 10").fetchall()
        assert live.ranking_answer_matches(6, winners, db)
        assert not live.ranking_answer_matches(6, winners[::-1], db)
        assert not live.ranking_answer_matches(6, winners[:9], db)
        assert not live.ranking_answer_matches(6, [(r[1],) for r in winners], db)


def test_live_entity_oracle_preserves_required_metrics_and_exact_entity_sets(tmp_path, monkeypatch):
    from scripts import validate_live_restoration as live
    monkeypatch.setattr(live, "DIRECTORY", tmp_path)
    with sqlite3.connect(live.prepare()) as db:
        query = next(q for n, _, q in live.CASES if n == 11)
        rows = db.execute(query).fetchall()
        assert live.entity_answer_matches(11, [(r[0],) for r in rows], db)
        assert live.entity_answer_matches(11, rows, db)
        assert not live.entity_answer_matches(11, rows[:-1], db)
        assert not live.entity_answer_matches(11, [(r[0], -1) for r in rows], db)
        totals = db.execute("SELECT r.restaurant_id,SUM(s.net_amount) FROM Restaurants r LEFT JOIN RestaurantSales s USING(restaurant_id) GROUP BY r.restaurant_id").fetchall()
        assert live.entity_answer_matches(15, totals, db)
        assert not live.entity_answer_matches(15, [(r[0],) for r in totals], db)
        assert not live.entity_answer_matches(15, [(r[0], 0 if r[1] is None else r[1]) for r in totals], db)
        identities = dict(db.execute("SELECT restaurant_name,restaurant_id FROM Restaurants"))
        compared = [(identities[name], sales, score) for name, sales, score in db.execute(next(q for n, _, q in live.CASES if n == 22))]
        assert live.entity_answer_matches(22, compared, db)
        assert not live.entity_answer_matches(22, [(row[0],) for row in compared], db)
        assert not live.entity_answer_matches(22, [(row[0], row[1]) for row in compared], db)
        assert not live.entity_answer_matches(22, [(row[0], row[1], -1) for row in compared], db)
        missing = db.execute(next(q for n, _, q in live.CASES if n == 23)).fetchall()
        assert live.entity_answer_matches(23, [(identities[name],) for name, in missing], db)
        assert not live.entity_answer_matches(23, [(1,)], db)


def test_enriched_result_oracle_checks_extra_fields_and_never_drops_requested_metrics(tmp_path, monkeypatch):
    from scripts import validate_live_restoration as live
    monkeypatch.setattr(live, "DIRECTORY", tmp_path)
    with sqlite3.connect(live.prepare()) as db:
        core = db.execute(next(q for n, _, q in live.CASES if n == 20)).fetchall()
        details = dict((name, (key, city)) for name, key, city in db.execute("SELECT restaurant_name,restaurant_id,city FROM Restaurants"))
        full = [(*row, *details[row[0]]) for row in core]
        assert live.enriched_answer_matches(20, core, db)
        assert live.enriched_answer_matches(20, full, db)
        assert not live.enriched_answer_matches(20, full[:-1], db)
        assert not live.enriched_answer_matches(20, [(*row[:-1], "incorrect city") for row in full], db)
        assert not live.enriched_answer_matches(20, [(*row[:4], -1, row[-1]) for row in full], db)
        assert not live.enriched_answer_matches(20, [(row[0], *row[2:]) for row in full], db)
        assert not live.enriched_answer_matches(20, [(row[0], row[1], -1, *row[3:]) for row in full], db)


def test_disconnected_requested_metrics_share_a_verified_aggregation_scan(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="sum", kind="aggregate", inputs=["s"],
        expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))]),
        Node(id="count", kind="aggregate", inputs=["s"], expressions=[N(name="records", expression=E(kind="aggregate", op="count"))])],
        [("total", "number"), ("records", "integer")], output="sum")
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    selected, result, metrics = ReasoningEngine(Provider()).run("Sum reading from Observations; count rows in Observations", sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"total": 20, "records": 4}]
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["reasoning_model_calls"] == 1 and metrics["tot_branches"] == 0
    assert len([n for n in selected.nodes if n.kind == "aggregate"]) == 1
    from agent.reasoning.graph_builder import fuse_output_aggregates
    incompatible = p.model_copy(deep=True)
    incompatible.nodes[-1].duplicates = "distinct"
    assert not fuse_output_aggregates(incompatible)


def test_unknown_output_reference_binds_only_a_unique_contract_matching_sink(connector):
    from agent.reasoning.engine import ReasoningEngine
    from agent.reasoning.requirements import normalize_output_reference
    p = grouped()
    class Provider:
        def generate_analysis(self, system, payload, schema):
            proposal = json.loads(associated_model_json(p, payload))
            proposal["output"] = "undeclared_node"
            return json.dumps(proposal)
    selected, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and selected.output == "a"
    assert metrics["reasoning_model_calls"] == 1 and metrics["wire_normalizations"] == 1
    ambiguous = p.model_dump(mode="json")
    ambiguous["nodes"].append({**ambiguous["nodes"][-1], "id": "another_sink"})
    ambiguous["output"] = "undeclared_node"
    assert not normalize_output_reference(ambiguous)
    incomplete = p.model_dump(mode="json")
    incomplete["output"] = "undeclared_node"
    incomplete["contract"]["fields"].append({"name": "missing_metric"})
    assert not normalize_output_reference(incomplete)


def test_malformed_graph_repairs_receive_the_previous_proposal_without_logging_it(connector, caplog):
    from agent.reasoning.engine import ReasoningEngine
    p = grouped()
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            context = json.loads(payload)
            self.calls += 1
            proposal = json.loads(associated_model_json(p, payload))
            if self.calls == 1:
                proposal["nodes"].append(proposal["nodes"][-1])
            else:
                assert len(context["previous_plan"]["nodes"]) == 3
                assert "Duplicate node identifiers" in context["repair_diagnostics"][0]["reason"]
            return json.dumps(proposal)
    _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["reasoning_model_calls"] == 2 and metrics["malformed_proposals"] == 1


def test_reused_source_and_join_ids_require_one_fully_verified_binding(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["g", "s"],
        predicate=E(kind="binary", op="eq", args=[col("g", "id"), col("s", "parent_id")]),
        expressions=[N(name="id", expression=col("g", "id")), N(name="title", expression=col("g", "title")),
                     N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["title"], grain=["title"],
            expressions=[N(name="title", expression=col("j", "title")), N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "reading")]))]),
        Node(id="ranked", kind="sort", inputs=["a"], limit=2,
            order_by=[Order(expression=col("a", "total"), descending=True)])], [("title", "string"), ("total", "number")])
    class Provider:
        def generate_analysis(self, system, payload, schema):
            wire = json.loads(associated_model_json(p, payload))
            for node in wire["nodes"]:
                if node["id"] == "j":
                    node["id"] = "s"
                node["inputs"] = ["s" if dep == "j" else dep for dep in node["inputs"]]
                def rename(value):
                    if isinstance(value, dict):
                        if value.get("kind") == "column" and value.get("ref") == "j":
                            value["ref"] = "s"
                        for child in value.values(): rename(child)
                    elif isinstance(value, list):
                        for child in value: rename(child)
                rename(node)
            return json.dumps(wire)
    selected, result, metrics = ReasoningEngine(Provider()).run("Show the top 2 groups by total reading", sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"title": "a", "total": 10}, {"title": "b", "total": None}]
    assert result["verification"]["status"] == "VERIFIED"
    assert len({n.id for n in selected.nodes}) == len(selected.nodes)
    assert metrics["reasoning_model_calls"] == 1 and metrics["structural_candidate_attempts"] == 2
    from agent.reasoning.graph_builder import resolve_duplicate_bindings
    from agent.runtime.execution_budget import active_budget
    wire = json.loads(Provider().generate_analysis("", json.dumps({"clauses": [c.model_dump() for c in selected.question_clauses]}), {}))
    wire["question_clauses"] = [c.model_dump() for c in selected.question_clauses]
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["relationships"] = []
    assert resolve_duplicate_bindings(copy.deepcopy(wire), schema, "Show the top 2 groups by total reading") is None
    budget = ExecutionBudget(max_active_candidates=1)
    token = active_budget.set(budget)
    try:
        assert resolve_duplicate_bindings(wire, sql_schema(), "Show the top 2 groups by total reading") is None
        assert budget.structural_candidate_attempts == 0
    finally:
        active_budget.reset(token)


def test_winner_label_lookup_uses_inspected_relationship_with_different_key_names(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.engine import ReasoningEngine
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="metric", kind="project", inputs=["s"],
        expressions=[N(name="group_id", expression=col("s", "parent_id")), N(name="records", expression=E(kind="aggregate", op="count"))]),
        Node(id="ranked", kind="sort", inputs=["metric"], order_by=[Order(expression=col("metric", "records"), descending=True)]),
        Node(id="winner", kind="project", inputs=["ranked"], limit=1, expressions=[N(name="group_id", expression=col("ranked", "group_id"))]),
        Node(id="label", kind="join", inputs=["winner", "s"],
            predicate=E(kind="binary", op="eq", args=[col("winner", "group_id"), col("s", "parent_id")]),
            expressions=[N(name="title", expression=col("s", "title"))])], [("title", "string")])
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    selected, result, metrics = ReasoningEngine(Provider()).run("Which group has the most observations?", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and result["rows"] == [{"title": "a"}]
    assert selected.contract.max_rows == 1 and metrics["reasoning_model_calls"] == 1
    assert verify_plan(selected, sql_schema(), "Which group has the most observations?")[0].verified
    lookup = next(n for n in selected.nodes if n.id == "label")
    assert next(n for n in selected.nodes if n.id == lookup.inputs[1]).source.table == "Groups"
    assert lookup.predicate.args[1].name == "id"


def test_grouped_output_label_is_enriched_without_changing_filters_or_grain(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.reasoning.engine import ReasoningEngine
    from agent.reasoning.schema_repairs import enrich_requested_output
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="metric", kind="aggregate", inputs=["s"], group_by=["group_id"], grain=["group_id"],
        expressions=[N(name="group_id", expression=col("s", "parent_id")),
                     N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("s", "reading")]))]),
        Node(id="qualified", kind="filter", inputs=["metric"], predicate=E(kind="binary", op="gt", args=[col("metric", "mean"), literal(3)]))],
        [("title", "string"), ("mean", "number")])
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    # The unassigned group has no label. LEFT enrichment retains its value and
    # NULL label instead of fabricating a name or discarding analytical rows.
    selected, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert {(r["title"], r["mean"]) for r in result["rows"]} == {("a", 5), (None, 10)}
    assert metrics["reasoning_model_calls"] == 1 and metrics["tot_branches"] == 0
    assert next(n for n in selected.nodes if n.id == "qualified").predicate == p.nodes[-1].predicate
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["cached_total"] = {"type": "real"}
    missing_metric = p.model_copy(deep=True)
    missing_metric.contract.fields[0].name = "cached_total"
    _, ctx = verify_plan(missing_metric, schema)
    assert not enrich_requested_output(missing_metric, schema, ctx)


def test_question_values_and_verified_metric_thresholds_cannot_be_omitted_or_moved():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    schema = sql_schema()
    schema["verified_definitions"] = {"mean-reading": "Mean reading means AVG(Observations.reading) across the individual readings."}
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="group_id", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="metric", kind="aggregate", inputs=["j"], group_by=["group_id", "title"], grain=["group_id", "title"],
            expressions=[N(name="group_id", expression=col("j", "group_id")), N(name="title", expression=col("j", "title")),
                         N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="qualified", kind="filter", inputs=["metric"], predicate=E(kind="binary", op="and", args=[
            E(kind="binary", op="eq", args=[col("metric", "title"), literal("a")]),
            E(kind="binary", op="gt", args=[col("metric", "mean"), literal(4)])])),
        Node(id="out", kind="project", inputs=["qualified"], expressions=[N(name="title", expression=col("qualified", "title")), N(name="mean", expression=col("qualified", "mean"))])],
        [("title", "string"), ("mean", "number")])
    question = "Find groups in 'a' with mean reading above 4."
    assert verify_plan(p, schema, question)[0].verified
    missing = p.model_copy(deep=True)
    missing.nodes[-2].predicate = missing.nodes[-2].predicate.args[1]
    missing_values = [d for d in verify_plan(missing, schema, question)[0].failures if d.constraint == "question_values"]
    assert missing_values and any('"a"' in evidence for d in missing_values for evidence in d.evidence)
    wrong_boolean = p.model_copy(deep=True)
    wrong_boolean.nodes[-2].predicate.op = "or"
    assert any(d.constraint == "question_values" for d in verify_plan(wrong_boolean, schema, question)[0].failures)
    wrong_formula = p.model_copy(deep=True)
    wrong_formula.nodes[3].expressions[-1].expression.op = "sum"
    missing_metric = [d for d in verify_plan(wrong_formula, schema, question)[0].failures if d.constraint == "defined_metric"]
    assert missing_metric and any("avg(Observations.reading)" in evidence for d in missing_metric for evidence in d.evidence)
    raw_threshold = p.model_copy(deep=True)
    raw_threshold.nodes.insert(3, Node(id="raw_filter", kind="filter", inputs=["j"],
        predicate=E(kind="binary", op="gt", args=[col("j", "reading"), literal(4)])))
    metric = next(n for n in raw_threshold.nodes if n.id == "metric")
    metric.inputs = ["raw_filter"]
    for named in metric.expressions:
        for value in named.expression.walk():
            if value.kind == "column": value.ref = "raw_filter"
    raw_threshold.nodes[-2].predicate = raw_threshold.nodes[-2].predicate.args[0]
    assert any(d.constraint == "defined_metric" and "threshold" in d.reason for d in verify_plan(raw_threshold, schema, question)[0].failures)


@pytest.mark.parametrize("unsafe", [None, "formula", "key", "raw_output", "prefilter"])
def test_disconnected_metric_threshold_repair_requires_formula_key_and_safe_outputs(connector, unsafe):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.reasoning.schema_repairs import reconnect_metric_threshold
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    schema = sql_schema()
    schema["verified_definitions"] = {"quality": "Group quality means AVG(Observations.reading)."}
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="group_id", expression=col("s", "parent_id")), N(name="title", expression=col("g", "title")),
                     N(name="reading", expression=col("s", "reading"))]),
        Node(id="city", kind="filter", inputs=["j"], predicate=E(kind="binary", op="eq", args=[col("j", "title"), literal("a")])),
        Node(id="threshold", kind="filter", inputs=["city"], predicate=E(kind="binary", op="gt", args=[col("city", "reading"), literal(5)])),
        Node(id="metric", kind="aggregate", inputs=["threshold"],
            expressions=[N(name="quality", expression=E(kind="aggregate", op="avg", args=[col("threshold", "reading")]))]),
        Node(id="out", kind="project", inputs=["threshold"], expressions=[N(name="title", expression=col("threshold", "title"))])],
        [("title", "string")])
    question = "Find groups in 'a' with group quality above 5."
    if unsafe == "formula":
        next(n for n in p.nodes if n.id == "metric").expressions[0].expression.op = "sum"
    elif unsafe == "key":
        schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["id"]["primary_key"] = False
    elif unsafe == "raw_output":
        p.nodes[-1].expressions[0].expression = col("threshold", "reading")
    elif unsafe == "prefilter":
        next(n for n in p.nodes if n.id == "city").predicate = E(kind="binary", op="and", args=[
            next(n for n in p.nodes if n.id == "city").predicate,
            E(kind="binary", op="gt", args=[col("j", "reading"), literal(0)])])
    report, ctx = verify_plan(p, schema, question)
    assert not report.verified
    assert any(d.aggregate_binding for d in report.failures)
    if unsafe:
        assert not reconnect_metric_threshold(p, schema, ctx, report, question)
        return
    repaired, affected = deterministic_repair(p, report, schema, question)
    assert affected and verify_plan(repaired, schema, question)[0].verified
    assert execute_sql(repaired, connector, schema)["rows"] == []  # AVG(4,6)=5; raw 6 > 5 would be wrong.


@pytest.mark.parametrize("distinct", [False, True])
def test_explicit_ancestor_columns_cross_only_lossless_projections(connector, distinct):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.reasoning.schema_repairs import forward_ancestor_columns
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="key", expression=col("g", "id"))], duplicates="distinct" if distinct else "preserve"),
        Node(id="out", kind="project", inputs=["j"], expressions=[N(name="reading", expression=col("s", "reading"))])],
        [("reading", "number")])
    changed = forward_ancestor_columns(p)
    if distinct:
        assert not changed and not verify_plan(p, sql_schema())[0].verified
    else:
        assert changed == {"j", "out"}
        assert verify_plan(p, sql_schema())[0].verified
        assert sorted((r["reading"] for r in execute_sql(p, connector)["rows"]), key=lambda v: (v is None, v)) == [4, 6, None]


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_global_scalar_comparison_uses_verified_broadcast_and_preserves_nulls(connector, backend):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan, excel_schema, frame_sources
    p = plan([source(backend=backend), Node(id="overall", kind="aggregate", inputs=["s"],
        expressions=[N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("s", "reading")]))]),
        Node(id="qualified", kind="filter", inputs=["s"],
            predicate=E(kind="binary", op="gt", args=[col("s", "reading"), col("overall", "mean")])),
        Node(id="result", kind="project", inputs=["qualified"], expressions=[N(name="id", expression=col("qualified", "id")), N(name="reading", expression=col("qualified", "reading"))])],
        [("id", "integer"), ("reading", "number")])
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    schema = sql_schema() if backend == "sql" else excel_schema()
    selected, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", schema, {"synth": connector} if backend == "sql" else {}, frame_sources() if backend == "excel" else {})
    assert result["verification"]["status"] == "VERIFIED"
    assert result["rows"] == [{"id": 4, "reading": 10}]
    assert metrics["reasoning_model_calls"] == 1 and metrics["tot_branches"] == 0
    from agent.reasoning.graph_builder import scalar_broadcast
    assert any(scalar_broadcast(selected, n) for n in selected.nodes)


def test_omnisql_values_are_bound_but_structural_date_arguments_remain_controls():
    from agent.compilation.model_sql import render_native_query
    from security.question_coverage import validate_question_coverage
    schema = sql_schema()["sql"]["databases"]["synth"]
    query = SQLQuery(sql="SELECT id FROM Observations WHERE bucket='x' AND reading>4 LIMIT 2", database_id="synth")
    prepared = render_native_query(query, "sqlite", "named", schema=schema)
    assert "'x'" not in prepared.sql and prepared.parameters == ["x", 4]
    assert "LIMIT 2" in prepared.sql
    validate_question_coverage("Analyze readings", prepared.sql, prepared.parameters, schema, dialect="sqlite", parameter_style="named")
    dated = SQLQuery(sql="SELECT id FROM Observations WHERE DATE(recorded,'start of month')='2025-01-01'", database_id="synth")
    prepared = render_native_query(dated, "sqlite", "named", schema=schema)
    assert "start of month" in prepared.sql and prepared.parameters == ["2025-01-01"]
    validate_question_coverage("Analyze readings", prepared.sql, prepared.parameters, schema, dialect="sqlite", parameter_style="named")


def test_multi_metric_ranking_requires_priority_and_grouped_winner_requires_selection():
    from agent.reasoning.analytical_ir import Order, col
    from agent.reasoning.question_operations import selection_facts
    from agent.verification.plan_verifier import verify_plan
    p = grouped()
    from agent.reasoning.analytical_ir import Node
    p.nodes.append(Node(id="ranked", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "total"), descending=True), Order(expression=col("a", "records"), descending=True)]))
    p.output = "ranked"
    report, _ = verify_plan(p, sql_schema(), "Rank the results using total and record count")
    assert any(d.constraint == "business_definition" and d.status.value == "UNRESOLVED" for d in report.failures)
    assert verify_plan(p, sql_schema(), "Rank by total then record count")[0].verified
    facts = selection_facts("Show the highest-reading group in each bucket", sql_schema())
    assert len(facts) == 1 and facts[0].per_group and facts[0].count == 1


def test_omnisql_grouped_ranking_certifies_reordered_identity_projection(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression, Order, col
    from execution.sql_executor import SQLExecutor
    p = grouped()
    p.nodes[-1].expressions.pop()
    p.contract.fields.pop()
    p.nodes.append(Node(id="ranked", kind="sort", inputs=["a"], limit=2,
        order_by=[Order(expression=col("a", "total"), descending=True)]))
    p.nodes.append(Node(id="result", kind="project", inputs=["ranked"], requirements=["r"],
        expressions=[NamedExpression(name="total", expression=col("ranked", "total")),
                     NamedExpression(name="bucket", expression=col("ranked", "bucket"))]))
    p.output = "result"
    p.contract.fields.reverse()
    witness = SQLCompiler().compile(p, sql_schema())
    sql = "SELECT SUM(reading) AS total,bucket FROM Observations GROUP BY bucket ORDER BY total DESC LIMIT 2"
    proposal = replace(witness, query=SQLQuery(sql=sql, database_id="synth"), generation="omnisql")
    assert verify_sql_artifact(proposal, p, sql_schema())
    ordinal = SQLQuery(sql="WITH a AS (SELECT bucket,SUM(reading) AS total FROM Observations GROUP BY 1) SELECT total,bucket FROM a ORDER BY total DESC LIMIT 2", database_id="synth")
    assert verify_generated_sql(replace(proposal, query=ordinal), witness, sql_schema())
    result = SQLExecutor(connector).execute(proposal.query)
    assert {r["total"] for r in result["rows"]} == {10}
    for invalid in (sql.replace("LIMIT 2", "LIMIT 1"), sql.replace("SUM(reading)", "AVG(reading)"),
                    sql.replace(" GROUP BY bucket", ""), sql.replace(" DESC", " ASC")):
        with pytest.raises(SQLMeaningUnresolved):
            verify_generated_sql(replace(proposal, query=SQLQuery(sql=invalid, database_id="synth")), witness, sql_schema())


def test_unknown_sql_alias_repair_requires_unique_scope_ownership_and_ir_certification():
    from agent.compilation.model_sql import render_native_query
    db = sql_schema()["sql"]["databases"]["synth"]
    p = grouped()
    witness = SQLCompiler().compile(p, sql_schema())
    query = SQLQuery(sql="SELECT ghost.bucket AS bucket,SUM(o.reading) AS total,COUNT(*) AS records FROM Observations o GROUP BY ghost.bucket", database_id="synth")
    repaired = render_native_query(query, "sqlite", "named", schema=db)
    assert "ghost" not in repaired.sql
    assert verify_generated_sql(replace(witness, query=repaired, generation="omnisql"), witness, sql_schema())
    wrong = render_native_query(query.model_copy(update={"sql": query.sql.replace("SUM(o.reading)", "AVG(o.reading)")}), "sqlite", "named", schema=db)
    with pytest.raises(SQLMeaningUnresolved):
        verify_generated_sql(replace(witness, query=wrong, generation="omnisql"), witness, sql_schema())
    ambiguous = SQLQuery(sql="SELECT ghost.id FROM Observations o JOIN Groups g ON o.parent_id=g.id", database_id="synth")
    assert "ghost" in render_native_query(ambiguous, "sqlite", "named", schema=db).sql
    correlated = SQLQuery(sql="SELECT o.id FROM Observations o WHERE EXISTS(SELECT 1 FROM Groups g WHERE g.id=o.parent_id)", database_id="synth")
    assert '"o"."parent_id"' in render_native_query(correlated, "sqlite", "named", schema=db).sql
    # An extra expression must never disappear during identity-wrapper removal.
    extra = SQLQuery(sql="WITH a AS (SELECT bucket,SUM(reading) AS total,COUNT(*) AS records FROM Observations GROUP BY bucket) SELECT bucket,total,records,42 AS injected FROM a", database_id="synth")
    with pytest.raises(SQLMeaningUnresolved):
        verify_generated_sql(replace(witness, query=extra, generation="omnisql"), witness, sql_schema())


def test_sql_context_cannot_silently_discard_verified_operations(monkeypatch):
    from agent.llm_provider import LLMProvider, ModelContextExceeded
    monkeypatch.setattr("agent.llm_provider.OLLAMA_NUM_CTX", 4096)
    provider = LLMProvider()
    def forbidden(*args, **kwargs):
        raise AssertionError("An oversized prompt must be diagnosed before transport")
    monkeypatch.setattr(provider, "_chat", forbidden)
    with pytest.raises(ModelContextExceeded):
        provider.generate_sql("Verified operations", "x" * 50000)


@pytest.mark.parametrize("unit,expected", [("year", "2026-01-01 00:00:00"), ("quarter", "2026-04-01 00:00:00"),
    ("month", "2026-05-01 00:00:00"), ("week", "2026-05-11 00:00:00"),
    ("day", "2026-05-17 00:00:00"), ("hour", "2026-05-17 13:00:00"), ("minute", "2026-05-17 13:48:00")])
def test_sqlite_calendar_truncation_has_independent_expected_values(unit, expected):
    from sqlglot import exp
    from agent.compilation.dialect_registry import get_adapter
    adapter = get_adapter("sqlite")
    adapter.require_date("date_trunc", unit)
    expression = adapter.date_expression("date_trunc", [exp.Literal.string("2026-05-17 13:48:27")], unit, "datetime")
    with sqlite3.connect(":memory:") as db:
        assert db.execute("SELECT " + expression.sql(dialect="sqlite")).fetchone()[0] == expected
        missing = adapter.date_expression("date_trunc", [exp.Null()], unit, "datetime")
        assert db.execute("SELECT " + missing.sql(dialect="sqlite")).fetchone()[0] is None


@pytest.mark.parametrize("month,quarter", [(1, 1), (3, 1), (4, 2), (5, 2), (7, 3), (10, 4), (12, 4)])
def test_sqlite_quarter_number_uses_parenthesized_calendar_arithmetic(month, quarter):
    from sqlglot import exp
    from agent.compilation.dialect_registry import get_adapter
    expression = get_adapter("sqlite").date_expression("date_part", [exp.Literal.string(f"2026-{month:02}-17")], "quarter", "date")
    with sqlite3.connect(":memory:") as db:
        assert db.execute("SELECT " + expression.sql(dialect="sqlite")).fetchone()[0] == quarter


def test_canonical_output_grammar_distinguishes_clause_ids_from_requirement_ids():
    from agent.reasoning.analytical_ir import AnalyticalPlan
    items = AnalyticalPlan.model_json_schema()["$defs"]["Requirement"]["properties"]["source_clause_ids"]["items"]
    assert items["pattern"] == r"^clause_[a-f0-9]{16}$"
    requirement = AnalyticalPlan.model_json_schema()["$defs"]["Requirement"]
    assert "source_clause_ids" in requirement["required"]
    assert requirement["properties"]["source_clause_ids"]["minItems"] == 1
    from agent.compilation.operator_registry import ARITY
    operators = AnalyticalPlan.model_json_schema()["$defs"]["Expression"]["properties"]["op"]["anyOf"][0]["enum"]
    assert set(operators) == set(ARITY) and "=" not in operators
    branches = AnalyticalPlan.model_json_schema()["$defs"]["Node"]["oneOf"]
    aggregate = next(b for b in branches if "aggregate" in b["properties"]["kind"]["enum"])
    assert {"inputs", "expressions"} <= set(aggregate["required"])
    assert aggregate["properties"]["expressions"]["minItems"] == 1
    assert aggregate["properties"]["inputs"]["minItems"] == 1
    joins = [b for b in branches if "join" in b["properties"]["kind"]["enum"]]
    assert all(b["properties"]["inputs"]["minItems"] == 2 for b in joins)
    assert all("expressions" in b["required"] for b in joins if "inner" in b["properties"]["join_type"]["enum"])
    sort = next(b for b in branches if "sort" in b["properties"]["kind"]["enum"])
    assert "order_by" in sort["required"]
    assert sort["properties"]["order_by"]["minItems"] == 1
    output = next(b for b in branches if "output" in b["properties"]["kind"]["enum"])
    assert "order_by" not in output["required"]
    assert AnalyticalPlan.model_json_schema()["properties"]["output"]["pattern"] == branches[0]["properties"]["id"]["pattern"]


@pytest.mark.parametrize("selection", [False, True])
def test_unrequested_contract_caps_are_repaired_without_changing_analytical_limits(connector, selection):
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import execute_sql
    question = "Show first 2 records from Observations" if selection else "Show all records from Observations"
    p = deterministic_plan(question, sql_schema())
    assert p is not None
    p.contract.max_rows = 1 if selection else 3
    report, _ = verify_plan(p, sql_schema(), question)
    assert any(d.reason == "An output row cap lacks a requested or proven bound" for d in report.failures)
    fixed, _ = deterministic_repair(p, report, sql_schema(), question)
    assert fixed and fixed.contract.max_rows is None
    assert verify_plan(fixed, sql_schema(), question)[0].verified
    assert len(execute_sql(fixed, connector)["rows"]) == (2 if selection else 4)


def test_scalar_row_bound_does_not_depend_on_a_model_assertion():
    from agent.verification.result_verifier import proven_row_bound
    from agent.verification.plan_verifier import verify_plan
    question = "Calculate sum of reading from Observations"
    p = deterministic_plan(question, sql_schema())
    p.contract.max_rows = 1
    assert proven_row_bound(p) == 1 and verify_plan(p, sql_schema(), question)[0].verified


def test_invalid_group_alias_is_never_a_certified_key_and_ranking_repair_does_not_crash():
    from agent.reasoning.analytical_ir import Node, Order, col
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    p = grouped()
    p.nodes[-1].group_by = p.nodes[-1].grain = ["s", "s"]
    p.nodes += [Node(id="ordered", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "total"), descending=True)], requirements=["r"]),
                Node(id="selected", kind="limit", inputs=["ordered"], limit=1, requirements=["r"])]
    p.output = "selected"
    question = "Show top 1 observations by total within each bucket"
    report, context = verify_plan(p, sql_schema(), question)
    assert not report.verified and any(d.reason == "Unknown grouping output" for d in report.failures)
    assert all(key <= shape.fields.keys() for shape in context.shapes.values() for key in shape.keys)
    deterministic_repair(p, report, sql_schema(), question)  # Must report invalidity, not raise KeyError.


def test_scalar_empty_key_survives_verified_key_filtering():
    from agent.verification.plan_verifier import verify_plan
    p = deterministic_plan("Count rows from Observations", sql_schema())
    report, context = verify_plan(p, sql_schema())
    assert report.verified and frozenset() in context.shapes[p.output].keys


def test_output_reference_can_bind_declared_unprojected_group_but_never_invent_a_field():
    from agent.reasoning.requirements import normalize_output_reference
    p = grouped().model_dump(mode="json", exclude_defaults=True)
    p["nodes"][-1]["expressions"] = [e for e in p["nodes"][-1]["expressions"] if e["name"] != "bucket"]
    p["output"] = "contract.fields"
    assert normalize_output_reference(p) == 1 and p["output"] == p["nodes"][-1]["id"]
    p["output"] = "contract.fields"
    p["contract"]["fields"].append({"name": "unknown_field", "dtype": "string", "requirements": ["r"]})
    assert normalize_output_reference(p) == 0


def test_compact_graph_proposal_namespace_does_not_invalidate_stored_identifiers():
    from agent.reasoning.analytical_ir import AnalyticalPlan, NODE_REFERENCE_PATTERN
    p = grouped()
    restored = AnalyticalPlan.model_validate_json(p.model_dump_json())
    assert restored.fingerprint() == p.fingerprint() and restored.output == "a"
    schema = AnalyticalPlan.model_json_schema()
    patterns = [schema["properties"]["output"]["pattern"],
        schema["$defs"]["Expression"]["properties"]["ref"]["anyOf"][0]["pattern"]]
    for branch in schema["$defs"]["Node"]["oneOf"]:
        patterns += [branch["properties"]["id"]["pattern"], branch["properties"]["inputs"]["items"]["pattern"]]
    assert set(patterns) == {NODE_REFERENCE_PATTERN}
    assert all(re.fullmatch(NODE_REFERENCE_PATTERN, value) for value in ("n1", "n96", "n999"))
    assert not any(re.fullmatch(NODE_REFERENCE_PATTERN, value) for value in ("contract", "req_1", "clause_0123456789abcdef"))


def test_truncated_proposal_is_captured_privately_and_still_rejected(tmp_path, monkeypatch, caplog):
    import config
    from agent.llm_provider import ModelOutputTruncated
    from agent.reasoning.requirements import RequirementExtractor
    monkeypatch.setenv("ATLAS_DEBUG_ERRORS", "1")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "isolated.db"))
    partial = '{"nodes":[{"id":"n1","kind":"source"}'
    failure = ModelOutputTruncated("Incomplete analytical output", partial)
    class Provider:
        def generate_analysis(self, *args):
            raise failure
    with pytest.raises(ModelOutputTruncated) as caught:
        RequirementExtractor(Provider()).propose("Analyze observations", sql_schema())
    assert caught.value is failure
    files = list((tmp_path / "analysis_proposals").glob("*.json"))
    assert len(files) == 1
    evidence = json.loads(files[0].read_text())
    assert evidence["partial"] and evidence["raw_proposal"] == partial
    assert partial not in caplog.text


def test_named_source_group_counts_use_verified_schema_without_reasoning(connector, tmp_path):
    from agent.reasoning.engine import ReasoningEngine
    class NoReasoning:
        def generate_analysis(self, *args):
            raise AssertionError("A complete schema-bound count needs no model interpretation")
    selected, result, metrics = ReasoningEngine(NoReasoning()).run("Count Observations by bucket", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and metrics["reasoning_model_calls"] == 0
    with sqlite3.connect(tmp_path / "synthetic.db") as db:
        expected = db.execute("SELECT bucket,COUNT(*) FROM Observations GROUP BY bucket").fetchall()
    from scripts.validate_live_restoration import values
    assert values(result["rows"]) == values(expected)
    assert selected.contract.grain == ["bucket"]


def test_mssql_integer_mean_rejects_truncating_generated_sql_and_certifies_fractional_sql():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], expressions=[
        N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("s", "id")]))])], [("mean", "number")])
    schema = sql_schema("mssql")
    artifact = SQLCompiler().compile(p, schema)
    with pytest.raises(SQLMeaningUnresolved):
        verify_generated_sql(replace(artifact, query=SQLQuery(sql="SELECT AVG(id) AS mean FROM Observations", database_id="synth")), artifact, schema)
    fractional = replace(artifact, query=SQLQuery(sql="SELECT AVG(CAST(id AS FLOAT)) AS mean FROM Observations", database_id="synth"))
    verify_generated_sql(fractional, artifact, schema)


def test_dataframe_integer_average_has_the_same_fractional_number_contract():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from test_atlas_v2 import source, plan, execute_frame
    p = plan([source(backend="excel"), Node(id="a", kind="aggregate", inputs=["s"], expressions=[
        N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("s", "id")]))])], [("mean", "number")])
    assert execute_frame(p)["rows"] == [{"mean": 2.5}]


def test_sql_repair_context_retains_complete_verified_sql_and_binds_without_duplicate_ir():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="gt", args=[col("s", "reading"), literal(4)])),
        Node(id="a", kind="aggregate", inputs=["f"], expressions=[N(name="records", expression=E(kind="aggregate", op="count"))])], [("records", "integer")])
    schema = sql_schema()
    expected = SQLCompiler().compile(p, schema)
    class Provider:
        calls = 0
        def generate_sql(self, system, request):
            self.calls += 1
            context = json.loads(request)
            if self.calls == 1:
                assert "plan" in context and "required_operations" in context
                return SQLQuery(sql="SELECT COUNT(*) AS records FROM Observations", database_id="synth").model_dump_json()
            assert "plan" not in context and "required_operations" not in context
            assert context["verified_reference_sql"] == expected.query.model_dump(mode="json")
            assert context["repair_diagnostics"] and context["tables"] and context["relationships"] == []
            assert expected.query.parameters  # Required filter bind is retained.
            return json.dumps(context["verified_reference_sql"])
    provider = Provider()
    actual, failures = generate_verified_sql(provider, p, schema, expected, ExecutionBudget(max_sql_calls=2))
    assert provider.calls == 2 and failures and actual.generation == "omnisql"
    verify_generated_sql(actual, expected, schema)


@pytest.mark.parametrize("condition", ["history", "no_key", "unknown_column", "unparsed_filter", "ambiguous_source"])
def test_named_group_count_fast_path_refuses_missing_evidence_or_unconsumed_constraints(condition):
    from agent.reasoning.deterministic_planner import resolve_deterministic
    schema, history, question = sql_schema(), [], "Count Groups by title"
    if condition == "history": history = [{"role": "user", "content": "Restrict results to an earlier scope"}]
    if condition == "no_key": schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["id"]["primary_key"] = False
    if condition == "unknown_column": question = "Count Groups by unknown_field"
    if condition == "unparsed_filter": question = "Count Groups by title where id exceeds 1"
    if condition == "ambiguous_source": schema["sql"]["databases"]["synth"]["tables"]["Another"] = schema["sql"]["databases"]["synth"]["tables"]["Groups"]
    assert resolve_deterministic(question, schema, history).plan is None


def test_unknown_definition_references_identify_the_affected_ids_without_removing_them():
    from agent.verification.plan_verifier import verify_plan
    p = grouped()
    p.nodes[-1].definitions = [p.contract.fields[-1].name]
    report, _ = verify_plan(p, sql_schema())
    failures = [d for d in report.failures if d.reason == "Unknown definition reference"]
    assert len(failures) == 1 and failures[0].node == p.output
    assert p.contract.fields[-1].name in failures[0].evidence[0]
    assert p.nodes[-1].definitions == [p.contract.fields[-1].name]
    assert not report.verified


def test_repeated_truncation_has_one_bounded_repair_and_never_executes(connector):
    from agent.llm_provider import ModelOutputTruncated
    from agent.reasoning.engine import ReasoningEngine
    class Provider:
        calls = 0
        def generate_analysis(self, *args):
            self.calls += 1
            raise ModelOutputTruncated("Incomplete model JSON", '{"nodes":[')
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert provider.calls == 2 and metrics["truncated_proposals"] == 2
    assert result["error"]["code"] == "MODEL_OUTPUT_LIMIT" and "result_id" not in result


def test_normalized_server_identifier_preserves_source_resolution_and_collisions():
    from agent.reasoning.deterministic_planner import resolve_deterministic
    schema = {"sql": {"databases": {"arbitrary": {"dialect": "mysql", "tables": {
        "signalmeasurements": {"columns": {"entry": {"type": "integer", "pk": True}}}}}}}}
    decision = resolve_deterministic("Show first 3 records from signal measurements data", schema)
    assert decision.plan and decision.plan.nodes[0].source.table == "signalmeasurements"
    schema["sql"]["databases"]["arbitrary"]["tables"]["signal_measurements"] = {"columns": {"entry": {"type": "integer"}}}
    # An exact readable spelling may disambiguate, but a compact spelling that
    # matches several separator variants must preserve all matching sources.
    from agent.reasoning.deterministic_planner import resolve_scope
    from agent.reasoning.requirements import source_catalog
    assert len(resolve_scope("signal measurements", source_catalog(schema), schema)) == 1
    schema["sql"]["databases"]["arbitrary"]["tables"].pop("signal_measurements")
    schema["sql"]["databases"]["arbitrary"]["tables"]["sig_nalmeasurements"] = {"columns": {"entry": {"type": "integer"}}}
    assert len(resolve_scope("signal measurements", source_catalog(schema), schema)) == 2


def test_repeated_graph_generation_is_detected_before_accepting_partial_output():
    from agent.runtime.structured_output import check_graph_repetition, ModelOutputRepetition, completed_nodes
    nodes = []
    for i in range(3):
        nodes += [{"id": f"s{i}", "kind": "source", "source": {"kind": "sql", "source_id": "a", "table": "Unfamiliar"}},
            {"id": f"a{i}", "kind": "aggregate", "inputs": [f"s{i}"], "expressions": [{"name": "n", "expression": {"kind": "aggregate", "op": "count"}}]}]
    partial = '{"requirements":[],"nodes":' + json.dumps(nodes)[:-1] + ',{"id":'
    assert len(completed_nodes(partial)) == 6
    with pytest.raises(ModelOutputRepetition):
        check_graph_repetition(partial)
    for i in range(3):
        nodes[i * 2 + 1]["expressions"][0]["name"] = f"renamed-{i}"
    with pytest.raises(ModelOutputRepetition):
        check_graph_repetition(json.dumps({"nodes": nodes}))
    # Different predicates/definitions represent different computations; source
    # aliases alone also cannot prove a loop (self-joins must stay supported).
    for i in range(3):
        nodes[i * 2 + 1]["definitions"] = [f"different-definition-{i}"]
    check_graph_repetition(json.dumps({"nodes": nodes}))
    check_graph_repetition(json.dumps({"nodes": [n for n in nodes if n["kind"] == "source"]}))
    joins = [{"id": f"j{i}", "kind": "join", "inputs": [f"j{i-1}", f"s{i}"]} for i in range(1, 4)]
    with pytest.raises(ModelOutputRepetition):
        check_graph_repetition(json.dumps({"nodes": joins}))
    for node in joins:
        node["expressions"] = [{"name": "key", "expression": {"kind": "column", "ref": node["inputs"][0], "name": "key"}}]
    check_graph_repetition(json.dumps({"nodes": joins}))


def test_repetition_uses_bounded_feedback_then_full_verification(connector):
    from agent.runtime.structured_output import ModelOutputRepetition
    from agent.reasoning.engine import ReasoningEngine
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            self.calls += 1
            if self.calls == 1:
                raise ModelOutputRepetition('{"nodes":[')
            assert json.loads(payload)["repair_diagnostics"][0]["constraint"] == "model_output"
            return associated_model_json(grouped(), payload)
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and provider.calls == 2
    assert metrics["repeated_graph_proposals"] == 1 and metrics["reasoning_model_calls"] == 2


@pytest.mark.parametrize("table,column,question", [
    ("Restaurants", "location", "Show all available restaurant locations."),
    ("Telemetry", "channel", "List distinct channels from Telemetry"),
    ("Inventories", "WarehouseCode", "Display all available warehouse codes from Inventories")])
def test_value_listing_is_bound_to_unseen_schema_identifiers_without_invented_metrics(table, column, question):
    schema = {"sql": {"databases": {"arbitrary": {"dialect": "sqlite", "tables": {table: {"columns": {column: {"type": "text"}}}}}}}}
    p = deterministic_plan(question, schema)
    assert p and p.nodes[-1].kind == "project" and p.nodes[-1].duplicates == "distinct"
    assert p.nodes[-1].expressions[0].expression.name == column
    assert not any(n.kind == "aggregate" for n in p.nodes)


def test_explicit_aggregate_resolves_discovered_file_alias_without_model_planning():
    from agent.verification.plan_verifier import verify_plan
    schema = {"excel": {"FluxReadouts_abcd1234.csv::CSV": {"columns": {"Magnitude": {"type": "float64"}}}}}
    p = deterministic_plan("Calculate average of Magnitude from FluxReadouts", schema)
    assert p and p.nodes[0].source.table == "FluxReadouts_abcd1234.csv::CSV"
    assert p.nodes[-1].expressions[0].expression.op == "avg"
    assert verify_plan(p, schema)[0].verified


def test_model_source_binding_requires_both_namespace_and_table_evidence():
    from agent.reasoning.analytical_ir import SourceReference
    from agent.reasoning.deterministic_planner import bind_source_reference
    schema = {"excel": {"FluxReadouts_abcd1234.csv::CSV": {"columns": {"Magnitude": {"type": "float64"}}}}}
    reference = SourceReference(kind="excel", source_id="FluxReadouts", table="FluxReadouts")
    bound = bind_source_reference(reference, schema)
    assert bound and bound.table == "FluxReadouts_abcd1234.csv::CSV"
    schema["excel"]["FluxReadouts_1234abcd.csv::CSV"] = schema["excel"][bound.table]
    assert bind_source_reference(reference, schema) is None
    assert bind_source_reference(SourceReference(kind="sql", source_id="unauthorized", table="Observations"), sql_schema()) is None


@pytest.mark.parametrize("dialect", ["sqlite", "mysql", "mssql"])
def test_primary_sql_proposal_is_verified_after_cte_and_alias_normalization(dialect):
    schema = sql_schema(dialect)
    p = deterministic_plan("count rows in Observations", schema)
    expected = SQLCompiler().compile(p, schema, parameter_style="named")
    candidate = replace(expected, query=SQLQuery(sql='SELECT COUNT(*) AS "count" FROM Observations AS v', database_id="synth"), generation="omnisql")
    assert verify_generated_sql(candidate, expected, schema)
    assert verify_sql_artifact(candidate, p, schema)


@pytest.mark.parametrize("sql", ["SELECT COUNT(*) AS count FROM Groups", "SELECT COUNT(id) AS count FROM Observations WHERE reading > 4", "DELETE FROM Observations"])
def test_generated_sql_changes_and_unsafe_operations_are_rejected(sql):
    schema = sql_schema()
    p = deterministic_plan("count rows in Observations", schema)
    expected = SQLCompiler().compile(p, schema)
    candidate = replace(expected, query=SQLQuery(sql=sql, database_id="synth"), generation="omnisql")
    with pytest.raises(ValueError):
        verify_generated_sql(candidate, expected, schema)


def test_preview_sql_preserves_requested_limit_and_primary_key_order():
    schema = sql_schema()
    p = deterministic_plan("show first 2 records from Observations", schema)
    expected = SQLCompiler().compile(p, schema)
    candidate = replace(expected, query=SQLQuery(sql="SELECT * FROM Observations ORDER BY id LIMIT 2", database_id="synth"), generation="omnisql")
    assert verify_generated_sql(candidate, expected, schema)
    candidate.query.sql = "SELECT * FROM Observations ORDER BY id LIMIT 3"
    with pytest.raises(SQLMeaningUnresolved):
        verify_generated_sql(candidate, expected, schema)


@pytest.mark.parametrize("style", ["named", "format"])
def test_mysql_native_null_ordering_repair_preserves_binds_and_semantics(style):
    from agent.compilation.model_sql import render_native_query
    schema = sql_schema("mysql")
    p = deterministic_plan("show first 2 records from Observations", schema)
    expected = SQLCompiler().compile(p, schema, parameter_style=style)
    proposed = SQLQuery(sql="SELECT * FROM Observations ORDER BY id ASC NULLS LAST LIMIT 2", database_id="synth")
    native = render_native_query(proposed, "mysql", style)
    assert "NULLS LAST" not in native.sql and "CASE" in native.sql
    assert verify_generated_sql(replace(expected, query=native, generation="omnisql"), expected, schema)
    bind = ":p0" if style == "named" else "%s"
    filtered = render_native_query(SQLQuery(sql=f"SELECT id FROM Observations WHERE bucket={bind} ORDER BY id NULLS LAST", parameters=["x'; DROP TABLE Observations; --"], database_id="synth"), "mysql", style)
    assert filtered.parameters == ["x'; DROP TABLE Observations; --"]
    assert "DROP" not in filtered.sql and bind in filtered.sql


def test_sql_normalization_cannot_use_base_not_null_through_outer_joins():
    from agent.compilation.model_sql import _canonical
    sql = "SELECT a.id AS id,b.id AS other_id FROM Observations a LEFT JOIN Groups b ON a.parent_id=b.id ORDER BY other_id ASC NULLS {}"
    schema = {"Observations": {"id": "INT", "parent_id": "INT"}, "Groups": {"id": "INT"}}
    not_null = {"observations": {"id"}, "groups": {"id"}}
    first = _canonical(SQLQuery(sql=sql.format("FIRST")), "sqlite", "named", schema, not_null)
    last = _canonical(SQLQuery(sql=sql.format("LAST")), "sqlite", "named", schema, not_null)
    assert first != last


def test_sql_repair_is_bounded_and_only_verified_proposals_can_execute(connector):
    schema = sql_schema()
    p = deterministic_plan("count rows in Observations", schema)
    expected = SQLCompiler().compile(p, schema)
    class Proposals:
        def generate_sql(self, system, payload):
            context = json.loads(payload)
            sql = 'SELECT COUNT(*) AS count FROM Observations' if "repair_diagnostics" in context else 'DELETE FROM Observations'
            return json.dumps({"sql": sql, "database_id": "synth"})
    budget = ExecutionBudget(max_sql_calls=2)
    candidate, diagnostics = generate_verified_sql(Proposals(), p, schema, expected, budget)
    assert candidate.generation == "omnisql" and len(diagnostics) == 1 and budget.sql_calls == 2
    from execution.sql_executor import SQLExecutor
    assert SQLExecutor(connector).execute(candidate.query, schema=schema["sql"]["databases"]["synth"])["rows"] == [{"count": 4}]


def test_uncertifiable_sql_uses_verified_compilation_and_does_not_repeat_forever():
    schema = sql_schema()
    p = deterministic_plan("count rows in Observations", schema)
    expected = SQLCompiler().compile(p, schema)
    class Repeated:
        def generate_sql(self, *args):
            return '{"sql":"SELECT 0 AS count","database_id":"synth"}'
    budget = ExecutionBudget(max_sql_calls=3)
    candidate, diagnostics = generate_verified_sql(Repeated(), p, schema, expected, budget)
    assert candidate.generation == "deterministic_fallback" and candidate.query == expected.query
    assert budget.sql_calls == 2 and diagnostics[-1] == "Repeated rejected SQL candidate"


def test_snapshot_pages_and_export_include_all_rows_without_rerunning_source(tmp_path):
    store = ResultStore(tmp_path / "results")
    batches = ({"columns": ["key", "value"], "rows": [{"key": i, "value": None if i == 50 else i * 2} for i in range(start, min(start + 17, 2505))]} for start in range(0, 2505, 17))
    result = store.materialize(batches, owner="owner", stable_order=True)
    assert len(result["rows"]) == 100 and result["total_row_count"] == 2505 and not result["truncated"]
    last = store.page(result["result_id"], "owner", page=26)
    assert [r["key"] for r in last["rows"]] == list(range(2500, 2505))
    exported = list(csv.DictReader(io.StringIO("".join(store.csv_chunks(result["result_id"], "owner")))))
    assert len(exported) == 2505 and exported[50]["value"] == ""
    with pytest.raises(ResultUnavailable):
        store.page(result["result_id"], "different-owner")
    with pytest.raises(ResultUnavailable):
        store.page("../source", "owner")
    foreign_authority = ResultStore(tmp_path / "results")
    foreign_authority.authority = "another-application-store"
    with pytest.raises(ResultUnavailable):
        foreign_authority.page(result["result_id"], "owner")


def test_database_operation_safeguard_does_not_require_an_overall_deadline(connector, monkeypatch):
    import config
    from agent.runtime.execution_budget import BudgetExceeded
    from execution.sql_executor import SQLExecutor
    monkeypatch.setattr(config, "ATLAS_DB_OPERATION_TIMEOUT_SECONDS", 0.02)
    query = SQLQuery(sql="WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT SUM(x) AS total FROM n")
    with pytest.raises(BudgetExceeded) as raised:
        SQLExecutor(connector).execute(query)
    assert raised.value.code == "OPERATION_TIMEOUT"
    monkeypatch.setattr(config, "ATLAS_DB_OPERATION_TIMEOUT_SECONDS", 1)
    assert SQLExecutor(connector).execute(SQLQuery(sql="SELECT 1 AS value"))["rows"] == [{"value": 1}]


def test_complete_structured_json_stops_trailing_generation_and_closes_transport():
    from test_clause_and_runtime_fixes import async_provider
    from agent.runtime.execution_budget import active_budget
    from agent.reasoning.analytical_ir import AnalyticalPlan
    state = {"active": 0, "closed": False, "transport_closed": False}
    class Transport:
        async def aclose(self):
            state["transport_closed"] = True
    class Client:
        _client = Transport()
        async def chat(self, **kwargs):
            async def chunks():
                state["active"] += 1
                try:
                    yield {"message": {"content": '{}'}}
                    while True:
                        await asyncio.sleep(.05)
                        yield {"message": {"content": ' '}}
                finally:
                    state["active"] -= 1
                    state["closed"] = True
            return chunks()
    class Model:
        def factory(self, **kwargs):
            return Client()
    provider = async_provider(Model())
    budget = ExecutionBudget()
    token = active_budget.set(budget)
    started = time.monotonic()
    try:
        assert provider.generate_analysis("system", "question", AnalyticalPlan.model_json_schema()) == "{}"
    finally:
        active_budget.reset(token)
    assert time.monotonic() - started < 2
    assert state == {"active": 0, "closed": True, "transport_closed": True}
    assert budget.model_metrics[-1]["json_boundary_stop"] is True


def test_complete_result_grain_is_verified_across_batches_and_failure_removes_partial_snapshot(tmp_path):
    p = grouped()
    store = ResultStore(tmp_path / "results")
    rows = [{"bucket": "x", "total": 1, "records": 1}]
    with pytest.raises(ResultVerificationError, match="across result batches"):
        store.materialize(iter([{"columns": list(rows[0]), "rows": rows}] * 2), plan=p)
    assert not list((tmp_path / "results").glob("*.sqlite3"))


def test_repairable_unknown_grain_does_not_ask_the_user_to_debug_the_plan(connector):
    from agent.reasoning.analytical_ir import Node, Order, col
    from agent.reasoning.engine import ReasoningEngine
    good = grouped()
    good.nodes.append(Node(id="ranked", kind="sort", inputs=["a"], requirements=["r"],
        order_by=[Order(expression=col("a", "total"), descending=True)], limit=2))
    good.output = "ranked"
    bad = deepcopy(good)
    bad.nodes[1].expressions.pop(0)
    class Proposals:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            self.calls += 1
            return associated_model_json(bad if self.calls == 1 else good, payload)
    provider = Proposals()
    _, result, metrics = ReasoningEngine(provider).run("Give me the top 2 records by total", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and not result.get("clarification")
    assert provider.calls == 1 and metrics["tot_branches"] == 0 and len(result["rows"]) == 2
    assert {r["bucket"]: (r["total"], r["records"]) for r in result["rows"]} == {"x": (10, 2), None: (10, 1)}


def test_explicit_ranking_cannot_be_declared_covered_without_executable_selection():
    from agent.verification.plan_verifier import verify_plan
    p = grouped()
    report, _ = verify_plan(p, sql_schema(), "Give me the top 2 records by total")
    assert any(d.constraint == "question_operations" and "selection" in d.reason for d in report.failures)


def test_singular_extremum_requires_a_winner_selection_and_preserves_hidden_order(connector):
    from agent.reasoning.analytical_ir import Node, Order, NamedExpression, OutputContract, OutputField, col
    from agent.reasoning.engine import ReasoningEngine
    from agent.verification.plan_verifier import verify_plan
    p = grouped()
    p.nodes += [Node(id="ranked", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "records"), descending=True)]),
        Node(id="visible", kind="project", inputs=["ranked"], expressions=[NamedExpression(name="bucket", expression=col("ranked", "bucket"))])]
    p.output = "visible"
    p.contract = OutputContract(fields=[OutputField(name="bucket", dtype="string", requirements=["r"])])
    question = "Which bucket has the highest record count?"
    assert any(d.constraint == "question_operations" and "selection" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    _, result, metrics = ReasoningEngine(Provider()).run(question, sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"bucket": "x"}] and result["verification"]["status"] == "VERIFIED"
    assert "atlas_order_" in result["sql"] and metrics["model_calls"] == 1 and metrics["tot_branches"] == 0


@pytest.mark.parametrize("dialect", ["sqlite", "mysql", "mssql"])
def test_compiler_retains_order_after_projection_hides_the_sort_metric(dialect):
    import sqlglot
    from agent.reasoning.analytical_ir import Node, Order, NamedExpression, OutputContract, OutputField, col
    p = grouped()
    p.nodes += [Node(id="ranked", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "records"), descending=True)]),
        Node(id="visible", kind="project", inputs=["ranked"], limit=1,
            expressions=[NamedExpression(name="bucket", expression=col("ranked", "bucket"), requirements=["r"])], requirements=["r"])]
    p.output = "visible"
    p.contract = OutputContract(fields=[OutputField(name="bucket", dtype="string", requirements=["r"])])
    artifact = SQLCompiler().compile(p, sql_schema(dialect))
    tree = sqlglot.parse_one(artifact.query.sql, read="tsql" if dialect == "mssql" else dialect)
    assert tree.args.get("order") and len(tree.expressions) == 1 and "atlas_order_" in artifact.query.sql
    assert verify_sql_artifact(artifact, p, sql_schema(dialect))


def test_model_cannot_replace_all_matching_records_with_a_delivery_limit():
    from agent.verification.plan_verifier import verify_plan
    p = deterministic_plan("show all records from Observations", sql_schema())
    p.nodes[-1].limit = 1000
    report, _ = verify_plan(p, sql_schema(), "show all records from Observations")
    assert any(d.constraint == "question_operations" and "cap" in d.reason for d in report.failures)
    from agent.reasoning.tot_controller import deterministic_repair
    repaired, changed = deterministic_repair(p, report, sql_schema(), "show all records from Observations")
    assert changed and repaired.nodes[-1].limit is None
    assert verify_plan(repaired, sql_schema(), "show all records from Observations")[0].verified


def test_result_count_is_checked_against_analytical_limit_without_model_max_rows(tmp_path):
    from agent.verification.result_verifier import verify_result
    p = grouped()
    p.nodes[-1].limit = 1
    p.contract.max_rows = None
    rows = [{"bucket": "x", "total": 10, "records": 2}, {"bucket": "y", "total": None, "records": 1}]
    with pytest.raises(ResultVerificationError):
        verify_result(p, {"rows": rows, "columns": list(rows[0]), "row_count": 2})
    store = ResultStore(tmp_path / "bounded-snapshots")
    with pytest.raises(ResultVerificationError):
        store.materialize(iter([{"columns": list(rows[0]), "rows": rows[:1]}, {"columns": list(rows[0]), "rows": rows[1:]}]), plan=p)
    assert not list(store.directory.glob("*.sqlite3"))


def test_scalar_grain_is_repaired_without_regenerating_the_metric(connector):
    from agent.reasoning.engine import ReasoningEngine
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            self.calls += 1
            return associated_model_json(grouped(), payload)
    provider = Provider()
    # The fixture includes two aggregates; scalar repair preserves both declared
    # metrics, removes only the unrequested dimension and rechecks all contracts.
    _, result, metrics = ReasoningEngine(provider).run("What is the total reading and count?", sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"total": 20, "records": 4}]
    assert provider.calls == 1 and metrics["repair_attempts"] == 1


def test_invalid_model_column_references_remain_diagnostics_instead_of_crashing_repair(connector):
    from agent.reasoning.analytical_ir import col
    from agent.reasoning.engine import ReasoningEngine
    bad = grouped()
    bad.nodes[-1].expressions[1].expression = col("unknown_model_node", "unknown")
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            self.calls += 1
            return associated_model_json(bad if self.calls == 1 else grouped(), payload)
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and provider.calls == 2
    assert metrics["tot_branches"] == 1


def test_missing_join_projection_is_repaired_only_from_unambiguous_input_fields(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression, Expression, col
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=Expression(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")])),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["title"], grain=["title"],
            expressions=[NamedExpression(name="title", expression=col("j", "title")),
                NamedExpression(name="mean", expression=Expression(kind="aggregate", op="avg", args=[col("joined_typo", "reading")]))])],
        [("title", "string"), ("mean", "number")], grain=["title"], unique=True)
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert {r["title"]: r["mean"] for r in result["rows"]} == {"a": 5, "b": None}
    assert metrics["model_calls"] == 1 and metrics["tot_branches"] == 0


def test_reference_repair_never_bypasses_an_existing_filter_dependency():
    from agent.reasoning.analytical_ir import Node, Expression, col
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    p = deterministic_plan("show all records from Observations", sql_schema())
    source = p.nodes[0].id
    p.nodes.insert(1, Node(id="filtered", kind="filter", inputs=[source], predicate=Expression(kind="binary", op="gt", args=[col(source, "reading"), Expression(kind="literal", value=5)])))
    # A model mistake references the ancestor, while explicitly depending on a
    # filter. Repair must not wire the output directly back to the source.
    p.nodes[-1].inputs = ["filtered"]
    report, _ = verify_plan(p, sql_schema())
    repaired, _ = deterministic_repair(p, report, sql_schema())
    assert (repaired or p).nodes[-1].inputs == ["filtered"]
    assert repaired and verify_plan(repaired, sql_schema())[0].verified
    assert all(e.expression.ref == "filtered" for e in repaired.nodes[-1].expressions)


def test_ranked_preaggregation_keeps_the_complete_verified_join_key(connector):
    from agent.reasoning.analytical_ir import Node, Expression, NamedExpression, col, Order
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], expressions=[NamedExpression(name="mean", expression=Expression(kind="aggregate", op="avg", args=[col("s", "reading")]))]),
        source("g", "Groups"), Node(id="j", kind="join", join_type="semi", inputs=["a", "g"],
            predicate=Expression(kind="binary", op="eq", args=[col("a", "parent_id"), col("g", "id")]),
            expressions=[NamedExpression(name="group_id", expression=col("g", "id")), NamedExpression(name="mean", expression=col("a", "mean"))]),
        Node(id="ranked", kind="sort", inputs=["j"], limit=2, order_by=[Order(expression=col("j", "mean"), descending=True)])],
        [("group_id", "integer"), ("mean", "number")])
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    _, result, metrics = ReasoningEngine(Provider()).run("Show the top 2 group IDs by mean reading", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and result["rows"] == [{"group_id": 1, "mean": 5}, {"group_id": 2, "mean": None}]
    assert metrics["model_calls"] == 1 and metrics["tot_branches"] == 0


def test_output_contract_provenance_repairs_missing_expression_annotations(connector):
    from agent.reasoning.engine import ReasoningEngine
    p = grouped()
    for node in p.nodes:
        node.requirements = []
        for named in node.expressions:
            named.requirements = []
    for field in p.contract.fields:
        field.dtype = "unknown"
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            self.calls += 1
            return associated_model_json(p, payload)
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and provider.calls == 1
    assert metrics["repair_attempts"] == 1 and metrics["tot_branches"] == 0


def test_explicit_grouped_calculations_in_a_projection_get_the_correct_operator(connector):
    from agent.reasoning.engine import ReasoningEngine
    p = grouped()
    p.nodes[-1].kind = "project"
    p.nodes[-1].group_by = []
    p.nodes[-1].grain = []
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["model_calls"] == 1 and metrics["tot_branches"] == 0
    assert {r["bucket"]: r["total"] for r in result["rows"]} == {"x": 10, "y": None, None: 10}


def test_entity_metric_projection_gets_an_aggregate_only_at_a_proven_entity_key(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="metric", kind="project", inputs=["s"],
        expressions=[N(name="group_id", expression=col("s", "parent_id")),
                    N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))]),
        Node(id="ranked", kind="sort", inputs=["metric"], limit=2,
             order_by=[Order(expression=col("metric", "total"), descending=True)])], [("group_id", "integer"), ("total", "number")])
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    selected, result, metrics = ReasoningEngine(Provider()).run("Show the top 2 groups by total reading", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert next(n for n in selected.nodes if n.id == "metric").kind == "aggregate"
    assert metrics["reasoning_model_calls"] == 1 and metrics["tot_branches"] == 0
    # An unrelated grouping column cannot be treated as an entity key.
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    p.nodes[1].expressions[0].expression.name = "bucket"
    fixed, _ = deterministic_repair(p, verify_plan(p, sql_schema(), "Show the top 2 groups by total reading")[0], sql_schema(), "Show the top 2 groups by total reading")
    assert not fixed or next(n for n in fixed.nodes if n.id == "metric").kind == "project"


def test_explicit_source_clarification_resumes_the_original_operation_without_qwen(api_client):
    import pandas as pd
    from agent.reasoning.engine import ReasoningEngine
    client, server, user = api_client
    ws = server.workspace(user["id"])
    ws.sheets = {"FirstFrame": pd.DataFrame({"reading": [4, 8]}), "OtherFrame": pd.DataFrame({"entry": [9]})}
    agent = server.agent_for(ws)
    class NoModel:
        def generate_analysis(self, *args):
            raise AssertionError("A uniquely selected source must resume the parsed record operation")
    agent.reasoning_engine = ReasoningEngine(NoModel())
    # New requests never ask for source selection. Retain compatibility with
    # source prompts persisted by earlier releases, including after restart.
    from agent.reasoning.ambiguity_resolver import PendingAnalysis
    chat = server.CHATS.create_chat("Legacy source clarification", user["id"])
    pending = PendingAnalysis("How many total records are there?", "historical-schema", [], None,
        ["legacy source prompt"], str(chat), clarification_kind="source_scope")
    server.CHATS.add_message(chat, "user", pending.question)
    server.CHATS.add_message(chat, "assistant", "Legacy source prompt", result={"pending_analysis": pending.to_dict()})
    # Persisted state must work with a fresh engine, and retains no trusted old schema.
    agent.reasoning_engine = ReasoningEngine(NoModel())
    response = client.post("/api/chat/ask", json={"question": "Use FirstFrame", "chat_id": chat, "resume_id": pending.id})
    result = next(data["result"] for kind, data in events(response) if kind == "answer")
    assert result["rows"] == [{"count": 2}] and result["verification"]["status"] == "VERIFIED"
    assert result["performance"]["reasoning_model_calls"] == 0 and result["performance"]["planning_strategy"] == "source_scope_resumed"


def test_explicit_single_metric_ranking_is_repaired_locally(connector):
    from agent.reasoning.engine import ReasoningEngine
    p = grouped()
    p.nodes[-1].expressions.pop()  # One requested metric and a dimension.
    p.contract.fields.pop()
    class Provider:
        def generate_analysis(self, system, payload, schema):
            return associated_model_json(p, payload)
    _, result, metrics = ReasoningEngine(Provider()).run("Show the top 2 records by total", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED" and len(result["rows"]) == 2
    assert metrics["model_calls"] == 1 and metrics["repair_attempts"] == 1


def test_existing_verified_definition_is_grounded_even_if_model_mislabels_its_origin():
    from agent.reasoning.analytical_ir import Definition
    from agent.reasoning.ambiguity_resolver import ground_verified_definitions
    from agent.verification.plan_verifier import verify_plan
    p = grouped()
    p.definitions = [Definition(id="model_alias", text="An explicit workspace definition", evidence="copied metadata", origin="unresolved")]
    p.nodes[-1].definitions = ["model_alias"]
    schema = sql_schema()
    schema["verified_definitions"] = {"actual-definition": "An explicit workspace definition"}
    ground_verified_definitions(p, schema)
    assert p.definitions[0].id == "actual-definition" and p.definitions[0].origin == "metadata"
    assert p.nodes[-1].definitions == ["actual-definition"]
    assert verify_plan(p, schema)[0].verified
    # Conflicting definitions are not replaced with an unrelated metadata value.
    p.definitions[0].text = "A conflicting formula"
    p.definitions[0].origin = "unresolved"
    ground_verified_definitions(p, schema)
    assert not verify_plan(p, schema)[0].verified


def test_api_pagination_export_and_owner_checks(api_client):
    import pandas as pd
    client, server, user = api_client
    ws = server.workspace(user["id"])
    ws.sheets = {"LargeFrame": pd.DataFrame({"entry": range(1205)})}
    ws.agent = None
    response = client.post("/api/chat/ask", json={"question": "show records from LargeFrame", "analysis_mode": "strict"})
    result = next(payload["result"] for kind, payload in events(response) if kind == "answer")
    assert result["total_row_count"] == 1205 and len(result["rows"]) == 100 and result["verification"]["status"] == "VERIFIED"
    identifier = result["result_id"]
    assert client.get(f"/api/results/{identifier}?page=13").json()["rows"][-1] == {"entry": 1204}
    exported = list(csv.DictReader(io.StringIO(client.get(f"/api/results/{identifier}/export").text)))
    assert len(exported) == 1205
    client.post("/api/auth/logout")
    assert client.get(f"/api/results/{identifier}").status_code == 401
    client.post("/api/auth/signup", json={"name": "Other", "email": "other@example.test", "password": "StrongPassword42!"})
    assert client.get(f"/api/results/{identifier}").status_code == 404
    assert client.get(f"/api/results/{identifier}/export").status_code == 404


def test_external_operation_failure_without_overall_deadline_is_valid_terminal_json(api_client, monkeypatch):
    from agent.runtime.execution_budget import BudgetExceeded
    client, server, user = api_client
    agent = server.agent_for(server.workspace(user["id"]))
    def fail(*args, **kwargs):
        raise BudgetExceeded("Model operation safeguard reached", code="MODEL_DEADLINE", stage="structured_planning")
    monkeypatch.setattr(agent, "ask", fail)
    response = client.post("/api/chat/ask", json={"question": "Analyze the collection"})
    assert "Infinity" not in response.text and "NaN" not in response.text
    error = next(data for kind, data in events(response) if kind == "error")
    assert error["code"] == "MODEL_DEADLINE" and error["remaining_budget"] is None
    assert not server.workspace(user["id"]).active_requests


def test_validation_performance_logs_do_not_echo_model_or_filter_contents(caplog):
    from agent.reasoning.engine import ReasoningEngine
    class Provider:
        def generate_analysis(self, *args):
            raise ValueError("private-filter-fixture-do-not-log")
    _, result, _ = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {}, {})
    assert result["error"]["code"] == "ANALYSIS_VALIDATION_FAILED"
    assert "analysis_validation_failed" in caplog.text
    assert "private-filter-fixture-do-not-log" not in caplog.text


def test_explicit_date_wire_normalization_keeps_operands_and_never_guesses_unit():
    from agent.reasoning.requirements import normalize_expression_wire
    from agent.reasoning.analytical_ir import Expression as E, col
    expression = {"kind": "aggregate", "op": "date_trunc", "args": [
        col("s", "recorded").model_dump(exclude_defaults=True), {"kind": "literal", "value": "MONTH"}]}
    assert normalize_expression_wire(expression) == 2
    parsed = E.model_validate(expression)
    assert parsed.kind == "date" and parsed.unit == "month" and parsed.args == [col("s", "recorded")]
    ambiguous = {"kind": "date", "op": "date_trunc", "args": [{"kind": "literal", "value": "month"},
        {"kind": "literal", "value": "year"}]}
    assert normalize_expression_wire(ambiguous) == 0 and ambiguous.get("unit") is None
    conflicting = {"kind": "date", "op": "date_trunc", "unit": "year", "args": [
        col("s", "recorded").model_dump(), {"kind": "literal", "value": "month"}]}
    assert normalize_expression_wire(conflicting) == 0 and len(conflicting["args"]) == 2
    unary = {"kind": "binary", "op": "is_null", "args": [col("s", "recorded").model_dump()]}
    assert normalize_expression_wire(unary) == 1 and E.model_validate(unary).kind == "unary"


def test_live_month_oracle_accepts_only_calendar_start_or_month_label():
    from scripts.validate_live_restoration import monthly_answer_matches
    expected = [("2026-08", 100), ("2026-09", 200)]
    assert monthly_answer_matches([{"month": "2026-08-01", "total": 100}, {"month": "2026-09-01 00:00:00", "total": 200}], expected)
    assert not monthly_answer_matches([("2026-08-10", 100), ("2026-09-10", 200)], expected)
    assert not monthly_answer_matches([("2026-08-01", 101), ("2026-09-01", 200)], expected)


def test_relative_comparison_rejects_missing_time_operations_and_one_period():
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], expressions=[
        N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])], [("total", "number")])
    question = "Compare this month's reading with the previous month's reading"
    assert any(d.constraint == "time_window" and "no executable date" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)
    current = date.today().replace(day=1)
    predicate = E(kind="binary", op="ge", args=[col("s", "recorded"), literal(current.isoformat())])
    p.nodes.insert(1, Node(id="f", kind="filter", inputs=["s"], predicate=predicate))
    p.nodes[-1].inputs = ["f"]
    p.nodes[-1].expressions[0].expression.args[0].ref = "f"
    assert any("every represented date range" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)
    predicate.args[1].value = (current - timedelta(days=1)).replace(day=1).isoformat()
    # The omission check is deliberately not a proof of the full comparison.
    assert not any("every represented date range" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)


def test_compiled_verification_failure_does_not_poison_the_plan_cache(connector, monkeypatch):
    import agent.reasoning.engine as engine_module
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, schema):
            self.calls += 1
            return associated_model_json(grouped(), payload)
    real_verify = engine_module.verify_sql_artifact
    def reject_once(*args, **kwargs):
        if provider.calls == 1:
            raise ValueError("Synthetic compiled-verification failure")
        return real_verify(*args, **kwargs)
    monkeypatch.setattr(engine_module, "verify_sql_artifact", reject_once)
    provider = Provider()
    engine = engine_module.ReasoningEngine(provider)
    first = engine.run("Analyze readings", sql_schema(), {"synth": connector}, {})[1]
    assert first["error"]["stage"] == "compiled_query_verification"
    _, second, metrics = engine.run("Analyze readings", sql_schema(), {"synth": connector}, {})
    assert provider.calls == 2 and second["verification"]["status"] == "VERIFIED"
    assert metrics["cache_hits"] == 0


def test_ancestor_label_lookup_after_aggregation_preserves_filtered_rows(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="group_id", expression=col("s", "parent_id")), N(name="title", expression=col("g", "title")), N(name="value", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["group_id"], grain=["group_id"],
            expressions=[N(name="group_id", expression=col("j", "group_id")), N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "value")]))]),
        Node(id="f", kind="filter", inputs=["a"], predicate=E(kind="binary", op="gt", args=[col("a", "total"), literal(5)])),
        Node(id="o", kind="project", inputs=["f"], expressions=[N(name="title", expression=col("j", "title")), N(name="total", expression=col("f", "total"))])],
        [("title", "string"), ("total", "number")])
    schema = sql_schema()
    report, _ = verify_plan(p, schema)
    assert not report.verified
    fixed, changed = deterministic_repair(p, report, schema)
    assert fixed and "o" in changed
    assert verify_plan(fixed, schema)[0].verified, "; ".join(d.reason for d in verify_plan(fixed, schema)[0].failures)
    assert execute_sql(fixed, connector)["rows"] == [{"title": "a", "total": 10}]
    schema["sql"]["databases"]["synth"]["relationships"] = []
    unsafe, _ = deterministic_repair(p, verify_plan(p, schema)[0], schema)
    assert not unsafe or not verify_plan(unsafe, schema)[0].verified


def test_unrequested_proven_entity_key_can_be_hidden_without_removing_rows(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["key"], grain=["key"],
        expressions=[N(name="key", expression=col("s", "parent_id")), N(name="records", expression=E(kind="aggregate", op="count"))]),
        source("g", "Groups"), Node(id="j", kind="join", inputs=["a", "g"],
            predicate=E(kind="binary", op="eq", args=[col("a", "key"), col("g", "id")]),
            expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="records", expression=col("a", "records"))])],
        [("title", "string"), ("records", "integer")])
    schema = sql_schema()
    report, _ = verify_plan(p, schema)
    assert not report.verified
    fixed, _ = deterministic_repair(p, report, schema)
    assert fixed and verify_plan(fixed, schema)[0].verified
    assert {r["title"]: r["records"] for r in execute_sql(fixed, connector)["rows"]} == {"a": 2, "b": 1}
    p.requirements[0].outputs = ["key"]
    required, _ = deterministic_repair(p, verify_plan(p, schema)[0], schema)
    assert not required or not verify_plan(required, schema)[0].verified


def test_explicit_count_threshold_is_repaired_only_for_one_proven_count_source(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.reasoning.schema_repairs import repair_count_threshold
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["key"], grain=["key"],
        expressions=[N(name="key", expression=col("s", "parent_id")), N(name="records", expression=E(kind="aggregate", op="count", args=[col("s", "id")]))]),
        source("g", "Groups"), Node(id="j", kind="join", inputs=["a", "g"],
            predicate=E(kind="binary", op="eq", args=[col("a", "key"), col("g", "id")]),
            expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="records", expression=col("a", "records"))])],
        [("title", "string"), ("records", "integer")])
    question = "Show groups with more than 1 observations"
    schema = sql_schema()
    report, ctx = verify_plan(p, schema, question)
    assert any(d.constraint == "question_values" for d in report.failures)
    fixed, _ = deterministic_repair(p, report, schema, question)
    assert fixed and verify_plan(fixed, schema, question)[0].verified
    assert execute_sql(fixed, connector)["rows"] == [{"title": "a", "records": 2}]
    assert not repair_count_threshold(p.model_copy(deep=True), schema, ctx, "Show groups with more than 1 unknown entries")
    assert not repair_count_threshold(p.model_copy(deep=True), schema, ctx, question + " or title is x")
    conflicting = p.model_copy(deep=True)
    conflicting.nodes.append(Node(id="f", kind="filter", inputs=["j"], predicate=E(kind="binary", op="gt", args=[col("j", "records"), literal(3)])))
    conflicting.output = "f"
    _, context = verify_plan(conflicting, schema, question)
    assert not repair_count_threshold(conflicting, schema, context, question)


def test_mean_of_entity_totals_reuses_unfiltered_series_instead_of_raw_records(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="value", expression=col("s", "reading"))]),
        Node(id="series", kind="aggregate", inputs=["j"], group_by=["key", "title"], grain=["key", "title"], expressions=[
            N(name="key", expression=col("j", "key")), N(name="title", expression=col("j", "title")),
            N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "value")]))]),
        Node(id="mean", kind="aggregate", inputs=["s"], expressions=[N(name="benchmark", expression=E(kind="aggregate", op="avg", args=[col("s", "reading")]))]),
        Node(id="b", kind="join", inputs=["series", "mean"], predicate=literal(True), expressions=[
            N(name="title", expression=col("series", "title")), N(name="total", expression=col("series", "total")), N(name="benchmark", expression=col("mean", "benchmark"))]),
        Node(id="f", kind="filter", inputs=["b"], predicate=E(kind="binary", op="gt", args=[col("b", "total"), col("b", "benchmark")])),
        Node(id="o", kind="project", inputs=["f"], expressions=[N(name="title", expression=col("f", "title")), N(name="total", expression=col("f", "total"))])],
        [("title", "string"), ("total", "number")])
    question = "Find groups whose total reading exceeds the overall average group total reading"
    schema = sql_schema()
    report, _ = verify_plan(p, schema, question)
    assert any(d.constraint == "entity_mean" for d in report.failures)
    fixed, _ = deterministic_repair(p, report, schema, question)
    assert fixed and verify_plan(fixed, schema, question)[0].verified
    assert next(n for n in fixed.nodes if n.id == "mean").inputs == ["series"]
    assert execute_sql(fixed, connector)["rows"] == []  # 10 is not greater than the per-group mean 10.
    restricted = p.model_copy(deep=True)
    restricted.nodes.insert(3, Node(id="subset", kind="filter", inputs=["j"], predicate=E(kind="binary", op="gt", args=[col("j", "value"), literal(5)])))
    aggregate = next(n for n in restricted.nodes if n.id == "series")
    aggregate.inputs = ["subset"]
    for named in aggregate.expressions:
        for value in named.expression.walk():
            if value.kind == "column": value.ref = "subset"
    attempted, _ = deterministic_repair(restricted, verify_plan(restricted, schema, question)[0], schema, question)
    assert not attempted or not verify_plan(attempted, schema, question)[0].verified


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_per_group_selection_replaces_global_limit_and_rejects_wrong_partition(connector, backend):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col, literal
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql, execute_frame, excel_schema
    p = plan([source(backend=backend), Node(id="ranked", kind="sort", inputs=["s"], limit=1,
        order_by=[Order(expression=col("s", "reading"), descending=True)]),
        Node(id="o", kind="project", inputs=["ranked"], expressions=[N(name=name, expression=col("ranked", name)) for name in ("id", "bucket", "reading")])],
        [("id", "integer"), ("bucket", "string"), ("reading", "number")])
    p.contract.max_rows = 1
    schema = sql_schema() if backend == "sql" else excel_schema()
    question = "Show the top 1 records by reading within each bucket"
    report, _ = verify_plan(p, schema, question)
    assert any(d.constraint == "question_operations" and "per group" in d.reason for d in report.failures)
    fixed, _ = deterministic_repair(p, report, schema, question)
    assert fixed
    assert verify_plan(fixed, schema, question)[0].verified, "; ".join(d.reason for d in verify_plan(fixed, schema, question)[0].failures)
    assert fixed.contract.max_rows is None
    result = execute_sql(fixed, connector) if backend == "sql" else execute_frame(fixed)
    rows = result["rows"]
    assert {r["bucket"]: r["id"] for r in rows} == {"x": 2, "y": 3, None: 4}
    assert any("Equal primary sort values" in text for text in result["assumptions"])
    wrong = fixed.model_copy(deep=True)
    window = next(e.expression for n in wrong.nodes for e in n.expressions if e.expression.kind == "window")
    window.partition_by[0].name = "id"
    assert any(d.constraint == "question_operations" and "selection" in d.reason for d in verify_plan(wrong, schema, question)[0].failures)
    reversed_rank = fixed.model_copy(deep=True)
    ranking_window = next(e.expression for n in reversed_rank.nodes for e in n.expressions if e.expression.kind == "window")
    ranking_window.order_by[0].descending = False
    assert any(d.constraint == "question_operations" and "direction" in d.reason for d in verify_plan(reversed_rank, schema, question)[0].failures)
    conditional = fixed.model_copy(deep=True)
    selected = next(n for n in conditional.nodes if n.id.endswith("_filter") and n.predicate)
    selected.predicate = E(kind="binary", op="or", args=[selected.predicate, literal(True)])
    assert any(d.constraint == "question_operations" and "selection" in d.reason for d in verify_plan(conditional, schema, question)[0].failures)


def test_monthly_aggregation_repairs_calendar_grain_and_executes_reference_answer(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    from test_atlas_v2 import source, plan, execute_sql
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["period"], grain=["period"],
        expressions=[N(name="period", expression=col("s", "recorded")),
                     N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])],
        [("period", "datetime"), ("total", "number")], grain=["period"], unique=True)
    question = "Show monthly reading totals"
    report, _ = verify_plan(p, sql_schema(), question)
    assert any(d.constraint == "time_window" and "individual date" in d.reason for d in report.failures)
    fixed, changed = deterministic_repair(p, report, sql_schema(), question)
    assert fixed and "a" in changed and verify_plan(fixed, sql_schema(), question)[0].verified
    rows = execute_sql(fixed, connector)["rows"]
    assert {str(r["period"])[:10]: r["total"] for r in rows} == {"2025-01-01": 10, "2025-02-01": 10}
    assert any("individual date" in d.reason for d in verify_plan(p, sql_schema(), "Show daily reading totals")[0].failures)
    from agent.verification.question_constraints import requested_calendar_grain
    assert requested_calendar_grain("Show fiscal monthly totals") is None
    assert requested_calendar_grain("Show monthly and yearly totals") is None
