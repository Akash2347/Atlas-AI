"""Shared contract regressions, independent of production datasets and model mocks."""
import json

import pytest
from test_atlas_v2 import connector, execute_sql, plan, source, sql_schema

from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
)
from agent.reasoning.planning_wire import (
    compact_expression,
    expand_expression,
    proposal_schema,
)
from agent.reasoning.requirements import normalize_requirement_semantics
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan


@pytest.mark.parametrize('unit,value',[('day',2),('hour',1.5),('ratio',0.15),('percent',15),('percentage_point',3)])
def test_compact_numeric_literal_preserves_semantic_metadata(unit,value):
    expression = E(kind='literal',value=value,unit=unit)
    assert E.model_validate(expand_expression(compact_expression(expression))) == expression


def test_compact_grammar_accepts_the_codecs_per_expression_associations():
    schema = proposal_schema()
    aggregate = next(b for b in schema['$defs']['Node']['oneOf'] if b['properties']['kind']['enum']==['aggregate'])
    choices = aggregate['properties']['expressions']['additionalProperties']['anyOf']
    assert {'$ref':'#/$defs/BoundExpression'} in choices
    # Bound expressions must use the same operator vocabulary as ordinary expressions.
    assert schema['$defs']['BoundExpression']['properties']['expression']=={'$ref':'#/$defs/CompactExpression'}


def test_compact_patch_preserves_legacy_references_inside_bound_expressions():
    schema = proposal_schema(patch=True,node_ids=('legacy_source','legacy_total'))
    ref = schema['$defs']['CompactExpression']['anyOf'][3]['prefixItems'][0]
    assert any('legacy_source' in part.get('enum',[]) for part in ref['anyOf'])


def test_grouping_dependency_tokens_repair_for_ordinary_aggregates(connector):
    from test_atlas_v2 import grouped
    p=grouped()
    p.nodes[-1].group_by=p.nodes[-1].grain=['s','bucket']
    budget=ExecutionBudget(max_reasoning_calls=0)
    outcome=ToTController().search(p,sql_schema(),budget,question='Sum reading by bucket')
    assert outcome.report.verified,outcome.report.model_dump()
    assert outcome.plan.nodes[-1].group_by==['bucket']
    assert len(execute_sql(outcome.plan,connector)['rows'])==3
    assert p.nodes[-1].group_by==['s','bucket']


def test_grouping_dependency_repair_does_not_drop_a_real_field():
    from test_atlas_v2 import grouped
    from agent.reasoning.schema_repairs import normalize_grouping_dependencies
    p=grouped()
    schema=sql_schema()
    schema['sql']['databases']['synth']['tables']['Observations']['columns']['s']={'type':'integer'}
    p.nodes[-1].group_by=p.nodes[-1].grain=['s','bucket']
    _,ctx=verify_plan(p,schema)
    assert normalize_grouping_dependencies(p,ctx)==set()
    assert p.nodes[-1].group_by==['s','bucket']


@pytest.mark.parametrize('explicit_source',[False,True])
def test_compact_grouping_dependency_normalizes_after_implicit_projection(explicit_source):
    from agent.reasoning.requirements import RequirementExtractor
    from agent.reasoning.planning_wire import VERSION
    from agent.reasoning.clause_coverage import decompose_question
    question='Sum reading by bucket'
    wire={'wire_version':VERSION,'requirements':[{'id':'req_1','kind':'metric','text':question,'source_clause_ids':[0]}],
        'nodes':[{'id':'n1','kind':'aggregate','inputs':['s0'],'group_by':['s0','bucket'],
            'expressions':{'total':['sum',['s0','reading']]},'requirements':['req_1']}],
        'output':'n1','contract':{'fields':[{'name':'bucket','requirements':['req_1']},{'name':'total','requirements':['req_1']}]}}
    refs={'s0':source().source.model_dump(mode='json')}
    if explicit_source:
        wire['nodes'].insert(0,{'id':'n0','kind':'source','source':'s0'})
        wire['nodes'][-1]['inputs']=['n0']
    result=RequirementExtractor(None)._parse_proposal(json.dumps(wire),question,sql_schema(),[],
        [c.model_dump() for c in decompose_question(question)],'exploratory',sources=refs,previous=None,repairable=set())
    assert result.nodes[-1].group_by==result.nodes[-1].grain==['bucket']
    assert verify_plan(result,sql_schema(),question)[0].verified


@pytest.mark.parametrize('global_reference',[True,False])
def test_scalar_comparison_recovers_only_its_declared_population(connector,global_reference):
    from test_atlas_v2 import grouped
    grouped_node=grouped().nodes[-1]
    grouped_node.expressions=grouped_node.expressions[:2]
    grouped_node.expressions[1].expression.op='avg'
    reference=Node(id='reference',kind='aggregate',inputs=['a'],
        expressions=[N(name='reference',expression=E(kind='aggregate',op='avg',args=[col('a','total')]))])
    if not global_reference:
        reference.group_by=reference.grain=['bucket']
        reference.expressions.insert(0,N(name='bucket',expression=col('a','bucket')))
    p=plan([source(),grouped_node,reference,Node(id='filtered',kind='filter',inputs=['reference'],
        predicate=E(kind='binary',op='gt',args=[col('reference','total'),col('reference','reference')]))],
        [('bucket','string'),('total','number'),('reference','number')])
    outcome=ToTController().search(p,sql_schema(),ExecutionBudget(max_reasoning_calls=0))
    if global_reference:
        assert outcome.report.verified,outcome.report.model_dump()
        assert execute_sql(outcome.plan,connector)['rows']==[{'bucket':None,'total':10.0,'reference':7.5}]
    else:
        assert not outcome.report.verified
    assert p.nodes[-1].inputs==['reference']


def test_direct_plans_and_compact_conversion_execute_independent_oracles(tmp_path,monkeypatch):
    from scripts.diagnose_planning_pipeline import matrix
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT',str(tmp_path))
    records = matrix(tmp_path)
    (tmp_path/'matrix.json').write_text(json.dumps(records,default=str),encoding='utf8')
    assert len(records)==33
    assert all(r.get('correct') for r in records), [(r['schema_variant'],r['operation'],r['first_failure']) for r in records if not r.get('correct')]
    assert all(r['source_correct'] and r['requirement_correct'] and r['lineage_correct'] for r in records)


@pytest.mark.parametrize('text,expected',[('last 10 records','output'),('top 10 records','ranking'),('last 10 days','time'),('last 10 records from the last 10 days','time'),('last 10 monthly totals','time')])
def test_requirement_selection_and_interval_have_distinct_semantics(text,expected):
    p=plan([source(),Node(id='n1',kind='limit',inputs=['s'],limit=10)],[('id','integer')])
    p.requirements[0].kind='time'
    p.requirements[0].text=text
    normalize_requirement_semantics(p)
    assert p.requirements[0].kind==expected


def test_requirement_normalization_is_shared_and_idempotent():
    from agent.reasoning.requirements import normalize_requirement_semantics as canonical
    assert normalize_requirement_semantics is canonical
    p = plan([source(), Node(id='n1', kind='limit', inputs=['s'], limit=10)], [('id', 'integer')])
    p.requirements[0].kind = 'time'
    p.requirements[0].text = 'last 10 records'
    assert canonical(p) is True
    assert p.requirements[0].kind == 'output'
    assert canonical(p) is False


@pytest.mark.parametrize('operation',['group','calculate'])
def test_temporal_operations_have_typed_witnesses_without_predicates(operation):
    expression = E(kind='date',op='date_trunc',unit='month',args=[col('s','recorded')]) if operation=='group' else E(kind='date',op='date_diff',unit='day',args=[col('s','recorded'),E(kind='literal',value='2025-01-01',literal_type='date')])
    node=Node(id='n1',kind='aggregate' if operation=='group' else 'project',inputs=['s'],
        expressions=[N(name='period' if operation=='group' else 'days',expression=expression)])
    if operation=='group': node.group_by=node.grain=['period']
    p=plan([source(),node],[('period','datetime')] if operation=='group' else [('days','number')])
    p.requirements[0].kind='time'
    report,_=verify_plan(p,sql_schema())
    assert report.verified,report.model_dump()


def test_time_requirement_does_not_authorize_missing_requested_date_filter():
    p=plan([source(),Node(id='n1',kind='sort',inputs=['s'],order_by=[Order(expression=col('s','recorded'))])],
        [('id','integer'),('bucket','string'),('reading','number'),('parent_id','integer'),('recorded','datetime')])
    p.requirements[0].kind='time'
    report,_=verify_plan(p,sql_schema(),'Show records from the last 10 days sorted by recorded')
    assert not report.verified
    assert any(d.constraint=='time_window' for d in report.failures)


def test_time_witness_accepts_explicitly_parsed_inspected_text_dates():
    metadata=sql_schema()['sql']['databases']['synth']['tables']['Observations']
    metadata['columns']['recorded']['type']='text'
    schema={'excel':{'Observations':metadata}}
    predicate=E(kind='binary',op='ge',args=[E(kind='date',op='date_parse',args=[col('s','recorded'),E(kind='literal',value='YYYY-MM-DD')]),
        E(kind='literal',value='2025-02-01',literal_type='date')])
    p=plan([source(backend='excel'),Node(id='n1',kind='filter',inputs=['s'],predicate=predicate,
        expressions=[N(name='id',expression=col('s','id'))])],[('id','integer')])
    p.requirements[0].kind='time'
    report,_=verify_plan(p,schema,history=[{'role':'user','content':'recorded is stored as YYYY-MM-DD'}])
    assert report.verified,report.model_dump()


def test_last_records_cannot_execute_an_unordered_limit():
    p=plan([source(),Node(id='n1',kind='limit',inputs=['s'],limit=2)],
        [('id','integer'),('bucket','string'),('reading','number'),('parent_id','integer'),('recorded','datetime')])
    report,_=verify_plan(p,sql_schema(),'Show last 2 records from Observations')
    assert any('no executable ordering' in d.reason for d in report.failures)


def test_legacy_temporal_row_label_repairs_without_model_and_reverifies(connector):
    from agent.reasoning.clause_coverage import decompose_question
    question='Show last 2 records from Observations'
    p=plan([source(),Node(id='n1',kind='sort',inputs=['s'],order_by=[Order(expression=col('s','id'),descending=True)],limit=2)],
        [('id','integer'),('bucket','string'),('reading','number'),('parent_id','integer'),('recorded','datetime')])
    p.version='2.1'
    p.question_clauses=decompose_question(question)
    p.requirements[0].source_clause_ids=[c.id for c in p.question_clauses]
    p.requirements[0].kind='time'
    p.requirements[0].text='last 2 records'
    budget=ExecutionBudget(max_reasoning_calls=0)
    outcome=ToTController().search(p,sql_schema(),budget,question=question)
    assert outcome.report.verified
    assert [r['id'] for r in execute_sql(outcome.plan,connector)['rows']]==[4,3]
    assert p.requirements[0].kind=='time'
