"""Autonomous calculations use source evidence, not model-authored definitions."""
import copy
import json
import sqlite3

import pandas as pd
import pytest
from test_atlas_v2 import associated_model_json, plan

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
from agent.reasoning.requirements import physical_schema, RequirementExtractor
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import metric_resolution_evidence
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from execution.sql_executor import SQLExecutor
from metadata.schema_inspector import inspect_dataframe


@pytest.fixture(params=["sql", "xlsx", "csv"])
def authored_measures(request, tmp_path, monkeypatch):
    frame = pd.DataFrame({"site": ["A", "A", "B", "B"], "sell": [5., 10., 4., 6.],
                          "cost": [3., 6., 1., None], "units": [2, 1, 4, 1], "settled": [10., 10., 16., 6.]})
    metadata = {"sell": {"unit": "USD/item", "description": "Unit selling price"},
                "cost": {"unit": "USD/item", "description": "Unit cost"},
                "units": {"unit": "item", "description": "Units sold"},
                "settled": {"unit": "USD", "description": "Revenue", "aggregation": "sum"}}
    connector = None
    if request.param == "sql":
        path = tmp_path / "events.db"
        with sqlite3.connect(path) as db: frame.to_sql("Events", db, index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="events")
        physical = connector.get_schema_metadata()
        for name, details in metadata.items(): physical["tables"]["Events"]["columns"][name].update(details)
        schema = {"sql": {"databases": {"events": physical}}, "excel": {}}
        source = SourceReference(kind="sql", source_id="events", table="Events")
        table = physical["tables"]["Events"]
    else:
        path = tmp_path / ("events." + request.param)
        if request.param == "xlsx":
            frame.to_excel(path, index=False)
            frame = pd.read_excel(path)
        else:
            frame.to_csv(path, index=False)
            frame = pd.read_csv(path)
        frame.attrs["column_metadata"] = metadata
        table = inspect_dataframe(frame, "Events")
        schema = {"sql": {"databases": {}}, "excel": {"Events": table}}
        source = SourceReference(kind="excel", source_id="Events", table="Events")
    # Source-author equation, not supplied by the question or proposal provider.
    table["description"] = "Profit means SUM((sell - cost) * units)"
    yield schema, source, connector, frame
    if connector: connector.close()


def metric_plan(source, metric="Profit", wrong=False):
    calculation = E(kind="binary", op="mul", args=[E(kind="binary", op="add" if wrong else "sub",
        args=[col("s", "sell"), col("s", "cost")]), col("s", "units")])
    value = E(kind="aggregate", op="sum", args=[calculation if metric == "Profit" else col("s", "settled")])
    return plan([Node(id="s", kind="source", source=source),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["site"], grain=["site"], expressions=[
            N(name="site", expression=col("s", "site")), N(name=metric, expression=value)]),
        Node(id="o", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", metric), descending=True)])],
        [("site", "string"), (metric, "number")])


@pytest.mark.parametrize("metric,expected", [("Profit", [{"site": "B", "Profit": 12}, {"site": "A", "Profit": 8}]),
                                            ("Revenue", [{"site": "B", "Revenue": 22}, {"site": "A", "Revenue": 20}])])
def test_source_evidence_automatically_resolves_and_executes(authored_measures, metric, expected):
    schema, source, connector, frame = authored_measures
    question = f"Show {metric} by site descending"
    p = metric_plan(source, metric)
    records = metric_resolution_evidence(question, schema)
    record = next(m for m in records if m["requested_metric"] == metric)
    assert record["aggregation"] == "sum"
    assert record["unit_dimensions"] == {"USD": 1}
    assert record["null_policy"]["arithmetic"] == "propagate"
    assert not p.definitions
    report, context = verify_plan(p, schema, question)
    assert report.verified, [(d.constraint, d.reason) for d in report.failures]
    if metric == "Profit": assert context.shapes["a"].fields[metric].unit == "USD"
    if connector:
        artifact = SQLCompiler().compile(p, schema, question=question)
        rows = SQLExecutor(connector).execute(artifact.query)["rows"]
    else:
        compiler = DataFrameCompiler()
        rows = compiler.execute(compiler.compile(p, schema, question=question), {"Events": frame}, schema,
                                question=question, max_rows=100)["rows"]
    assert rows == expected


def test_model_gets_semantics_but_cannot_change_equation(authored_measures):
    schema, source, _, _ = authored_measures
    captured = {}
    class Provider:
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            return associated_model_json(metric_plan(source, wrong=True), request)
    p = RequirementExtractor(Provider()).propose("Show Profit by site", schema)
    assert captured["metric_resolutions"]
    report, _ = verify_plan(p, schema, "Show Profit by site")
    assert not report.verified
    assert any(d.constraint == "defined_metric" for d in report.failures)
    assert not any(d.category == "USER_AMBIGUITY" for d in report.failures)


def test_mere_roles_or_model_hints_do_not_prove_a_formula(authored_measures):
    schema, source, _, _ = authored_measures
    schema = copy.deepcopy(schema)
    table = schema["sql"]["databases"]["events"]["tables"]["Events"] if source.kind == "sql" else schema["excel"]["Events"]
    table.pop("description")
    schema["semantic_hints"] = {"Profit": "Profit means SUM((sell - cost) * units)"}
    assert not metric_resolution_evidence("Show Profit by site", schema)
    assert not verify_plan(metric_plan(source), schema, "Show Profit by site")[0].verified


@pytest.mark.parametrize("defect", ["missing", "type", "unit"])
def test_resolution_rejects_unsupported_operands(authored_measures, defect):
    schema, source, _, _ = authored_measures
    schema = copy.deepcopy(schema)
    fields = (schema["sql"]["databases"]["events"]["tables"]["Events"] if source.kind == "sql" else schema["excel"]["Events"])["columns"]
    if defect == "missing": fields.pop("cost")
    elif defect == "type": fields["cost"]["type"] = "text"
    else: fields["cost"]["unit"] = "EUR/item"
    assert not metric_resolution_evidence("Show Profit by site", schema)
    assert not verify_plan(metric_plan(source), schema, "Show Profit by site")[0].verified


@pytest.mark.parametrize("defect", ["missing", "type", "unit"])
def test_declared_operand_cannot_be_omitted_to_claim_metric_evidence(authored_measures, defect):
    from agent.reasoning.analytical_ir import Definition
    schema, source, _, _ = authored_measures
    schema = copy.deepcopy(schema)
    table = schema["sql"]["databases"]["events"]["tables"]["Events"] if source.kind == "sql" else schema["excel"]["Events"]
    schema["verified_definitions"] = {"profit": table["description"]}
    if defect == "missing": table["columns"].pop("cost")
    elif defect == "type": table["columns"]["cost"]["type"] = "text"
    else: table["columns"]["cost"]["unit"] = "EUR/item"
    candidate = metric_plan(source)
    candidate.nodes[1].expressions[1].expression = E(kind="aggregate", op="sum", args=[
        E(kind="binary", op="mul", args=[col("s", "sell"), col("s", "units")])])
    candidate.definitions = [Definition(id="profit", text=table["description"], evidence="verified", origin="metadata")]
    candidate.nodes[1].definitions = ["profit"]
    report, _ = verify_plan(candidate, schema, "Show Profit by site")
    assert not report.verified
    assert any(d.constraint == "business_definition" and d.category == "SCHEMA_RESOLUTION_FAILURE"
               for d in report.failures)


def test_metadata_survives_schema_serialization(authored_measures):
    schema, source, _, _ = authored_measures
    physical = physical_schema(schema)
    fields = (physical["sql"]["databases"]["events"]["tables"]["Events"] if source.kind == "sql" else physical["excel"]["Events"])["columns"]
    assert fields["settled"]["description"] == "Revenue"
    assert fields["sell"]["unit"] == "USD/item"
    from metadata.schema_inspector import compact_schema
    compact = copy.deepcopy(schema)
    if source.kind == "excel":
        compact["excel"]["Events"] = compact_schema(schema["excel"]["Events"])
        assert compact["excel"]["Events"]["columns"]["settled"]["description"] == "Revenue"


def test_evidence_backed_repair_avoids_second_model_call(authored_measures):
    schema, source, connector, frame = authored_measures
    class Provider:
        calls = 0
        def generate_analysis(self, system, request, grammar):
            self.calls += 1
            return associated_model_json(metric_plan(source, wrong=True), request)
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("Show Profit by site descending", schema,
        {"events": connector} if connector else {}, {"Events": frame} if not connector else {})
    assert result["verification"]["status"] == "VERIFIED", result
    assert result["rows"] == [{"site": "B", "Profit": 12}, {"site": "A", "Profit": 8}]
    assert not result.get("clarification")
    assert provider.calls == 1 and metrics["successful_repairs"] == 1
    assert any(m["implementations"] and m["plan_verified"] for m in result["analysis_audit"]["metric_resolutions"])


@pytest.mark.parametrize('defect',['copied_expression','wrong_direction'])
def test_ordering_reuses_aggregate_and_honors_explicit_direction(authored_measures,defect):
    from agent.reasoning.tot_controller import deterministic_repair
    schema,source,connector,frame=authored_measures
    p=metric_plan(source)
    if defect=='copied_expression':
        repeated=p.nodes[1].expressions[1].expression.model_copy(deep=True)
        for value in repeated.walk():
            if value.kind=='column': value.ref='a'
        p.nodes[-1].order_by.insert(0,Order(expression=repeated,descending=False))
    else:p.nodes[-1].order_by[0].descending=False
    question='Show Profit by site sorted by Profit descending'
    report,_=verify_plan(p,schema,question)
    assert not report.verified
    fixed,affected=deterministic_repair(p,report,schema,question)
    assert 'o' in affected and fixed.nodes[1].group_by==p.nodes[1].group_by
    assert [(e.name,e.expression) for e in fixed.nodes[1].expressions]==[(e.name,e.expression) for e in p.nodes[1].expressions]
    assert verify_plan(fixed,schema,question)[0].verified
    if connector: rows=SQLExecutor(connector).execute(SQLCompiler().compile(fixed,schema,question=question).query)['rows']
    else:
        compiler=DataFrameCompiler()
        rows=compiler.execute(compiler.compile(fixed,schema,question=question),{'Events':frame},schema,question=question,max_rows=100)['rows']
    assert rows==[{'site':'B','Profit':12},{'site':'A','Profit':8}]


def test_quantity_ranking_cannot_use_transaction_count(authored_measures):
    schema, source, connector, frame = authored_measures
    p=plan([Node(id='s',kind='source',source=source),
        Node(id='a',kind='aggregate',inputs=['s'],group_by=['site'],grain=['site'],expressions=[
            N(name='site',expression=col('s','site')),N(name='Units',expression=E(kind='aggregate',op='sum',args=[col('s','units')]))]),
        Node(id='o',kind='sort',inputs=['a'],limit=1,order_by=[Order(expression=col('a','Units'),descending=True),Order(expression=col('a','site'))])],
        [('site','string'),('Units','number')])
    question='Show the most-sold site'
    assert verify_plan(p,schema,question)[0].verified
    bad=copy.deepcopy(p);bad.nodes[1].expressions[1].expression.op='count'
    assert any('quantity measure' in d.reason for d in verify_plan(bad,schema,question)[0].failures)
    if connector: rows=SQLExecutor(connector).execute(SQLCompiler().compile(p,schema,question=question).query)['rows']
    else:
        compiler=DataFrameCompiler()
        rows=compiler.execute(compiler.compile(p,schema,question=question),{'Events':frame},schema,question=question,max_rows=100)['rows']
    assert rows==[{'site':'B','Units':5}]


def test_raw_measure_alias_needs_semantic_evidence(authored_measures):
    schema, source, _, _=authored_measures
    schema=copy.deepcopy(schema)
    table=schema['sql']['databases']['events']['tables']['Events'] if source.kind=='sql' else schema['excel']['Events']
    table.pop('description')
    p=plan([Node(id='s',kind='source',source=source),Node(id='o',kind='project',inputs=['s'],expressions=[
        N(name='Profit',expression=col('s','settled'))])],[('Profit','number')])
    assert any(d.category=='USER_AMBIGUITY' for d in verify_plan(p,schema,'Show Profit')[0].failures)


def test_source_average_definition_does_not_require_user_redefinition(authored_measures):
    schema, source, _, _=authored_measures
    table=schema['sql']['databases']['events']['tables']['Events'] if source.kind=='sql' else schema['excel']['Events']
    table['columns']['sell']['description']='Quality means AVG(sell)'
    p=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=['site'],grain=['site'],expressions=[
        N(name='site',expression=col('s','site')),N(name='Quality',expression=E(kind='aggregate',op='avg',args=[col('s','sell')]))])],
        [('site','string'),('Quality','number')])
    report,_=verify_plan(p,schema,'Show Quality by site')
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]


def test_ratio_uses_staged_aggregate_aliases(authored_measures):
    schema, source, connector, frame = authored_measures
    schema["verified_definitions"] = {"yield": "Yield means SUM(settled) / SUM(units)"}
    p = plan([Node(id="s", kind="source", source=source),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["site"], grain=["site"], expressions=[
            N(name="site", expression=col("s", "site")),
            N(name="n", expression=E(kind="aggregate", op="sum", args=[col("s", "settled")])),
            N(name="d", expression=E(kind="aggregate", op="sum", args=[col("s", "units")]))]),
        Node(id="o", kind="derive", inputs=["a"], expressions=[N(name="site", expression=col("a", "site")),
            N(name="Yield", expression=E(kind="binary", op="div", args=[col("a", "n"), col("a", "d")]))])],
        [("site", "string"), ("Yield", "number")])
    question = "Show Yield by site"
    assert verify_plan(p, schema, question)[0].verified
    if connector:
        rows = SQLExecutor(connector).execute(SQLCompiler().compile(p, schema, question=question).query)["rows"]
    else:
        compiler = DataFrameCompiler()
        rows = compiler.execute(compiler.compile(p, schema, question=question), {"Events": frame}, schema, question=question, max_rows=100)["rows"]
    assert {r["site"]: r["Yield"] for r in rows} == pytest.approx({"A": 20/3, "B": 22/5})


def test_explicit_user_formula_is_resolved(authored_measures):
    schema, source, _, _ = authored_measures
    question = "Yield = SUM(settled) / SUM(units); show Yield by site"
    evidence = metric_resolution_evidence(question, schema)
    assert any(m["requested_metric"] == "Yield" and m["resolution_type"] == "user_formula" for m in evidence)


def test_real_computed_column_is_a_supported_measure(tmp_path, monkeypatch):
    path = tmp_path / "computed.db"
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE Events(site TEXT, a REAL, b REAL, Net REAL GENERATED ALWAYS AS (a-b))')
        db.executemany('INSERT INTO Events(site,a,b) VALUES (?,?,?)', [('A',8,3),('A',4,2),('B',9,1)])
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    c = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="events")
    try:
        schema = {"sql": {"databases": {"events": c.get_schema_metadata()}}, "excel": {}}
        assert schema["sql"]["databases"]["events"]["tables"]["Events"]["columns"]["Net"]["computed"]
        source = SourceReference(kind="sql", source_id="events", table="Events")
        p = plan([Node(id="s",kind="source",source=source),Node(id="a",kind="aggregate",inputs=["s"],group_by=["site"],grain=["site"],expressions=[
            N(name="site",expression=col("s","site")),N(name="Net",expression=E(kind="aggregate",op="sum",args=[col("s","Net")]))])],
            [("site","string"),("Net","number")])
        assert verify_plan(p,schema,"Show total Net by site")[0].verified
        rows = SQLExecutor(c).execute(SQLCompiler().compile(p,schema,question="Show total Net by site").query)["rows"]
        assert {r['site']:r['Net'] for r in rows} == {'A':7,'B':8}
    finally: c.close()


@pytest.mark.parametrize("backend", ["sql", "xlsx", "csv"])
@pytest.mark.parametrize("related", [True, False])
def test_multi_source_derivation_requires_relationship_and_rate_grain(tmp_path, monkeypatch, backend, related):
    receipts = pd.DataFrame({'id':[1,2,3,4], 'site':['A','A','B','B'], 'cost_id':[1,2,3,3],
                             'sell':[5.,10.,4.,6.], 'units':[2,1,4,1]})
    costs = pd.DataFrame({'cost_id':[1,2,3], 'cost':[3.,6.,1.]})
    frames = {'Receipts':receipts,'Costs':costs}
    connector = None
    if backend == 'sql':
        path=tmp_path/'joined.db'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE Costs(cost_id INTEGER PRIMARY KEY,cost REAL)')
            db.execute('CREATE TABLE Receipts(id INTEGER PRIMARY KEY,site TEXT,cost_id INTEGER REFERENCES Costs(cost_id),sell REAL,units INTEGER)')
            for name, frame in frames.items(): frame.to_sql(name,db,if_exists='append',index=False)
        monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT',str(tmp_path))
        connector=SQLAlchemyConnector('',0,'','',str(path),dialect='sqlite',connection_id='events')
        db_schema=connector.get_schema_metadata()
        if not related: db_schema['relationships']=[]
        schema={'sql':{'databases':{'events':db_schema}},'excel':{}}
        tables=db_schema['tables']
    else:
        for name, frame in frames.items():
            path=tmp_path/(name+'.'+backend)
            if backend=='xlsx': frame.to_excel(path,index=False); frames[name]=pd.read_excel(path)
            else: frame.to_csv(path,index=False); frames[name]=pd.read_csv(path)
        tables={name:inspect_dataframe(frame,name) for name,frame in frames.items()}
        tables['Costs']['columns']['cost_id'].update(primary_key=True,nullable=False)
        tables['Receipts']['columns']['id'].update(primary_key=True,nullable=False)
        schema={'sql':{'databases':{}},'excel':tables}
    for table, field, unit in [('Receipts','sell','USD/item'),('Receipts','units','item'),('Costs','cost','USD/item')]:
        tables[table]['columns'][field]['unit']=unit
    def src(name): return SourceReference(kind='sql' if connector else 'excel', source_id='events' if connector else name,table=name)
    if not connector and related:
        schema['verified_relationships']=[{'left':{'source':src('Receipts').model_dump(),'columns':['cost_id']},
                                           'right':{'source':src('Costs').model_dump(),'columns':['cost_id']}}]
    schema['verified_definitions']={'profit':'Profit means SUM((Receipts.sell - Costs.cost) * Receipts.units)'}
    calculation=E(kind='binary',op='mul',args=[E(kind='binary',op='sub',args=[col('j','sell'),col('j','cost')]),col('j','units')])
    p=plan([Node(id='r',kind='source',source=src('Receipts')),Node(id='c',kind='source',source=src('Costs')),
        Node(id='j',kind='join',inputs=['r','c'],predicate=E(kind='binary',op='eq',args=[col('r','cost_id'),col('c','cost_id')]),expressions=[
            N(name='site',expression=col('r','site')),N(name='sell',expression=col('r','sell')),
            N(name='units',expression=col('r','units')),N(name='cost',expression=col('c','cost'))]),
        Node(id='a',kind='aggregate',inputs=['j'],group_by=['site'],grain=['site'],expressions=[
            N(name='site',expression=col('j','site')),N(name='Profit',expression=E(kind='aggregate',op='sum',args=[calculation]))])],
        [('site','string'),('Profit','number')])
    question='Show Profit by site'
    try:
        evidence=metric_resolution_evidence(question,schema)
        report,_=verify_plan(p,schema,question)
        if not related:
            assert not evidence and not report.verified
            assert any(d.constraint=='join_relationship' for d in report.failures)
            return
        assert evidence and report.verified,[(d.constraint,d.reason) for d in report.failures]
        assert len(evidence[0]['source_bindings'])==2
        if connector: rows=SQLExecutor(connector).execute(SQLCompiler().compile(p,schema,question=question).query)['rows']
        else:
            compiler=DataFrameCompiler()
            rows=compiler.execute(compiler.compile(p,schema,question=question),frames,schema,question=question,max_rows=100)['rows']
        assert {r['site']:r['Profit'] for r in rows}=={'A':8,'B':17}
        # A replicated rate cannot be added as though it were a transaction amount.
        bad=copy.deepcopy(p)
        bad.nodes[-1].expressions[1].expression=E(kind='aggregate',op='sum',args=[col('j','cost')])
        assert any(d.constraint=='join_cardinality' for d in verify_plan(bad,schema,question)[0].failures)
    finally:
        if connector: connector.close()
