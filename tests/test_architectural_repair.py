"""Schema-independent regressions at the repaired pipeline boundaries."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from test_atlas_v2 import (
    associated_model_json,
    connector,
    grouped,
    plan,
    source,
    sql_schema,
)
from test_output_contract_coverage import case, extract

from agent.reasoning.ambiguity_resolver import ClarificationResponse, PendingAnalysis
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
)
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.quantitative_semantics import quantitative_context
from agent.reasoning.question_operations import selection_facts
from agent.reasoning.tot_controller import deterministic_repair, ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.runtime.reasoning_cache import fingerprint
from agent.source_ranker import select_best_source
from agent.verification.plan_verifier import verify_plan


@pytest.mark.parametrize("count", [1, 7, 23, 117, 1003])
@pytest.mark.parametrize("unit", ["days", "months", "years"])
def test_ranking_and_temporal_window_have_independent_counts(count, unit):
    question = f"Find the top {count} units by total amount during the last 4 {unit}"
    facts = selection_facts(question)
    assert len(facts) == 1 and facts[0].count == count and facts[0].ranking
    context = quantitative_context(question)
    assert len(context["temporal"]) == 1 and context["temporal"][0]["kind"] == "rolling_window"
    assert [(fact["role"], fact["value"]) for fact in context["quantities"]] == [("limit", str(count))]


@pytest.mark.parametrize("words,count", [("twenty-seven", 27), ("one hundred and seventeen", 117),
    ("two thousand three hundred and five", 2305), ("one million two hundred thousand and nine", 1200009), ("1,237", 1237)])
def test_spelled_and_grouped_counts_keep_the_complete_entity_phrase(words, count):
    fact, = selection_facts(f"Find the {words} units with the highest total amount")
    assert fact.count == count and fact.dimension_text == "units"


def test_spelled_month_window_uses_calendar_arithmetic_at_leap_day():
    context = quantitative_context("Show observations from the last twelve months",
        reference=datetime(2032, 2, 29, 14, 32, tzinfo=timezone.utc))
    fact, = context["temporal"]
    assert fact["start"] == "2031-02-28T14:32:00+00:00" and fact["unit"] == "month"
    assert selection_facts("Show observations from the last twelve months") == []


def routing_schema():
    return {"sql": {"databases": {
        "incomplete": {"dialect": "sqlite", "tables": {"AmountArchive": {"columns": {"Amount": "real"}}}},
        "complete": {"dialect": "sqlite", "tables": {"Entries": {"columns": {
            "Amount": "real", "Sector": "text", "Recorded": "datetime"}}}}
    }}, "excel": {}}


def test_complete_coverage_outranks_a_source_name_score():
    schema = routing_schema()
    selected = select_best_source("Show AmountArchive total Amount by Sector during the last 7 months", schema)
    assert selected["database_id"] == "complete" and selected["coverage_complete"]


def test_missing_fields_reopen_scope_instead_of_certifying_a_partial_source():
    schema = routing_schema()
    del schema["sql"]["databases"]["complete"]["tables"]["Entries"]["columns"]["Recorded"]
    selected = select_best_source("Show total Amount by Sector during the last 7 months", schema)
    assert not selected["coverage_complete"] and "temporal field" in selected["missing_requirements"]


def test_clock_columns_cannot_satisfy_calendar_source_coverage():
    schema = routing_schema()
    schema["sql"]["databases"]["incomplete"]["tables"]["AmountArchive"]["columns"]["Recorded"] = "time"
    selected = select_best_source("Show AmountArchive total Amount during the last 7 months", schema)
    assert selected["database_id"] == "complete" and selected["coverage_complete"]


def test_same_schema_is_not_proof_of_equivalent_data():
    schema = routing_schema()
    schema["sql"]["databases"]["incomplete"] = deepcopy(schema["sql"]["databases"]["complete"])
    selected = select_best_source("Show total Amount by Sector", schema)
    assert selected["tied"] and not selected["equivalent_replicas"]
    assert not selected["semantic_resolution_possible"]


def test_duplicate_connections_use_canonical_id_only_with_identical_access_identity():
    schema = routing_schema()
    schema["sql"]["databases"]["incomplete"] = deepcopy(schema["sql"]["databases"]["complete"])
    properties = dict(dialect="sqlite", host="", port=0, database_name="same-physical-file", username="")
    connectors = {key: SimpleNamespace(**properties) for key in schema["sql"]["databases"]}
    selected = select_best_source("Show total Amount by Sector", schema, connectors)
    assert not selected["tied"] and selected["equivalent_replicas"] and selected["database_id"] == "complete"
    connectors["incomplete"].username = "another-identity"
    assert select_best_source("Show total Amount by Sector", schema, connectors)["tied"]


def test_complete_entity_identity_breaks_a_preliminary_routing_tie():
    columns = {"key": {"type": "integer", "pk": True, "nullable": False}, "Amount": "real"}
    schema = {"sql": {"databases": {key: {"tables": {"Units": {"columns": deepcopy(columns)}}} for key in ("one", "two")}}}
    schema["sql"]["databases"]["one"]["tables"]["Units"]["columns"]["key"]["pk"] = False
    selected = select_best_source("Find the top 7 Units by total Amount", schema)
    assert selected["database_id"] == "two" and selected["coverage_complete"] and not selected["tied"]


def test_automatic_routing_keeps_distinct_tied_populations_unresolved(monkeypatch):
    from agent.orchestrator import DataAgent
    agent = DataAgent()
    schema = routing_schema()
    schema["sql"]["databases"]["incomplete"] = deepcopy(schema["sql"]["databases"]["complete"])
    monkeypatch.setattr(agent, "build_schema_context", lambda **kwargs: schema)
    monkeypatch.setattr(agent.planner, "_select_source_semantically", lambda *args: pytest.fail("Identical evidence cannot justify a model coin toss"))
    agent.reasoning_engine = ReasoningEngine(object())
    _, result, metrics = agent.ask("Show total Amount by Sector")
    assert result["error"]["code"] == "SOURCE_UNRESOLVED" and metrics["model_calls"] == 0
    assert not result.get("clarification") and result["rows"] == []


@pytest.mark.parametrize("reply", ["synth", "sqlite"])
def test_legacy_source_reply_never_enters_the_analytical_question(reply, connector):
    schema = sql_schema()
    original = "Count rows in Observations"
    pending = PendingAnalysis(original, fingerprint(schema), [], None, ["legacy source prompt"], "chat",
                              clarification_kind="source_scope")
    engine = ReasoningEngine(object())
    p, result, metrics = engine.run(reply, schema, {"synth": connector}, {}, scope="chat",
        resume_id=pending.id, pending_state=pending.to_dict())
    assert result["verification"]["status"] == "VERIFIED" and metrics["model_calls"] == 0
    assert [clause.text for clause in p.question_clauses] == [original]
    assert all(reply not in requirement.evidence for requirement in p.requirements)
    _, repeated, _ = engine.run(reply, schema, {}, {}, scope="chat", resume_id=pending.id, pending_state=pending.to_dict())
    assert repeated["verification"]["status"] == "INVALID"


@pytest.mark.parametrize("kind", ["metric_definition", "temporal_definition"])
def test_definition_responses_are_targeted_context_and_keep_original_clauses(kind, connector):
    schema, original = sql_schema(), "Analyze readings"
    pending = PendingAnalysis(original, fingerprint(schema), [], grouped(), ["definition"], "chat",
        clarification_kind=kind, clarification_targets=["requested-definition"])
    captured = {}
    class Provider:
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)
    p, result, _ = ReasoningEngine(Provider()).run("Use the stated column sum", schema, {"synth": connector}, {},
        scope="chat", resume_id=pending.id, pending_state=pending.to_dict())
    assert result["verification"]["status"] == "VERIFIED"
    assert captured["question"] == original and len(captured["clauses"]) == 1
    assert captured["clarifications"] == [{"kind": kind, "targets": ["requested-definition"], "value": "Use the stated column sum"}]
    assert captured["conversation"][-1]["content"] == "Use the stated column sum"
    assert len(p.question_clauses) == 1


def test_unrelated_question_does_not_restore_a_stale_clarification(connector):
    pending = PendingAnalysis("unrelated original", "old-schema", [], grouped(), ["definition"], "chat")
    p, result, _ = ReasoningEngine(object()).run("Show first 2 records from Observations", sql_schema(), {"synth": connector}, {},
        scope="chat", resume_id=pending.id, pending_state=pending.to_dict())
    assert result["verification"]["status"] == "VERIFIED"
    assert all("unrelated" not in clause.text for clause in p.question_clauses)


def test_invalid_clarification_kind_and_empty_reply_are_rejected():
    from pydantic import ValidationError
    with pytest.raises(ValidationError): ClarificationResponse(kind="routing_text", targets=["analysis"], value="x")
    with pytest.raises(ValidationError): ClarificationResponse(kind="source_scope", targets=["analysis"], value="")


def test_legacy_untyped_source_state_is_migrated_and_type_reply_cannot_choose_between_databases():
    schema = sql_schema("mssql")
    schema["sql"]["databases"]["other"] = deepcopy(schema["sql"]["databases"]["synth"])
    pending = PendingAnalysis("Show total reading by bucket", fingerprint(schema), [], None,
        ["Multiple sources match. Which database should supply the records?"], "chat")
    assert PendingAnalysis.from_dict(pending.to_dict()).clarification_kind == "source_scope"
    _, result, metrics = ReasoningEngine(object()).run("mssql", schema, {}, {}, scope="chat",
        resume_id=pending.id, pending_state=pending.to_dict())
    assert result["error"]["code"] == "SOURCE_UNRESOLVED" and metrics["model_calls"] == 0
    assert not result.get("clarification")


def test_model_cannot_reintroduce_a_manual_source_selection_prompt():
    from agent.reasoning.analytical_ir import Definition
    class Provider:
        def generate_analysis(self, system, request, grammar):
            p = grouped()
            p.definitions = [Definition(id="scope", origin="unresolved", evidence="",
                text="Which database should supply this analysis?")]
            return associated_model_json(p, request)
    _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {}, {})
    assert result["error"]["code"] == "SOURCE_UNRESOLVED" and not result.get("clarification")
    assert result["rows"] == [] and metrics["model_calls"] == 1


@pytest.mark.parametrize("count", [3, 7, 17, 103])
@pytest.mark.parametrize("label", ["Unit_Code", "Service Area"])
def test_compact_alias_normalization_precedes_group_projection_and_grain(count, label):
    wire, schema, _, _ = case(label=label)
    wire["nodes"][0]["expressions"]["display"] = ["s0", label]
    wire["contract"]["fields"][0]["name"] = "display"
    wire["nodes"][-1]["limit"] = count
    question = f"Find the {count} {label} with the highest total Amount"
    p = extract(wire, schema, question)
    aggregate = next(node for node in p.nodes if node.kind == "aggregate")
    assert aggregate.group_by == aggregate.grain == ["display"]
    assert verify_plan(p, schema, question)[0].verified


def reference_plan(*, window=False, composite=False, total=False):
    """One entity metric followed by a group reference, with no guessed keys."""
    schema = sql_schema()
    columns = schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]
    columns["cluster"] = {"type": "integer", "nullable": False}
    if composite:
        schema["sql"]["databases"]["synth"]["tables"]["Cohorts"] = {"columns": {
            "tenant": {"type": "text", "pk": True, "nullable": False},
            "key": {"type": "integer", "pk": True, "nullable": False}}}
        schema["sql"]["databases"]["synth"]["relationships"] = [{"from_table": "Observations", "from_columns": ["bucket", "cluster"],
            "to_table": "Cohorts", "to_columns": ["tenant", "key"]}]
        grouping, label = ["bucket", "cluster"], "cohort"
    else:
        grouping, label = ["cluster"], "cluster"
    agg = Node(id="a", kind="aggregate", inputs=["s"], group_by=["id", *grouping], grain=["id", *grouping],
        expressions=[*[N(name=name, expression=col("s", name)) for name in ["id", *grouping]],
            N(name="measure", expression=E(kind="aggregate", op="sum" if total else "avg", args=[col("s", "reading")]))])
    if window:
        reference = Node(id="w", kind="derive", inputs=["a"], expressions=[
            *[N(name=n.name, expression=col("a", n.name)) for n in agg.expressions],
            N(name="reference", expression=E(kind="window", op="avg", args=[col("a", "measure")],
                partition_by=[col("a", name) for name in grouping], frame_end=None))])
        nodes = [source(), agg, reference]
        current = "w"
    else:
        reference = Node(id="r", kind="aggregate", inputs=["a"], group_by=grouping, grain=grouping,
            expressions=[*[N(name=name, expression=col("a", name)) for name in grouping],
                N(name="reference", expression=E(kind="aggregate", op="avg", args=[col("a", "measure")]))])
        predicate = None
        for name in grouping:
            term = E(kind="binary", op="eq", args=[col("a", name), col("r", name)])
            predicate = term if predicate is None else E(kind="binary", op="and", args=[predicate, term])
        nodes = [source(), agg, reference, Node(id="j", kind="join", inputs=["a", "r"], predicate=predicate,
            expressions=[N(name="id", expression=col("a", "id")), N(name="measure", expression=col("a", "measure")),
                N(name="reference", expression=col("r", "reference"))])]
        current = "j"
    nodes += [Node(id="f", kind="filter", inputs=[current], predicate=E(kind="binary", op="gt", args=[col(current, "measure"), col(current, "reference")]),
        expressions=[N(name="id", expression=col(current, "id")), N(name="measure", expression=col(current, "measure"))])]
    return plan(nodes, [("id", "integer"), ("measure", "number")]), schema, f"Find entries whose {'total' if total else 'average'} reading is above their {label}'s average"


@pytest.mark.parametrize("window", [False, True])
@pytest.mark.parametrize("composite", [False, True])
@pytest.mark.parametrize("total", [False, True])
def test_reference_comparison_proves_full_group_keys_and_entity_measure(window, composite, total):
    p, schema, question = reference_plan(window=window, composite=composite, total=total)
    assert verify_plan(p, schema, question)[0].verified


def test_partial_composite_group_key_is_not_a_reference_population():
    p, schema, question = reference_plan(composite=True, window=True)
    p.nodes[2].expressions[-1].expression.partition_by.pop()
    assert any("independent mean" in d.reason for d in verify_plan(p, schema, question)[0].failures)


def test_group_entity_key_takes_precedence_over_an_unverified_display_label():
    p, schema, question = reference_plan(composite=True, window=True)
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["cohort"] = {"type": "text"}
    aggregate = p.nodes[1]
    aggregate.group_by.append("cohort")
    aggregate.grain.append("cohort")
    aggregate.expressions.append(N(name="cohort", expression=col("s", "cohort")))
    p.nodes[2].expressions[-1].expression.partition_by = [col("a", "cohort")]
    assert any("independent mean" in d.reason for d in verify_plan(p, schema, question)[0].failures)


def test_running_window_cannot_stand_in_for_a_group_mean():
    p, schema, question = reference_plan(window=True)
    p.nodes[2].expressions[-1].expression.frame_end = 0
    assert any("independent mean" in d.reason for d in verify_plan(p, schema, question)[0].failures)


def test_reference_must_compare_the_requested_measure_not_an_unrelated_average():
    p, schema, question = reference_plan()
    for node in p.nodes:
        for named in node.expressions:
            for value in named.expression.walk():
                if value.kind == "column" and value.ref == "s" and value.name == "reading": value.name = "parent_id"
    assert any(d.constraint == "requirement_coverage" for d in verify_plan(p, schema, question)[0].failures)


def test_entity_total_is_not_compared_with_an_observation_mean():
    p, schema, question = reference_plan(total=True)
    reference = next(node for node in p.nodes if node.id == "r")
    reference.inputs = ["s"]
    for named in reference.expressions:
        if named.name == "reference": named.expression.args = [col("s", "reading")]
        else: named.expression.ref = "s"
    assert any(d.constraint == "requirement_coverage" for d in verify_plan(p, schema, question)[0].failures)


@pytest.mark.parametrize("window", [False, True])
@pytest.mark.parametrize("total", [False, True])
@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_group_comparisons_execute_with_independently_checked_unequal_weights(tmp_path, monkeypatch, window, total, backend):
    import pandas as pd
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.compilation.excel_compiler import DataFrameCompiler
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    from agent.verification.result_verifier import verify_result
    from metadata.schema_inspector import inspect_dataframe
    p, _, question = reference_plan(window=window, total=total)
    question += ". Use the unweighted mean of per-id entity measures as the reference."
    values = [(1, 1, 10.), (2, 1, 2.), (2, 1, 4.), (2, 1, 6.), (3, 2, 5.), (4, 2, 7.), (4, 2, 9.)]
    frame = pd.DataFrame([{"entry_key": i, "id": entity, "cluster": cluster, "reading": reading}
                          for i, (entity, cluster, reading) in enumerate(values, 1)])
    metrics = {entity: sum(value for owner, _, value in values if owner == entity) /
        (1 if total else sum(owner == entity for owner, _, _ in values)) for entity in {row[0] for row in values}}
    groups = {entity: cluster for entity, cluster, _ in values}
    expected = [{"id": entity, "measure": value} for entity, value in metrics.items()
        if value > sum(metrics[other] for other in metrics if groups[other] == groups[entity]) /
        sum(groups[other] == groups[entity] for other in metrics)]
    if backend == "sql":
        path = tmp_path / "independent.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE Observations(entry_key INTEGER PRIMARY KEY, id INTEGER, cluster INTEGER NOT NULL, reading REAL)")
            db.executemany("INSERT INTO Observations VALUES (?,?,?,?)", frame.itertuples(index=False, name=None))
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        local = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synth")
        try:
            schema = {"sql": {"databases": {"synth": local.get_schema_metadata()}}, "excel": {}}
            artifact = SQLCompiler().compile(p, schema, question=question)
            verify_sql_artifact(artifact, p, schema, question=question)
            result = verify_result(p, local.execute_select(artifact.query.sql, artifact.query.parameters))
        finally: local.close()
    else:
        p.nodes[0].source.kind, p.nodes[0].source.source_id = "excel", "Observations"
        schema = {"sql": {"databases": {}}, "excel": {"Observations": inspect_dataframe(frame, "Observations")}}
        compiler = DataFrameCompiler()
        result = verify_result(p, compiler.execute(compiler.compile(p, schema, question=question), {"Observations": frame}, schema, question=question))
    assert sorted(result["rows"], key=lambda row: row["id"]) == expected


def test_explicit_entity_weighting_rejects_an_observation_average():
    p, schema, question = reference_plan()
    reference = next(node for node in p.nodes if node.id == "r")
    reference.inputs = ["s"]
    for named in reference.expressions:
        if named.name == "reference": named.expression.args = [col("s", "reading")]
        else: named.expression.ref = "s"
    question += ". Use the unweighted mean of per-id entity measures as the reference."
    assert any(d.constraint == "requirement_coverage" for d in verify_plan(p, schema, question)[0].failures)


def test_absent_reference_binding_stays_unresolved_without_model_repair():
    p, schema, question = reference_plan()
    question = question.replace("cluster's", "unbound_group's")
    result = ToTController().search(p, schema, ExecutionBudget(), question=question,
        alternative=lambda *args: pytest.fail("Missing schema evidence is not a model repair"))
    assert not result.report.verified and any(d.observed == {"group": "unbound_group"} for d in result.report.failures)


@pytest.mark.parametrize("composite", [False, True])
def test_bare_aggregate_join_key_is_repaired_only_from_complete_unique_lineage(composite):
    p, schema, question = reference_plan(composite=composite)
    join = next(node for node in p.nodes if node.kind == "join")
    join.predicate = col("r", "cluster")
    before = p.canonical()
    report, _ = verify_plan(p, schema, question)
    repaired, _ = deterministic_repair(p, report, schema, question)
    assert p.canonical() == before
    assert repaired is not None and verify_plan(repaired, schema, question)[0].verified


def test_alternative_that_rephrases_identical_errors_is_not_repair_progress():
    wire, schema, _, question = case(False)
    p = extract(wire, schema, question)
    budget = ExecutionBudget(max_repairs=3)
    def rephrase(candidate, failures):
        candidate.requirements[0].evidence += " paraphrase"
        return candidate
    result = ToTController().search(p, schema, budget, question=question, alternative=rephrase)
    assert not result.report.verified and budget.repair_metrics["failed_model_repairs"] == 1
    assert budget.repair_metrics["progressing_repairs"] == 0
    assert any(record.get("failure_reason") == "NO_VERIFICATION_PROGRESS" for record in result.candidates)


def test_compare_word_does_not_disable_a_single_year_filter():
    p = grouped()
    report, _ = verify_plan(p, sql_schema(), "Compare total reading by bucket in 2036")
    assert any(d.constraint == "time_window" for d in report.failures)


@pytest.mark.parametrize("clock", ["06:15", "18:15:32.123456"])
def test_24_hour_clock_preserves_seconds_and_precision(clock):
    fact, = quantitative_context("Show entries after " + clock)["temporal"]
    assert fact["kind"] == "clock_time" and fact["start"] == (clock + ":00" if len(clock) == 5 else clock)


@pytest.mark.parametrize("operator,unit,args", [
    ("date_part", "year", [col("n1", "timestamp")]),
    ("date_trunc", "month", [col("n1", "timestamp")]),
    ("date_add", "month", [col("n1", "timestamp"), literal(-7)]),
    ("date_diff", "day", [col("n1", "end"), col("n1", "start")]),
    ("time_of_day", None, [col("n1", "timestamp")]),
    ("elapsed_seconds", None, [col("n1", "end"), col("n1", "start")]),
])
def test_compact_dates_round_trip_the_explicit_unit_and_operands(operator, unit, args):
    from agent.reasoning.planning_wire import compact_expression, expand_expression, proposal_schema
    expression = E(kind="date", op=operator, unit=unit, args=args)
    compact = compact_expression(expression)
    assert compact[0] == operator and E.model_validate(expand_expression(compact)) == expression
    options = proposal_schema()["$defs"]["CompactExpression"]["anyOf"]
    assert any(branch.get("prefixItems", [{}])[0].get("const") == operator for branch in options)


@pytest.mark.parametrize("year", [2024, 2031, 2040])
def test_malformed_year_filter_repairs_from_question_and_schema_without_losing_numeric_conditions(year):
    shifted = E(kind="binary", op="sub", args=[E(kind="aggregate", op="var_samp", args=[col("s", "recorded")]), literal(year)])
    wrong_date = E(kind="binary", op="and", args=[E(kind="binary", op="ge", args=[shifted, literal(0)]),
        E(kind="binary", op="lt", args=[deepcopy(shifted), literal(1)])])
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="and", args=[wrong_date,
        E(kind="binary", op="gt", args=[col("s", "reading"), literal(4)])]), expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    question = f"Show id from Observations in {year} using recorded where reading is above 4"
    original = p.canonical()
    budget = ExecutionBudget()
    result = ToTController().search(p, sql_schema(), budget, question=question)
    assert result.report.verified and p.canonical() == original
    assert budget.repair_metrics["successful_repairs"] == 1 and budget.repair_metrics["model_assisted_repair_attempts"] == 0
    predicate = next(node.predicate for node in result.plan.nodes if node.kind == "filter")
    assert any(value.kind == "date" and value.op == "date_part" and value.unit == "year" for value in predicate.walk())
    assert any(value.kind == "literal" and value.value == 4 for value in predicate.walk())


def test_compact_initial_context_keeps_only_the_needed_relationship_scope():
    from agent.reasoning.requirements import RequirementExtractor
    captured = {}
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            table = captured["schema"]["sql"]["databases"]["synth"]["tables"]["Observations"]
            return json.dumps({"wire_version": "atlas.compact.v1", "requirements": [
                {"id": "req_1", "kind": "metric", "text": "total reading", "source_clause_ids": [0]}],
                "nodes": [{"id": "n1", "kind": "aggregate", "inputs": [table["ref"]], "group_by": [],
                    "expressions": {"total": ["sum", [table["ref"], "reading"]]}, "requirements": ["req_1"]}],
                "output": "n1", "contract": {"fields": [{"name": "total", "requirements": ["req_1"]}]}})
    question = "Summarize total reading from Observations"
    p = RequirementExtractor(Provider()).propose(question, sql_schema())
    assert set(captured["schema"]["sql"]["databases"]["synth"]["tables"]) == {"Observations"}
    assert captured["source_candidates"]["sql"]["synth"] and verify_plan(p, sql_schema(), question)[0].verified


@pytest.mark.parametrize("phrase,operator,value", [("more than", "gt", 37), ("at least", "ge", 103),
    ("below", "lt", 4.2), ("at most", "le", -7)])
def test_reversed_explicit_numeric_comparison_repairs_transactionally(phrase, operator, value):
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"],
        predicate=E(kind="binary", op=operator, args=[literal(value), col("s", "reading")]),
        expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    original = p.canonical()
    budget = ExecutionBudget()
    question = f"Show id from Observations where reading is {phrase} {value}"
    result = ToTController().search(p, sql_schema(), budget, question=question)
    assert result.report.verified and p.canonical() == original
    assert budget.repair_metrics["successful_repairs"] == 1
    assert budget.repair_metrics["model_assisted_repair_attempts"] == 0
    predicate = result.plan.nodes[-1].predicate
    assert predicate.op == operator and predicate.args == [col("s", "reading"), literal(value)]


@pytest.mark.parametrize("conditional", ["or", "not"])
def test_numeric_repair_does_not_reinterpret_conditional_predicates(conditional):
    from agent.reasoning.schema_repairs import repair_question_comparisons
    wrong = E(kind="binary", op="gt", args=[literal(17), col("s", "reading")])
    predicate = E(kind="unary", op="not", args=[wrong]) if conditional == "not" else E(kind="binary", op="or", args=[wrong,
        E(kind="binary", op="eq", args=[col("s", "id"), literal(1)])])
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=predicate)], [("id", "integer")])
    _, ctx = verify_plan(p, sql_schema(), "Show id where reading is above 17")
    original = p.canonical()
    assert not repair_question_comparisons(p, ctx, "Show id where reading is above 17")
    assert p.canonical() == original


def test_numeric_repair_keeps_other_fields_with_the_same_literal():
    from agent.reasoning.schema_repairs import repair_question_comparisons
    wrong = E(kind="binary", op="gt", args=[literal(17), col("s", "reading")])
    other = E(kind="binary", op="lt", args=[col("s", "parent_id"), literal(17)])
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"],
        predicate=E(kind="binary", op="and", args=[wrong, deepcopy(other)]))], [("id", "integer")])
    _, ctx = verify_plan(p, sql_schema(), "Show id where reading is above 17")
    assert repair_question_comparisons(p, ctx, "Show id where reading is above 17") == {"f"}
    assert p.nodes[-1].predicate.args[1] == other


def test_metric_reply_changes_only_the_targeted_request_definition():
    from agent.reasoning.ambiguity_resolver import apply_clarifications
    from agent.verification.question_constraints import aggregate_definition_bindings
    schema = sql_schema()
    schema["verified_definitions"] = {"reading": "Reading means SUM(Observations.reading).", "other": "Other means COUNT(Observations.id)."}
    original = deepcopy(schema)
    updated = apply_clarifications(schema, [{"kind": "metric_definition", "targets": ["reading"],
        "value": "Reading means AVG(Observations.reading)."}])
    assert schema == original and updated["verified_definitions"]["other"] == schema["verified_definitions"]["other"]
    bindings = list(aggregate_definition_bindings("Compare reading by bucket", updated))
    assert len(bindings) == 1 and bindings[0][0].operator == "avg"


def test_temporal_reply_uses_request_timezone_at_calendar_boundary():
    from agent.reasoning.ambiguity_resolver import apply_clarifications
    schema = {"temporal_metadata": {"timezone": "Asia/Kolkata"}}
    original = deepcopy(schema)
    updated = apply_clarifications(schema, [{"kind": "temporal_definition", "targets": ["timezone"], "value": "Use UTC"}])
    now = datetime(2032, 3, 1, 1, tzinfo=ZoneInfo("Asia/Kolkata"))
    before, = quantitative_context("Show previous calendar month", schema, reference=now)["temporal"]
    after, = quantitative_context("Show previous calendar month", updated, reference=now)["temporal"]
    assert before["start"] == "2032-02-01" and after["start"] == "2032-01-01"
    assert schema == original


def test_recent_period_reply_preserves_original_explicit_temporal_requirements():
    from agent.reasoning.ambiguity_resolver import apply_clarifications
    schema = apply_clarifications({}, [{"kind": "temporal_definition", "targets": ["recent"], "value": "last 7 days"}])
    reference = datetime(2032, 3, 1, tzinfo=timezone.utc)
    fact, = quantitative_context("Show recent observations", schema, reference=reference)["temporal"]
    assert fact["kind"] == "rolling_window" and fact["origin"] == "clarification"
    assert fact["start"] == "2032-02-23T00:00:00+00:00"
    explicit, = quantitative_context("Show recent observations in February", schema, reference=reference)["temporal"]
    assert explicit["kind"] == "unresolved" and explicit["issue"]
