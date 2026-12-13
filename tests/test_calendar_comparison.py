"""Calendar comparisons preserve dated scope, metrics and composite identities."""
from copy import deepcopy
from datetime import date, datetime, timezone
import json
import sqlite3

import pytest
from test_temporal_policy import temporal_case

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
    Requirement,
)
from agent.reasoning.calendar_comparison import lower_calendar_comparison
from agent.reasoning.clause_coverage import decompose_question
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan


@pytest.fixture(autouse=True)
def calendar_clock(monkeypatch):
    import agent.reasoning.calendar_comparison as comparison
    class Clock(date):
        @classmethod
        def today(cls): return date(2025, 2, 15)
    monkeypatch.setattr(comparison, "date", Clock)
    import agent.runtime.execution_budget as runtime
    class RequestClock(datetime):
        @classmethod
        def now(cls, tz=None): return cls(2025, 2, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(runtime, "datetime", RequestClock)


def calendar_case(backend="sql", composite=False, unit="month"):
    p, schema, _, frames = temporal_case(backend, composite, unit)
    q = "Identify groups whose reading decreased compared with the previous " + unit + "."
    clauses = decompose_question(q)
    p.question_clauses = clauses
    p.requirements = [Requirement(id="req_comparison", kind="comparison", text=q, evidence=q, source_clause_ids=[c.id for c in clauses])]
    for n in p.nodes:
        n.requirements = ["req_comparison"]
        for e in n.expressions: e.requirements = ["req_comparison"]
    for f in p.contract.fields: f.requirements = ["req_comparison"]
    return p, schema, q, frames


def correlated_period_candidate(p, schema, q):
    """A model's correct periods with omitted grouping/wrong correlation wiring."""
    from agent.reasoning.calendar_comparison import calendar_change
    from agent.reasoning.temporal_policy import period_layout
    policy = calendar_change(schema, q); layout = period_layout(schema, q, policy)
    fact = Node(id="fact", kind="source", source=policy.metric.source)
    owner = Node(id="owner", kind="source", source=layout.entity)
    nodes = [fact, owner]; correlations = []
    for role, start in (("current", policy.current), ("previous", policy.previous)):
        scope = Node(id=role + "_scope", kind="filter", inputs=[fact.id], predicate=E(kind="binary", op="eq", args=[col(fact.id, layout.date_column), literal(start.isoformat())]))
        metric = Node(id=role + "_metric", kind="aggregate", inputs=[scope.id], expressions=[N(name="mean", expression=E(kind="aggregate", op=policy.metric.operator, args=[col(scope.id, policy.metric.column)]))])
        predicate = None
        for fk, pk in zip(layout.fact_keys, layout.entity_keys):
            term = E(kind="binary", op="eq", args=[col(owner.id, pk), col(metric.id, fk)])
            predicate = term if predicate is None else E(kind="binary", op="and", args=[predicate, term])
        correlation = Node(id=role + "_correlation", kind="filter", inputs=[owner.id], predicate=predicate)
        nodes += [scope, metric, correlation]; correlations.append(correlation)
    a, b = correlations; predicate = None
    for pk in layout.entity_keys:
        term = E(kind="binary", op="eq", args=[col(a.id, pk), col(b.id, pk)])
        predicate = term if predicate is None else E(kind="binary", op="and", args=[predicate, term])
    joined = Node(id="same_entity", kind="join", inputs=[a.id, b.id], predicate=predicate,
        expressions=[N(name=name, expression=col(a.id, name)) for name in layout.entity_metadata["columns"]])
    selected = Node(id="requested_change", kind="filter", inputs=[joined.id], predicate=E(kind="binary", op=policy.comparison, args=[col("current_metric", "mean"), col("previous_metric", "mean")]))
    output = Node(id="answer", kind="project", inputs=[selected.id], expressions=[N(name=f.name, expression=col("current_metric", "mean") if f.name == "mean" else col(selected.id, f.name)) for f in p.contract.fields])
    nodes += [joined, selected, output]
    for n in nodes:
        n.requirements = ["req_comparison"]
        for e in n.expressions: e.requirements = ["req_comparison"]
    payload = p.model_dump(mode="python"); payload.update(nodes=[n.model_dump(mode="python") for n in nodes], output=output.id)
    return AnalyticalPlan.model_validate(payload)


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("composite", [False, True])
@pytest.mark.parametrize("unit", ["month", "year"])
@pytest.mark.parametrize("strategy", ["repair", "correlated_repair", "deterministic"])
def test_calendar_comparison_executes_both_dated_entity_metrics(tmp_path, monkeypatch, backend, composite, unit, strategy):
    from agent.compilation.excel_compiler import DataFrameCompiler
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_dataframe_artifact, verify_sql_artifact
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from execution.sql_executor import SQLExecutor
    p, schema, q, frames = calendar_case(backend, composite, unit)
    if strategy == "correlated_repair": p = correlated_period_candidate(p, schema, q)
    if strategy == "deterministic":
        from agent.reasoning.deterministic_planner import resolve_deterministic
        decision = resolve_deterministic(q, schema)
        assert decision.strategy == "bound_calendar_comparison" and decision.plan
        p = decision.plan
    original = p.canonical()
    search = ToTController().search(p, schema, ExecutionBudget(max_reasoning_calls=0), question=q)
    assert search.report.verified, [(d.constraint, d.reason) for d in search.report.failures]
    assert search.repairs == (0 if strategy == "deterministic" else 1) and p.canonical() == original
    if backend == "excel":
        c = DataFrameCompiler(); artifact = c.compile(search.plan, schema, question=q)
        verify_dataframe_artifact(artifact, search.plan, schema, question=q)
        result = c.execute(artifact, frames, schema, question=q)
    else:
        path = tmp_path / "calendar.db"
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE "Groups" (id INTEGER NOT NULL, title TEXT NOT NULL, PRIMARY KEY(id,title))' if composite else 'CREATE TABLE "Groups" (id INTEGER PRIMARY KEY, title TEXT)')
            db.execute('CREATE TABLE "Observations" (id INTEGER PRIMARY KEY, bucket TEXT, reading REAL, parent_id INT, recorded DATETIME, '
                + ('FOREIGN KEY(parent_id,bucket) REFERENCES "Groups"(id,title))' if composite else 'FOREIGN KEY(parent_id) REFERENCES "Groups"(id))'))
            for name, frame in frames.items(): frame.to_sql(name, db, if_exists="append", index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synth")
        try:
            schema["sql"]["databases"]["synth"].update(connector.get_schema_metadata())
            artifact = SQLCompiler().compile(search.plan, schema, question=q)
            verify_sql_artifact(artifact, search.plan, schema, question=q)
            result = SQLExecutor(connector).execute(artifact.query, schema=schema["sql"]["databases"]["synth"])
        finally: connector.close()
        tsql = deepcopy(schema); tsql["sql"]["databases"]["synth"].update(dialect="mssql", server_version="16.0")
        artifact = SQLCompiler().compile(search.plan, tsql, question=q)
        verify_sql_artifact(artifact, search.plan, tsql, question=q)
    expected = {"id": 1, **({"title": "a"} if composite else {}),
        **({"current_reading": 3.0, "previous_reading": 5.0} if strategy == "deterministic" else {"mean": 3.0})}
    assert result["rows"] == [expected]


def test_calendar_operator_uses_existing_engine_without_an_unnecessary_model_call():
    from agent.reasoning.engine import ReasoningEngine
    _, schema, q, frames = calendar_case("excel")
    class Provider:
        def generate_analysis(self, *args): raise AssertionError("A completely bound operator needs no planning model")
    _, result, metrics = ReasoningEngine(Provider()).run(q, schema, {}, frames)
    assert result["verification"]["status"] == "VERIFIED"
    assert result["rows"] == [{"id": 1, "current_reading": 3.0, "previous_reading": 5.0}]
    assert metrics["model_calls"] == 0 and metrics["planning_strategy"] == "bound_calendar_comparison"
    assert any("current calendar month" in text for text in result["assumptions"])


@pytest.mark.parametrize("uncertain", ["history", "extra_clause", "definition", "date", "relationship"])
def test_calendar_operator_defers_unproven_requests_to_normal_planning(uncertain):
    from agent.reasoning.deterministic_planner import resolve_deterministic
    _, schema, q, _ = calendar_case()
    history = [{"role": "user", "content": "Use an earlier scope"}] if uncertain == "history" else None
    if uncertain == "extra_clause": q = q.rstrip(".") + " and show individual observations."
    if uncertain == "definition": schema["verified_definitions"] = {}
    if uncertain == "date": schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["other_date"] = {"type": "datetime"}
    if uncertain == "relationship": schema["sql"]["databases"]["synth"]["relationships"] = []
    assert resolve_deterministic(q, schema, history).plan is None


@pytest.mark.parametrize("fault", ["wrong_day", "same_period", "swapped_metrics", "partial_correlation", "extra_filter"])
def test_period_correlation_repair_requires_all_supplied_dates_and_complete_keys(fault):
    p, schema, q, _ = calendar_case(composite=True)
    p = correlated_period_candidate(p, schema, q)
    if fault == "wrong_day": next(n for n in p.nodes if n.id == "current_scope").predicate.args[1].value = "2025-02-05"
    if fault == "same_period": next(n for n in p.nodes if n.id == "previous_scope").predicate.args[1].value = "2025-02-01"
    if fault == "swapped_metrics": next(n for n in p.nodes if n.id == "requested_change").predicate.args.reverse()
    if fault == "partial_correlation":
        n = next(n for n in p.nodes if n.id == "current_correlation"); n.predicate = n.predicate.args[0]
    if fault == "extra_filter":
        n = next(n for n in p.nodes if n.id == "current_scope"); n.predicate = E(kind="binary", op="and", args=[n.predicate, E(kind="binary", op="gt", args=[col("fact", "reading"), literal(4)])])
    assert lower_calendar_comparison(p, schema, q) is None


@pytest.mark.parametrize("fault", ["same_period", "wrong_period", "different_measure", "reverse", "or_true", "partial_key", "extra_scope", "missing_period"])
def test_calendar_verification_checks_actual_metric_scopes_and_selection(fault):
    p, schema, q, _ = calendar_case(composite=True)
    fixed = lower_calendar_comparison(p, schema, q)
    assert fixed
    prior = next(n for n in fixed.nodes if n.id == "calendar_previous")
    selected = next(n for n in fixed.nodes if n.id == "calendar_selected")
    if fault == "same_period": prior.predicate.args[0].args[1].value = "2025-02-01"
    if fault == "wrong_period": prior.predicate.args[0].args[1].value = "2024-12-01"
    if fault == "different_measure": next(n for n in fixed.nodes if n.id == "calendar_previous_metric").expressions[-1].expression.args[0].name = "parent_id"
    if fault == "reverse": selected.predicate.op = "gt"
    if fault == "or_true": selected.predicate = E(kind="binary", op="or", args=[selected.predicate, literal(True)])
    if fault == "partial_key": next(n for n in fixed.nodes if n.id == "calendar_metrics").predicate = next(n for n in fixed.nodes if n.id == "calendar_metrics").predicate.args[0]
    if fault == "extra_scope": prior.predicate = E(kind="binary", op="and", args=[prior.predicate, E(kind="binary", op="gt", args=[col(prior.inputs[0], "reading"), literal(4)])])
    if fault == "missing_period": prior.predicate = literal(True)
    assert not verify_plan(fixed, schema, q)[0].verified


@pytest.mark.parametrize("fault", ["unknown_date", "unknown_relationship", "weighted", "extra_filter", "extra_scope", "historical", "negated", "fiscal", "breakdown", "context", "wrong_metric"])
def test_calendar_lowering_refuses_unbound_or_additional_semantics(fault):
    p, schema, q, _ = calendar_case()
    if fault == "unknown_date": schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["another_date"] = {"type": "datetime"}
    if fault == "unknown_relationship": schema["sql"]["databases"]["synth"]["relationships"] = []
    if fault == "weighted": schema["verified_definitions"]["reading"] += " Use weighted averages."
    if fault == "extra_filter": p.nodes[-1].predicate.args[1] = literal(4)
    if fault == "extra_scope": q += " In the selected area."
    if fault == "historical": q += " For every month over time."
    if fault == "negated": q = q.replace("decreased", "not decreased")
    if fault == "fiscal": schema["verified_definitions"]["calendar"] = "Use a fiscal calendar for comparisons."
    if fault == "breakdown": q += " By title."
    if fault == "context":
        from agent.reasoning.analytical_ir import Definition
        p.definitions = [Definition(id="scope", origin="context", text="Use the previous year", evidence="Use the previous year")]
    if fault == "wrong_metric": p.nodes[-2].expressions[0].expression.args[0].name = "parent_id"
    original = p.canonical()
    assert lower_calendar_comparison(p, schema, q) is None
    assert p.canonical() == original


def test_calendar_comparison_discloses_current_scope_and_incomplete_period():
    from agent.reasoning.calendar_comparison import calendar_change
    _, schema, q, _ = calendar_case()
    policy = calendar_change(schema, q)
    assert policy.current == date(2025, 2, 1) and policy.previous == date(2025, 1, 1)
    assert "incomplete" in policy.disclosure and "NULL" in policy.disclosure


@pytest.mark.parametrize("fault", [None, "no_previous_date", "or_current", "wrong_partition"])
def test_verified_dated_lag_strategy_remains_available(fault):
    from agent.reasoning.temporal_policy import lower_recorded_period_policy
    p, schema, old_question, _ = temporal_case()
    fixed = lower_recorded_period_policy(p, schema, old_question)
    assert fixed
    _, _, q, _ = calendar_case()
    clauses = decompose_question(q)
    fixed.question_clauses = clauses
    fixed.requirements = [Requirement(id="req_comparison", kind="comparison", text=q, evidence=q, source_clause_ids=[c.id for c in clauses])]
    for n in fixed.nodes:
        n.requirements = ["req_comparison"]
        for e in n.expressions: e.requirements = ["req_comparison"]
    for f in fixed.contract.fields: f.requirements = ["req_comparison"]
    aggregate = next(n for n in fixed.nodes if n.id == "temporal_aggregate")
    window = next(n for n in fixed.nodes if n.id == "temporal_windows")
    selected = next(n for n in fixed.nodes if n.id == "temporal_selected")
    period = next(e.name for e in aggregate.expressions if e.expression.kind == "date")
    metric = next(e.name for e in aggregate.expressions if e.expression.kind == "aggregate")
    prior_metric = next(e.name for e in window.expressions if e.expression.op == "lag" and e.expression.args[0].name == metric)
    prior_period = next(e.name for e in window.expressions if e.expression.op == "lag" and e.expression.args[0].name == period)
    current = E(kind="binary", op="eq", args=[col(window.id, period), literal("2025-02-01")])
    previous = E(kind="binary", op="eq", args=[col(window.id, prior_period), literal("2025-01-01")])
    if fault == "no_previous_date": previous = literal(True)
    if fault == "or_current": current = E(kind="binary", op="or", args=[current, literal(True)])
    if fault == "wrong_partition":
        next(e for e in window.expressions if e.name == prior_metric).expression.partition_by = []
    selected.predicate = E(kind="binary", op="and", args=[E(kind="binary", op="lt", args=[col(window.id, metric), col(window.id, prior_metric)]), E(kind="binary", op="and", args=[current, previous])])
    report, _ = verify_plan(fixed, schema, q)
    assert report.verified is (fault is None), [(d.constraint,d.reason) for d in report.failures]


def test_calendar_oracle_preserves_selection_and_each_displayed_value(tmp_path, monkeypatch):
    from scripts import validate_live_restoration as live
    monkeypatch.setattr(live, "DIRECTORY", tmp_path)
    with sqlite3.connect(live.prepare()) as db:
        current = date.today().strftime("%Y-%m")
        historical = db.execute(next(sql for case, _, sql in live.CASES if case == 25)).fetchall()
        expected = [(name, now, prior) for name, period, now, prior in historical if period == current]
        assert len(expected) == 8
        rows = [{"restaurant_name": name, "total_sales": now} for name, now, _ in expected]
        assert live.calendar_change_answer_matches(rows, db)
        assert live.calendar_change_answer_matches([{"restaurant_name": name} for name, *_ in expected], db)
        assert live.calendar_change_answer_matches([{"restaurant_name": name, "current_sales": now, "previous_sales": prior} for name, now, prior in expected], db)
        assert not live.calendar_change_answer_matches(rows + rows[:1], db)
        assert not live.calendar_change_answer_matches(rows[:-1], db)
        assert not live.calendar_change_answer_matches([{"restaurant_name": name, "total_sales": prior} for name, now, prior in expected], db)
        assert not live.calendar_change_answer_matches([dict(row, unexpected=1) for row in rows], db)
        assert not live.calendar_change_answer_matches([dict(row, month="1990-01") for row in rows], db)


def test_sql_model_receives_complete_executable_graph_without_repeated_citations():
    from agent.compilation.model_sql import generate_verified_sql
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.reasoning.analytical_ir import Definition
    from agent.reasoning.temporal_policy import lower_recorded_period_policy
    p, schema, q, _ = temporal_case()
    fixed = lower_recorded_period_policy(p, schema, q)
    text = "Verified provenance evidence. " * 300
    schema["verified_definitions"]["provenance"] = text
    fixed.definitions.append(Definition(id="provenance", text=text, origin="metadata", evidence="workspace"))
    expected = SQLCompiler().compile(fixed, schema, question=q)
    class Provider:
        def generate_sql(self, system, request):
            payload = json.loads(request)
            assert text not in request and "question_clauses" not in payload["plan"]
            assert payload["plan"]["output"] == fixed.output
            assert {n["id"] for n in payload["plan"]["nodes"]} == {n.id for n in fixed.nodes}
            windows = [e["expression"] for n in payload["plan"]["nodes"] for e in n.get("expressions", []) if e["expression"].get("kind") == "window"]
            assert any(e["op"] == "lag" and e["partition_by"] and e["order_by"] for e in windows)
            assert any(e["op"] == "row_number" and e["order_by"][0]["descending"] for e in windows)
            assert payload["required_output_aliases"] == [f.name for f in fixed.contract.fields]
            assert payload["relationships"] and payload["tables"]
            return expected.query.model_dump_json()
    artifact, failures = generate_verified_sql(Provider(), fixed, schema, expected, ExecutionBudget())
    assert artifact.generation == "omnisql" and not failures


def test_constant_filter_reduces_a_composite_key_only_when_guaranteed():
    p, schema, q, _ = calendar_case(composite=True)
    fixed = lower_calendar_comparison(p, schema, q)
    assert fixed
    grouped = next(n for n in fixed.nodes if n.id == "calendar_current_metric")
    columns = grouped.group_by
    selected = Node(id="constant_key", kind="filter", inputs=[grouped.id], predicate=E(kind="binary", op="eq", args=[col(grouped.id, columns[-1]), literal("a")]))
    payload = fixed.model_dump(mode="python")
    payload["nodes"].append(selected.model_dump(mode="python"))
    payload["output"] = selected.id
    probe = AnalyticalPlan.model_validate(payload)
    _, ctx = verify_plan(probe, schema)
    assert frozenset(columns[:-1]) in ctx.shapes[selected.id].keys
    selected.predicate = E(kind="binary", op="or", args=[selected.predicate, literal(True)])
    payload["nodes"][-1] = selected.model_dump(mode="python")
    _, ctx = verify_plan(AnalyticalPlan.model_validate(payload), schema)
    assert frozenset(columns[:-1]) not in ctx.shapes[selected.id].keys


@pytest.mark.parametrize("extra", [None, "other_metric", "extra_scope", "unknown_date", "ambiguous_relationship"])
def test_calendar_schema_scoping_requires_complete_unambiguous_operations(extra):
    from agent.reasoning.planning_context import select_planning_schema
    _, schema, q, _ = calendar_case()
    db = schema["sql"]["databases"]["synth"]
    db["tables"]["Charges"] = deepcopy(db["tables"]["Observations"])
    db["tables"]["Charges"]["name"] = "Charges"
    db["relationships"].append({"from_table": "Charges", "from_columns": ["parent_id"], "to_table": "Groups", "to_columns": ["id"]})
    schema["verified_definitions"]["charge"] = "Group charge means SUM(Charges.reading) for each group."
    if extra == "other_metric": q = q.rstrip(".") + " and show charges."
    if extra == "extra_scope": q = q.rstrip(".") + " in another area."
    if extra == "unknown_date": db["tables"]["Observations"]["columns"]["another_date"] = {"type": "datetime"}
    if extra == "ambiguous_relationship": db["relationships"].append({"from_table": "Observations", "from_columns": ["id"], "to_table": "Groups", "to_columns": ["id"]})
    original = deepcopy(schema)
    selected = select_planning_schema(q, schema)
    tables = selected["sql"]["databases"]["synth"]["tables"]
    assert set(tables) == ({"Groups", "Observations"} if extra is None else {"Groups", "Observations", "Charges"})
    assert selected["verified_definitions"] == original["verified_definitions"]
    assert schema == original


def test_calendar_model_context_contains_verified_period_ranges_and_source_keys():
    from agent.reasoning.requirements import RequirementExtractor
    from test_atlas_v2 import associated_model_json
    p, schema, q, _ = calendar_case()
    fixed = lower_calendar_comparison(p, schema, q)
    captured = {}
    class Provider:
        def generate_analysis(self, system, request, canonical):
            captured.update(json.loads(request))
            return associated_model_json(fixed, request)
    RequirementExtractor(Provider()).propose(q, schema)
    evidence = captured["calendar_comparison_evidence"]
    assert evidence["current_range"] == {"gte": "2025-02-01", "lt": "2025-03-01"}
    assert evidence["previous_range"] == {"gte": "2025-01-01", "lt": "2025-02-01"}
    assert evidence["comparison"] == "lt" and evidence["entity_keys"] == ["id"] and evidence["fact_keys"] == ["parent_id"]
    assert evidence["metric"]["source"]["table"] == "Observations"


def test_contextual_questions_keep_broader_schema_and_model_context():
    from agent.reasoning.planning_context import select_planning_schema
    _, schema, q, _ = calendar_case()
    history = [{"role": "user", "content": "Use the earlier dated scope for this comparison."}]
    assert select_planning_schema(q, schema, history=history) is schema


def test_sql_output_allowance_scales_with_verified_query_without_changing_context(monkeypatch):
    from agent.llm_provider import LLMProvider
    from agent.compilation.model_sql import generate_verified_sql
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.runtime.execution_budget import active_budget
    from config import OLLAMA_NUM_CTX, OLLAMA_SQL_MAX_TOKENS
    p, schema, q, _ = calendar_case(composite=True)
    fixed = lower_calendar_comparison(p, schema, q)
    expected = SQLCompiler().compile(fixed, schema, question=q)
    provider = LLMProvider()
    captured = {}
    budget = ExecutionBudget()
    def chat(system, request, **options):
        captured.update(options)
        captured["input_estimate"] = provider._estimated_tokens(system + request)
        active_budget.get().consume("sql")
        return expected.query.model_dump_json()
    monkeypatch.setattr(provider, "_chat", chat)
    token = active_budget.set(budget)
    try: result, failures = generate_verified_sql(provider, fixed, schema, expected, budget)
    finally: active_budget.reset(token)
    assert result.generation == "omnisql" and not failures and budget.sql_calls == 1
    assert captured["max_tokens"] >= OLLAMA_SQL_MAX_TOKENS
    assert captured["max_tokens"] >= 2 * provider._estimated_tokens(expected.query.model_dump_json())
    assert captured["input_estimate"] + captured["max_tokens"] + 128 <= OLLAMA_NUM_CTX
    from agent.schemas import SQLQuery
    assert captured["response_schema"] == SQLQuery.model_json_schema()


@pytest.mark.parametrize("limit", [0, True, 100000])
def test_sql_output_allowance_refuses_invalid_or_out_of_context_requests(monkeypatch, limit):
    from agent.llm_provider import LLMProvider, ModelContextExceeded
    provider = LLMProvider()
    def forbidden(*args, **kwargs): raise AssertionError("An invalid allowance must not start inference")
    monkeypatch.setattr(provider, "_chat", forbidden)
    with pytest.raises(ModelContextExceeded if limit == 100000 else ValueError):
        provider.generate_sql("Verified operations", "Small context", max_tokens=limit)
