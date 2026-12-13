import copy
import sqlite3

import pandas as pd
import pytest
from test_atlas_v2 import plan
from test_atlas_v2_api import api_client

from agent.compilation.excel_compiler import DataFrameCompiler
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
    OutputField,
    SourceReference,
)
from agent.reasoning.graph_builder import stage_aggregate_calculations
from agent.reasoning.tot_controller import deterministic_repair
from agent.verification.compiled_query_verifier import (
    verify_dataframe_artifact,
    verify_sql_artifact,
)
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import (
    metric_resolution_evidence,
    metric_resolution_schema,
)
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from execution.sql_executor import SQLExecutor
from metadata.schema_inspector import inspect_dataframe


@pytest.fixture(params=[(domain,backend) for domain in ['laboratory','logistics'] for backend in ['sql','xlsx','csv']])
def unfamiliar(request,tmp_path,monkeypatch):
    domain,backend=request.param
    table,group,value,weight,state,subject = ('Assays','station','intensity','duration','quality','specimen') if domain=='laboratory' else ('Parcels','depot','mass','pieces','state','consignee')
    frame=pd.DataFrame({'id':range(1,7),group:['A','A','B','B','B','C'],value:[8.,4.,10.,None,2.,5.],
        weight:[1.,3.,2.,None,0.,0.],state:['good','bad','good','good','bad','bad'],subject:['u','v','u','u',None,None]})
    unit='points' if domain=='laboratory' else 'kg'
    attributes={value:{'unit':unit,'aliases':['Observed Value']},weight:{'unit':'item'},subject:{'allowed_aggregations':['count_distinct']}}
    connector=None
    if backend=='sql':
        path=tmp_path/'data.db'
        with sqlite3.connect(path) as db:frame.to_sql(table,db,index=False)
        monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT',str(tmp_path))
        connector=SQLAlchemyConnector('',0,'','',str(path),connection_id='fixture',dialect='sqlite')
        database=connector.get_schema_metadata();metadata=database['tables'][table]
        schema={'sql':{'databases':{'fixture':database}},'excel':{}}
        source=SourceReference(kind='sql',source_id='fixture',table=table)
    else:
        path=tmp_path/('data.'+backend)
        if backend=='xlsx':frame.to_excel(path,index=False);frame=pd.read_excel(path)
        else:frame.to_csv(path,index=False);frame=pd.read_csv(path)
        frame.attrs['column_metadata']=attributes
        metadata=inspect_dataframe(frame,table)
        schema={'sql':{'databases':{}},'excel':{table:metadata}}
        source=SourceReference(kind='excel',source_id=table,table=table)
    for name,details in attributes.items():metadata['columns'][name].update(details)
    schema['verified_definitions']={
        'load':f'Load means SUM({value} * {weight})',
        'exposure':f'Exposure means SUM({weight})',
        'index':'Index means Load / Exposure',
        'eligible':f'Eligible means SUM(CASE WHEN {state} = \'good\' THEN {value} ELSE 0 END)',
        'subjects':f'Subjects means COUNT(DISTINCT {subject})',
        'completion':f'Completion means SUM(CASE WHEN {state} = \'good\' THEN {weight} ELSE 0 END) / Exposure * 100'}
    yield schema,source,frame,connector,(group,value,weight,state,subject)
    if connector:connector.close()


def resolved_plan(fixture,metric):
    schema,source,frame,connector,names=fixture
    group=names[0];question=f'Show {metric} by {group}'
    evidence=metric_resolution_evidence(question,schema)
    metrics=[m for m in evidence if m['requested_metric']==metric]
    assert len(metrics)==1,evidence
    value=E.model_validate(metrics[0]['expression'])
    for operand in value.walk():
        if operand.kind=='column':operand.ref='s'
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=[group],grain=[group],
        expressions=[N(name=group,expression=col('s',group)),N(name=metric,expression=value)])],[(group,'string'),(metric,'integer' if metric=='Subjects' else 'number')])
    stage_aggregate_calculations(candidate)
    report,_=verify_plan(candidate,schema,question)
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]
    return candidate,question,metrics[0]


def execute_fixture(fixture,candidate,question):
    schema,source,frame,connector,_=fixture
    report,_=verify_plan(candidate,schema,question)
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]
    if connector:
        artifact=SQLCompiler().compile(candidate,schema,question=question)
        verify_sql_artifact(artifact,candidate,schema,question=question)
        return SQLExecutor(connector).execute(artifact.query)['rows']
    compiler=DataFrameCompiler();artifact=compiler.compile(candidate,schema,question=question)
    verify_dataframe_artifact(artifact,candidate,schema,question=question)
    return compiler.execute(artifact,{source.table:frame},schema,question=question,max_rows=100)['rows']


@pytest.mark.parametrize('metric',['Index','Eligible','Subjects','Completion'])
def test_unfamiliar_domains_compose_and_execute_equivalently(unfamiliar,metric):
    candidate,question,evidence=resolved_plan(unfamiliar,metric)
    rows=execute_fixture(unfamiliar,candidate,question)
    actual={row[unfamiliar[-1][0]]:row[metric] for row in rows}
    expected={'Index':{'A':5,'B':10,'C':None},'Eligible':{'A':8,'B':10,'C':0},
        'Subjects':{'A':2,'B':1,'C':0},'Completion':{'A':25,'B':100,'C':None}}[metric]
    assert actual==expected
    if metric=='Index':assert set(evidence['dependencies'])=={'load','exposure'}
    assert evidence['semantic_state']=='VERIFIED'


def test_source_authored_alias_is_bound_without_a_name_dictionary(unfamiliar):
    schema,source,frame,connector,names=unfamiliar
    evidence=metric_resolution_evidence('Show sum Observed Value by '+names[0],schema)
    selected=[m for m in evidence if m['requested_metric']=='Observed Value']
    assert len(selected)==1
    assert {binding['name'] for binding in selected[0]['source_fields']}=={names[1]}


@pytest.mark.parametrize('defect',['cycle','missing','ambiguous','nested','units'])
def test_dependency_failures_never_become_authorized(unfamiliar,defect):
    schema,source,_,_,names=unfamiliar
    value,weight=names[1:3]
    if defect=='cycle':schema['verified_definitions'].update(load='Load means Exposure',exposure='Exposure means Load')
    elif defect=='missing':schema['verified_definitions']['load']='Load means SUM(absent)'
    elif defect=='ambiguous':schema['verified_definitions']['other']=f'Load means SUM({value})'
    elif defect=='nested':schema['verified_definitions']['index']='Index means SUM(Load)'
    else:schema['verified_definitions']['index']='Index means Load - Exposure'
    result=metric_resolution_schema(f'Show Index by {names[0]}',schema)
    assert not result.get('metric_resolutions')
    assert result.get('metric_resolution_failures')


def test_inferred_dependency_cannot_be_laundered_through_an_approved_wrapper(unfamiliar):
    schema,_,_,_,names=unfamiliar
    schema['inferred_definitions']={'load':schema['verified_definitions'].pop('load')}
    schema['allow_inferred_metrics']=False
    assert not metric_resolution_evidence('Show Index',schema)
    schema['allow_inferred_metrics']=True
    candidate,question,evidence=resolved_plan(unfamiliar,'Index')
    assert evidence['semantic_state']=='INFERRED' and evidence['resolution_type']=='inferred'
    assert any(assumption.startswith('Load = SUM(') for assumption in evidence['assumptions'])
    assert {row[names[0]]:row['Index'] for row in execute_fixture(unfamiliar,candidate,question)}=={'A':5,'B':10,'C':None}
    enriched=metric_resolution_schema(question,schema);enriched['allow_inferred_metrics']=False
    assert not verify_plan(candidate,enriched,question)[0].verified


def test_row_metric_dependency_and_structural_staging_are_repaired(unfamiliar):
    schema,source,_,_,names=unfamiliar
    schema['verified_definitions']['pulse']=f'Pulse means {names[1]} * {names[2]}'
    schema['verified_definitions']['load']='Load means SUM(Pulse)'
    candidate,question,evidence=resolved_plan(unfamiliar,'Index')
    assert 'pulse' in evidence['dependencies']
    # Reconstruct the malformed one-level aggregate a planner can propose.
    expression=E.model_validate(evidence['expression'])
    for operand in expression.walk():
        if operand.kind=='column':operand.ref='s'
    malformed=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=[names[0]],grain=[names[0]],
        expressions=[N(name=names[0],expression=col('s',names[0])),N(name='Index',expression=expression)])],[(names[0],'string'),('Index','number')])
    before=verify_plan(malformed,schema,question)[0]
    assert not before.verified
    fixed,affected=deterministic_repair(malformed,before,schema,question)
    assert fixed and affected and verify_plan(fixed,schema,question)[0].verified
    assert {row[names[0]]:row['Index'] for row in execute_fixture(unfamiliar,fixed,question)}=={'A':5,'B':10,'C':None}


def test_running_totals_consume_verified_grouped_metric(unfamiliar):
    candidate,question,_=resolved_plan(unfamiliar,'Index')
    incoming=candidate.output;group=unfamiliar[-1][0]
    candidate.nodes.append(Node(id='running',kind='derive',inputs=[incoming],expressions=[
        N(name=group,expression=col(incoming,group)),N(name='Index',expression=col(incoming,'Index')),
        N(name='Running',expression=E(kind='window',op='sum',args=[col(incoming,'Index')],order_by=[Order(expression=col(incoming,group))],frame_start=None,frame_end=0))]))
    candidate.nodes.append(Node(id='ordered',kind='sort',inputs=['running'],order_by=[Order(expression=col('running',group))],requirements=['r']))
    candidate.output='ordered';candidate.contract.fields.append(OutputField(name='Running',dtype='number',requirements=['r']))
    rows=execute_fixture(unfamiliar,candidate,question+' with running sum ordered by '+group)
    assert {row[group]:row['Running'] for row in rows}=={'A':5,'B':15,'C':15}


def test_source_aggregation_constraints_are_not_overridden(unfamiliar):
    schema,source,_,_,names=unfamiliar;group,value=names[:2]
    metadata=schema['sql']['databases']['fixture']['tables'][source.table] if source.kind=='sql' else schema['excel'][source.table]
    metadata['columns'][value]['allowed_aggregations']=['avg','max']
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=[group],grain=[group],
        expressions=[N(name=group,expression=col('s',group)),N(name=value,expression=E(kind='aggregate',op='sum',args=[col('s',value)]))])],[(group,'string'),(value,'number')])
    assert not verify_plan(candidate,schema,'Show sum '+value+' by '+group)[0].verified
    resolution=metric_resolution_schema('Show sum '+value,schema)
    assert resolution.get('metric_resolution_failures')


def test_explicit_qualified_formula_preserves_decimal_constants(unfamiliar):
    schema,source,_,_,names=unfamiliar
    question=f'Gain = SUM({source.table}.{names[1]}) * 1.25'
    evidence=metric_resolution_evidence(question,schema)
    selected=[metric for metric in evidence if metric['requested_metric']=='Gain']
    assert len(selected)==1
    assert any(value.get('value')==1.25 for value in selected[0]['expression']['args'])


@pytest.mark.parametrize('dialect',['mssql','mysql'])
@pytest.mark.parametrize('unfamiliar',[('laboratory','sql'),('logistics','sql')],indirect=True)
def test_conditional_sql_uses_predicate_context_in_each_dialect(unfamiliar,dialect):
    candidate,question,_=resolved_plan(unfamiliar,'Eligible')
    schema=copy.deepcopy(unfamiliar[0]);schema['sql']['databases']['fixture']['dialect']=dialect
    artifact=SQLCompiler().compile(candidate,schema,question=question)
    verify_sql_artifact(artifact,candidate,schema,question=question)
    import sqlglot
    tree=sqlglot.parse_one(artifact.query.sql,read='tsql' if dialect=='mssql' else dialect)
    branch=next(tree.find_all(sqlglot.exp.Case)).args['ifs'][0]
    assert isinstance(branch.this.unnest(),sqlglot.exp.EQ)


def test_dependency_expansion_is_bounded(unfamiliar):
    schema,_,_,_,names=unfamiliar
    schema['verified_definitions']={'root':'Root means M0'}
    for index in range(14):schema['verified_definitions'][str(index)]=f'M{index} means M{index+1} + M{index+1}'
    schema['verified_definitions']['leaf']=f'M14 means {names[1]}'
    evidence=[];assert not metric_resolution_evidence('Show Root',schema,evidence)
    assert any('bounded' in reason for failure in evidence for reason in failure['reasons'])


def test_ambiguous_definitions_are_actionable_without_repeated_model_guesses(unfamiliar):
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import associated_model_json
    schema,source,frame,connector,names=unfamiliar
    candidate,question,_=resolved_plan(unfamiliar,'Index')
    schema['verified_definitions']['conflict']=f'Index means SUM({names[1]})'
    class Provider:
        calls=0
        def generate_analysis(self,system,raw,grammar):
            self.calls+=1
            return associated_model_json(candidate,raw)
    provider=Provider()
    _,result,metrics=ReasoningEngine(provider).run(question,schema,{'fixture':connector} if connector else {},
        {source.table:frame} if source.kind=='excel' else {})
    assert result['metric_resolution']['state']=='AMBIGUOUS',result
    assert not result['rows'] and not result.get('clarification')
    assert provider.calls==1 and metrics.get('model_assisted_repair_attempts',0)==0
    assert any(outcome['outcome']=='AMBIGUOUS' and not outcome['execution_authorized'] for outcome in result['metric_resolution']['outcomes'])


@pytest.mark.parametrize('relationship',[True,False])
def test_composition_across_independently_aggregated_sources(unfamiliar,tmp_path,relationship):
    schema,source,frame,connector,names=unfamiliar
    group,value=names[:2]
    target_frame=pd.DataFrame({'code':['A','B','C'],'goal':[6.,4.,10.]})
    if connector:
        with sqlite3.connect(tmp_path/'data.db') as db:
            db.execute('CREATE TABLE Targets(code TEXT PRIMARY KEY,goal REAL)')
            db.executemany('INSERT INTO Targets VALUES (?,?)',target_frame.itertuples(index=False,name=None))
        metadata=connector.get_schema_metadata()['tables']['Targets']
        schema['sql']['databases']['fixture']['tables']['Targets']=metadata
        target=SourceReference(kind='sql',source_id='fixture',table='Targets')
    else:
        metadata=inspect_dataframe(target_frame,'Targets');schema['excel']['Targets']=metadata
        target=SourceReference(kind='excel',source_id='Targets',table='Targets')
    source_metadata=schema['sql']['databases']['fixture']['tables'][source.table] if connector else schema['excel'][source.table]
    metadata['columns']['goal']['unit']=source_metadata['columns'][value]['unit']
    if relationship:
        # Explicit fixture-authored relationship, not a same-name heuristic.
        schema['verified_relationships']=[{'left':{'source':source.model_dump(mode='json'),'columns':[group]},
            'right':{'source':target.model_dump(mode='json'),'columns':['code']}}]
    schema['verified_definitions'].update(observed=f'Observed means SUM({source.table}.{value})',
        target='Target means SUM(Targets.goal)',achievement='Achievement means Observed / Target')
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='t',kind='source',source=target),
        Node(id='a',kind='aggregate',inputs=['s'],group_by=[group],grain=[group],expressions=[N(name=group,expression=col('s',group)),N(name='observed',expression=E(kind='aggregate',op='sum',args=[col('s',value)]))]),
        Node(id='b',kind='aggregate',inputs=['t'],group_by=['code'],grain=['code'],expressions=[N(name='code',expression=col('t','code')),N(name='target',expression=E(kind='aggregate',op='sum',args=[col('t','goal')]))]),
        Node(id='j',kind='join',inputs=['a','b'],predicate=E(kind='binary',op='eq',args=[col('a',group),col('b','code')]),expressions=[
            N(name=group,expression=col('a',group)),N(name='observed',expression=col('a','observed')),N(name='target',expression=col('b','target'))]),
        Node(id='o',kind='derive',inputs=['j'],expressions=[N(name=group,expression=col('j',group)),N(name='Achievement',expression=E(kind='binary',op='div',args=[col('j','observed'),col('j','target')]))])],[(group,'string'),('Achievement','number')])
    question='Show Achievement by '+group
    report,_=verify_plan(candidate,schema,question)
    if not relationship:
        assert not report.verified
        assert any(d.constraint in {'join_relationship','business_definition'} for d in report.failures)
        return
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]
    evidence=metric_resolution_evidence(question,schema)
    assert len(evidence)==1 and len(evidence[0]['source_bindings'])==2
    if connector:rows=execute_fixture(unfamiliar,candidate,question)
    else:
        compiler=DataFrameCompiler();artifact=compiler.compile(candidate,schema,question=question)
        verify_dataframe_artifact(artifact,candidate,schema,question=question)
        rows=compiler.execute(artifact,{source.table:frame,'Targets':target_frame},schema,question=question,max_rows=100)['rows']
    assert {row[group]:row['Achievement'] for row in rows}=={'A':2,'B':3,'C':.5}


@pytest.mark.parametrize('kind',['window','conditional','window_count','window_rank','window_lag','aggregate_count'])
def test_window_alias_cannot_establish_an_unrelated_business_metric(unfamiliar,kind):
    schema,source,_,_,names=unfamiliar
    expression=E(kind='window',op='sum',args=[col('s',names[1])],frame_start=None,frame_end=None) if kind=='window' else E(
        kind='conditional',op='case_when',args=[E(kind='literal',value=True),col('s',names[1]),E(kind='literal',value=0)])
    if kind in {'window_count','aggregate_count'}:
        expression=E(kind='aggregate' if kind=='aggregate_count' else 'window',op='count',args=[col('s',names[1])])
    elif kind in {'window_rank','window_lag'}:
        expression=E(kind='window',op='rank' if kind=='window_rank' else 'lag',args=[] if kind=='window_rank' else [col('s',names[1])],order_by=[Order(expression=col('s',names[1]))])
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='o',kind='aggregate' if kind=='aggregate_count' else 'derive',inputs=['s'],expressions=[
        N(name='UnsupportedMetric',expression=expression)])],
        [('UnsupportedMetric','number')])
    report,_=verify_plan(candidate,schema,'Count UnsupportedMetric' if kind=='aggregate_count' else 'Show UnsupportedMetric')
    assert not report.verified
    assert any(d.constraint=='business_definition' for d in report.failures)


def test_metadata_api_validates_and_persists_excel_composition_without_promotion(api_client):
    client,server,user=api_client
    payload={'definitions':{'denominator':'Denominator means COUNT(value)',
        'mean':'MeanValue means Numerator / Denominator'},
        'inferred_definitions':{'numerator':'Numerator means SUM(value)'},'allow_inferred_metrics':True}
    response=client.put('/api/analytical-metadata',json=payload)
    assert response.status_code==200,response.text
    saved=client.get('/api/analytical-metadata').json()['metadata']
    assert saved['definitions']==payload['definitions']
    assert saved['inferred_definitions']==payload['inferred_definitions']
    evidence=saved['definition_evidence'][payload['definitions']['mean']]
    assert any(metric['requested_metric']=='MeanValue' and metric['semantic_state']=='INFERRED' for metric in evidence)
    payload['allow_inferred_metrics']=False
    assert client.put('/api/analytical-metadata',json=payload).status_code==200
    assert not client.get('/api/analytical-metadata').json()['metadata']['allow_inferred_metrics']


def test_metadata_api_rejects_circular_composition(api_client):
    client,_,_=api_client
    response=client.put('/api/analytical-metadata',json={'definitions':{'one':'One means Two','two':'Two means One'}})
    assert response.status_code==422 and 'circular' in response.text


def test_dependency_synonyms_require_explicit_evidence(unfamiliar):
    schema,_,_,_,names=unfamiliar
    schema['verified_definitions']['index']='Index means Loads / Exposure'
    assert not metric_resolution_evidence('Show Index',schema)
    schema['verified_definitions']['loads_alias']='Loads means Load'
    candidate,question,evidence=resolved_plan(unfamiliar,'Index')
    assert 'loads_alias' in evidence['dependencies']
    assert {row[names[0]]:row['Index'] for row in execute_fixture(unfamiliar,candidate,question)}=={'A':5,'B':10,'C':None}


def test_metric_reference_colliding_with_a_physical_name_is_ambiguous():
    schema={'sql':{'databases':{'db':{'dialect':'sqlite','tables':{'Records':{'columns':{
        'Gauge':{'type':'INTEGER','description':'Opaque source identifier'},'observed':{'type':'REAL'}}}}}}},'excel':{},
        'verified_definitions':{'gauge':'Gauge means SUM(observed)','index':'Index means Gauge / 2'}}
    resolution=metric_resolution_schema('Show Index',schema)
    assert not resolution.get('metric_resolutions')
    assert resolution['metric_resolution_outcomes'][0]['outcome']=='AMBIGUOUS'
    schema['verified_definitions']['index']='Index means Records.Gauge / 2'
    evidence=metric_resolution_evidence('Show Index',schema)
    assert len(evidence)==1 and {field['name'] for field in evidence[0]['source_fields']}=={'Gauge'}


@pytest.mark.parametrize('reference',['physical','sum_physical','explicit_extra_sum'])
def test_composed_metric_alias_is_reconstructed_from_evidence(unfamiliar,reference):
    schema,source,_,_,names=unfamiliar;group=names[0]
    value=col('s','Index')
    if reference!='physical':value=E(kind='aggregate',op='sum',args=[value])
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=[group],grain=[group],
        expressions=[N(name=group,expression=col('s',group)),N(name='Index',expression=value)])],[(group,'string'),('Index','number')])
    question=('Show sum of Index' if reference=='explicit_extra_sum' else 'Show Index')+' by '+group
    report,_=verify_plan(candidate,schema,question)
    assert not report.verified
    fixed,affected=deterministic_repair(candidate,report,schema,question)
    if reference=='explicit_extra_sum':
        assert fixed is None or not verify_plan(fixed,schema,question)[0].verified
        return
    assert fixed and affected and verify_plan(fixed,schema,question)[0].verified
    assert {row[group]:row['Index'] for row in execute_fixture(unfamiliar,fixed,question)}=={'A':5,'B':10,'C':None}


@pytest.mark.parametrize('approved',[True,False])
def test_generic_output_alias_does_not_hide_a_requested_business_concept(unfamiliar,approved):
    schema,source,_,_,names=unfamiliar;group,value=names[:2]
    if approved:schema['verified_definitions']['custom']=f'UnseenMeasure means SUM({value})'
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='a',kind='aggregate',inputs=['s'],group_by=[group],grain=[group],expressions=[
        N(name=group,expression=col('s',group)),N(name='value',expression=E(kind='aggregate',op='sum',args=[col('s',value)]))])],[(group,'string'),('value','number')])
    candidate.requirements[0].kind='metric';candidate.requirements[0].text='UnseenMeasure';candidate.requirements[0].outputs=['value']
    question='Show UnseenMeasure by '+group
    report,_=verify_plan(candidate,schema,question)
    if not approved:
        assert not report.verified and any(d.constraint=='business_definition' for d in report.failures)
        return
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]
    assert {row[group]:row['value'] for row in execute_fixture(unfamiliar,candidate,question)}=={'A':12,'B':12,'C':5}
