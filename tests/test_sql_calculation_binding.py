"""SQL-only calculation proofs, scoping and independent SQLite results."""
from decimal import Decimal
import sqlite3

import pytest
import sqlglot
from test_atlas_v2 import plan

from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
    SourceReference,
)
from agent.reasoning.tot_controller import deterministic_repair
from agent.verification.compiled_query_verifier import verify_sql_artifact
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import metric_resolution_evidence
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from execution.sql_executor import SQLExecutor


@pytest.fixture
def ledger(tmp_path,monkeypatch):
    path=tmp_path/'ledger.db'
    rows=[(1,'A',10,3,2),(2,'A',6,2,1),(3,'B',9,4,3),(4,'B',None,None,0),(5,'C',7,2,0)]
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE Ledger(id INTEGER PRIMARY KEY, site TEXT, charged INTEGER, expense INTEGER, units INTEGER, net_row NUMERIC GENERATED ALWAYS AS ((charged-expense)*units) STORED)')
        db.executemany('INSERT INTO Ledger(id,site,charged,expense,units) VALUES (?,?,?,?,?)',rows)
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT',str(tmp_path))
    connector=SQLAlchemyConnector('',0,'','',str(path),connection_id='fixture',dialect='sqlite')
    database=connector.get_schema_metadata()
    fields=database['tables']['Ledger']['columns']
    fields['charged']['unit']=fields['expense']['unit']='USD'
    fields['units']['unit']='item'
    schema={'sql':{'databases':{'fixture':database}},'excel':{}}
    source=SourceReference(kind='sql',source_id='fixture',table='Ledger')
    yield schema,source,connector,rows
    connector.close()


def aggregate():
    return Node(id='a',kind='aggregate',inputs=['s'],group_by=['site'],grain=['site'],expressions=[
        N(name='site',expression=col('s','site')),N(name='n',expression=E(kind='aggregate',op='sum',args=[col('s','charged')])),
        N(name='d',expression=E(kind='aggregate',op='sum',args=[col('s','units')]))])


def ratio(source,broken=False,drop=False):
    nodes=[Node(id='s',kind='source',source=source),aggregate()]
    incoming='a'
    if drop:
        nodes.append(Node(id='p',kind='project',inputs=['a'],expressions=[N(name='site',expression=col('a','site')),N(name='n',expression=col('a','n'))]))
        incoming='p'
    expression=col(incoming,'Efficiency') if broken else E(kind='binary',op='div',args=[col(incoming,'n'),col(incoming,'d')])
    nodes.append(Node(id='o',kind='derive',inputs=[incoming],expressions=[N(name='site',expression=col(incoming,'site')),N(name='Efficiency',expression=expression)]))
    return plan(nodes,[('site','string'),('Efficiency','number')])


def execute(candidate,schema,connector,question):
    report,ctx=verify_plan(candidate,schema,question)
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]
    artifact=SQLCompiler().compile(candidate,schema,question=question)
    verify_sql_artifact(artifact,candidate,schema,question=question)
    return SQLExecutor(connector).execute(artifact.query)['rows'],artifact


def repaired(candidate,schema,question):
    result,_=deterministic_repair(candidate,verify_plan(candidate,schema,question)[0],schema,question)
    assert result
    return result


@pytest.mark.parametrize('drop',[False,True])
def test_missing_calculation_uses_existing_aggregate_outputs(ledger,drop):
    schema,source,connector,data=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    candidate=ratio(source,broken=True,drop=drop)
    question='Show Efficiency by site'
    fixed=repaired(candidate,schema,question)
    rows,artifact=execute(fixed,schema,connector,question)
    expression=next(n for n in fixed.nodes if n.id=='o').expressions[-1].expression
    assert expression.kind=='binary' and all(v.kind!='aggregate' for v in expression.walk())
    assert all(v.ref==('p' if drop else 'a') for v in expression.walk() if v.kind=='column')
    expected={}
    for site in {row[1] for row in data}:
        charged=[Decimal(row[2]) for row in data if row[1]==site and row[2] is not None]
        units=sum(Decimal(row[4]) for row in data if row[1]==site)
        expected[site]=float(sum(charged)/units) if charged and units else None
    observed={r['site']:r['Efficiency'] for r in rows}
    assert observed['C'] is None
    assert {k:observed[k] for k in ('A','B')}==pytest.approx({k:expected[k] for k in ('A','B')})
    assert not any(column.name=='Efficiency' and column.table=='Ledger' for column in sqlglot.parse_one(artifact.query.sql).find_all(sqlglot.exp.Column))


@pytest.mark.parametrize('description',['Turnover','Total Turnover'])
@pytest.mark.parametrize('question',['Show Turnover by site','Show sum Turnover by site'])
def test_source_semantics_and_operation_need_no_extra_registered_definition(ledger,description,question):
    schema,source,connector,data=ledger
    schema['sql']['databases']['fixture']['tables']['Ledger']['columns']['charged'].update(description=description,aggregation='sum')
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=['site'],grain=['site'],expressions=[
        N(name='site',expression=col('s','site')),N(name='Total Turnover',expression=E(kind='aggregate',op='sum',args=[col('s','charged')]))])],
        [('site','string'),('Total Turnover','number')])
    assert metric_resolution_evidence(question,schema)
    rows,_=execute(candidate,schema,connector,question)
    assert {r['site']:r['Total Turnover'] for r in rows}=={'A':16,'B':9,'C':7}


def test_total_qualifier_does_not_authorize_an_average(ledger):
    schema,_,_,_=ledger
    schema['sql']['databases']['fixture']['tables']['Ledger']['columns']['charged'].update(description='Total Turnover',aggregation='sum')
    assert not metric_resolution_evidence('Show average Turnover by site',schema)


@pytest.mark.parametrize('spelling',['CHARGED','Charged','charged'])
def test_formula_binds_to_the_unique_inspected_sql_operand(ledger,spelling):
    schema,source,connector,data=ledger
    schema['verified_definitions']={'turnover':'Turnover means SUM('+spelling+')'}
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=['site'],grain=['site'],expressions=[
        N(name='site',expression=col('s','site')),N(name='Turnover',expression=E(kind='aggregate',op='sum',args=[col('s','charged')]))])],
        [('site','string'),('Turnover','number')])
    rows,_=execute(candidate,schema,connector,'Show Turnover by site')
    assert {r['site']:r['Turnover'] for r in rows}=={'A':16,'B':9,'C':7}


@pytest.mark.parametrize('coefficient',['9007199254740993','9.007199254740993e15'])
def test_integer_formula_literals_are_not_rounded_through_float(ledger,coefficient):
    schema,source,connector,data=ledger
    schema['verified_definitions']={'adjusted':'Adjusted means SUM(charged) * ('+coefficient+' - 9007199254740992)'}
    candidate=ratio(source)
    candidate.nodes[-1].expressions[-1]=N(name='Adjusted',expression=E(kind='binary',op='mul',args=[col('a','n'),
        E(kind='binary',op='sub',args=[E(kind='literal',value=9007199254740993),E(kind='literal',value=9007199254740992)])]))
    candidate.contract.fields[-1].name='Adjusted'
    rows,artifact=execute(candidate,schema,connector,'Show Adjusted by site')
    assert 9007199254740993 in artifact.query.parameters
    assert {r['site']:r['Adjusted'] for r in rows}=={'A':16,'B':9,'C':7}


@pytest.mark.parametrize('lost',[False,True])
def test_row_calculation_is_preserved_before_sum(ledger,lost):
    schema,source,connector,data=ledger
    schema['verified_definitions']={'net':'Net means SUM((charged-expense)*units)'}
    calculation=E(kind='binary',op='mul',args=[E(kind='binary',op='sub',args=[col('s','charged'),col('s','expense')]),col('s','units')])
    nodes=[Node(id='s',kind='source',source=source),Node(id='d',kind='derive',inputs=['s'],expressions=[N(name='site',expression=col('s','site')),N(name='row_value',expression=calculation)])]
    incoming='d'
    if lost:
        nodes.append(Node(id='p',kind='project',inputs=['d'],expressions=[N(name='site',expression=col('d','site'))]));incoming='p'
    nodes.extend([Node(id='a',kind='aggregate',inputs=[incoming],group_by=['site'],grain=['site'],expressions=[N(name='site',expression=col(incoming,'site')),
        N(name='m1',expression=E(kind='aggregate',op='sum',args=[col(incoming,'row_value')]))]),Node(id='o',kind='project',inputs=['a'],expressions=[
        N(name='site',expression=col('a','site')),N(name='Net',expression=col('a','m1'))])])
    candidate=plan(nodes,[('site','string'),('Net','number')])
    fixed=repaired(candidate,schema,'Show Net by site') if lost else candidate
    rows,_=execute(fixed,schema,connector,'Show Net by site')
    reference={site:sum((Decimal(c)-Decimal(e))*Decimal(u) for _,s,c,e,u in data if s==site and c is not None and e is not None)
        for site in ('A','B','C')}
    assert {r['site']:r['Net'] for r in rows}==reference=={'A':18,'B':15,'C':0}
    assert 'Net' not in verify_plan(fixed,schema,'Show Net by site')[1].shapes['s'].fields


@pytest.mark.parametrize('consumer',['sort','window','filter'])
def test_repaired_calculation_alias_is_visible_to_downstream_sql_operations(ledger,consumer):
    schema,source,connector,data=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    candidate=ratio(source,broken=True)
    if consumer=='sort':node=Node(id='z',kind='sort',inputs=['o'],order_by=[Order(expression=col('o','Efficiency'),descending=True)])
    elif consumer=='filter':node=Node(id='z',kind='filter',inputs=['o'],predicate=E(kind='binary',op='gt',args=[col('o','Efficiency'),E(kind='literal',value=4)]))
    else:
        node=Node(id='z',kind='derive',inputs=['o'],expressions=[N(name='site',expression=col('o','site')),N(name='Efficiency',expression=col('o','Efficiency')),
            N(name='position',expression=E(kind='window',op='rank',order_by=[Order(expression=col('o','Efficiency'),descending=True)]))])
        from agent.reasoning.analytical_ir import OutputField
        candidate.contract.fields.append(OutputField(name='position',dtype='integer',requirements=['r']))
    node.requirements=['r'];candidate.nodes.append(node);candidate.output='z'
    question='' if consumer=='filter' else 'Show Efficiency by site'
    # Metadata resolution requires the requested metric; filtering is stated
    # explicitly so the ordinary question-value verifier also checks it.
    if consumer=='filter':question='Show Efficiency by site above 4'
    fixed=repaired(candidate,schema,question)
    rows,artifact=execute(fixed,schema,connector,question)
    if consumer=='filter':assert rows==[{'site':'A','Efficiency':pytest.approx(16/3)}]
    else:assert rows[0]['site']=='A'
    if consumer=='window':assert rows[0]['position']==1
    assert artifact.query.sql.count('WITH')==1


@pytest.mark.parametrize('dialect',['mssql','mysql'])
def test_calculated_sql_has_separate_aggregate_and_scalar_alias_scopes(ledger,dialect):
    schema,source,_,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    candidate=repaired(ratio(source,broken=True),schema,'Show Efficiency by site')
    schema['sql']['databases']['fixture']['dialect']=dialect
    artifact=SQLCompiler().compile(candidate,schema,question='Show Efficiency by site')
    verify_sql_artifact(artifact,candidate,schema,question='Show Efficiency by site')
    tree=sqlglot.parse_one(artifact.query.sql,read='tsql' if dialect=='mssql' else dialect)
    ctes=list(tree.find_all(sqlglot.exp.CTE))
    assert len(ctes)==3
    assert len(list(ctes[1].find_all(sqlglot.exp.Sum)))==2
    assert not list(ctes[2].find_all(sqlglot.exp.Sum))


def test_sql_computed_source_definition_remains_usable(ledger):
    schema,source,connector,data=ledger
    field=schema['sql']['databases']['fixture']['tables']['Ledger']['columns']['net_row']
    assert field['computed']['sqltext']
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=['site'],grain=['site'],expressions=[
        N(name='site',expression=col('s','site')),N(name='net_row',expression=E(kind='aggregate',op='sum',args=[col('s','net_row')]))])],
        [('site','string'),('net_row','number')])
    rows,_=execute(candidate,schema,connector,'Show sum net_row by site')
    assert {r['site']:r['net_row'] for r in rows}=={'A':18,'B':15,'C':0}


@pytest.mark.parametrize('defect',['operand','formula','group','units','unknown_alias'])
def test_sql_calculation_rejections_are_preserved(ledger,defect):
    schema,source,_,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    candidate=ratio(source)
    if defect=='operand':candidate.nodes[1].expressions[1].expression.args[0].name='missing'
    elif defect=='formula':candidate.nodes[-1].expressions[-1].expression.op='mul'
    elif defect=='group':candidate.nodes[1].group_by=['not_a_group']
    elif defect=='units':
        schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged-expense)'}
        schema['sql']['databases']['fixture']['tables']['Ledger']['columns']['expense']['unit']='EUR'
    else:candidate.nodes[-1].expressions[-1].expression=col('s','unproduced')
    report=verify_plan(candidate,schema,'Show Efficiency by site')[0]
    assert not report.verified
    with pytest.raises(ValueError,match='verified plan'):
        SQLCompiler().compile(candidate,schema,question='Show Efficiency by site')


def test_dropped_aggregate_cannot_be_carried_across_distinct(ledger):
    schema,source,_,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    candidate=ratio(source,broken=True,drop=True)
    candidate.nodes[2].duplicates='distinct'
    fixed=repaired(candidate,schema,'Show Efficiency by site')
    assert not verify_plan(fixed,schema,'Show Efficiency by site')[0].verified
    assert 'd' not in {e.name for e in fixed.nodes[2].expressions}


def test_renamed_aggregate_outputs_are_reused_by_identity(ledger):
    schema,source,connector,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    candidate=ratio(source,broken=True)
    candidate.nodes.insert(2,Node(id='p',kind='project',inputs=['a'],expressions=[
        N(name='site',expression=col('a','site')),N(name='first',expression=col('a','n')),N(name='second',expression=col('a','d'))]))
    candidate.nodes[-1].inputs=['p']
    candidate.nodes[-1].expressions[0].expression=col('p','site')
    candidate.nodes[-1].expressions[-1].expression=col('p','Efficiency')
    fixed=repaired(candidate,schema,'Show Efficiency by site')
    rows,_=execute(fixed,schema,connector,'Show Efficiency by site')
    assert {r['site']:r['Efficiency'] for r in rows}=={'A':pytest.approx(16/3),'B':3,'C':None}
    assert [arg.name for arg in fixed.nodes[-1].expressions[-1].expression.args]==['first','second']


def test_direct_aggregate_metric_uses_its_existing_output_alias(ledger):
    schema,source,connector,_=ledger
    schema['verified_definitions']={'turnover':'Turnover means SUM(charged)'}
    candidate=plan([Node(id='s',kind='source',source=source),aggregate(),
        Node(id='o',kind='project',inputs=['a'],expressions=[N(name='site',expression=col('a','site')),
            N(name='Turnover',expression=col('a','Turnover'))])],[('site','string'),('Turnover','integer')])
    fixed=repaired(candidate,schema,'Show Turnover by site')
    rows,_=execute(fixed,schema,connector,'Show Turnover by site')
    assert {r['site']:r['Turnover'] for r in rows}=={'A':16,'B':9,'C':7}
    assert fixed.nodes[-1].expressions[-1].expression==col('a','n')


def test_per_group_ranking_uses_aggregated_calculation_and_preserves_ties(ledger,tmp_path):
    schema,source,connector,_=ledger
    schema['verified_definitions']={'value':'value means SUM(charged - expense)'}
    with sqlite3.connect(tmp_path/'ledger.db') as db:
        db.execute("INSERT INTO Ledger(id,site,charged,expense,units) VALUES (6,'D',8,3,1),(7,'D',9,4,2)")
    candidate=plan([Node(id='s',kind='source',source=source),
        Node(id='a',kind='aggregate',inputs=['s'],group_by=['site','units'],grain=['site','units'],expressions=[
            N(name='site',expression=col('s','site')),N(name='units',expression=col('s','units')),
            N(name='value',expression=E(kind='aggregate',op='sum',args=[E(kind='binary',op='sub',args=[col('s','charged'),col('s','expense')])]))]),
        Node(id='w',kind='derive',inputs=['a'],expressions=[N(name=name,expression=col('a',name)) for name in ['site','units','value']]+[
            N(name='position',expression=E(kind='window',op='rank',partition_by=[col('a','site')],order_by=[Order(expression=col('a','value'),descending=True)]))]),
        Node(id='o',kind='filter',inputs=['w'],predicate=E(kind='binary',op='eq',args=[col('w','position'),E(kind='literal',value=1)]))],
        [('site','string'),('units','integer'),('value','number'),('position','integer')])
    rows,_=execute(candidate,schema,connector,'Show value')
    assert {(r['site'],r['units'],r['value'],r['position']) for r in rows}=={('A',2,7,1),('B',3,5,1),('C',0,5,1),('D',1,5,1),('D',2,5,1)}
