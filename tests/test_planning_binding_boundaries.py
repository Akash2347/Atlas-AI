"""Shared source/derived binding boundaries, with independently computed results."""
import copy
import json
from types import SimpleNamespace

import pytest
from test_atlas_v2 import plan
from test_metric_resolution import authored_measures, metric_plan

from agent.compilation.excel_compiler import DataFrameCompiler
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    col,
    Definition,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
)
from agent.reasoning.deterministic_planner import resolve_deterministic
from agent.reasoning.requirements import RequirementExtractor
from agent.reasoning.schema_repairs import missing_physical_references
from agent.reasoning.tot_controller import deterministic_repair, ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan
from execution.sql_executor import SQLExecutor


def execute(p,schema,connector,frame,question):
    report=verify_plan(p,schema,question)[0]
    assert report.verified,[(d.constraint,d.reason) for d in report.failures]
    if connector:
        return SQLExecutor(connector).execute(SQLCompiler().compile(p,schema,question=question).query)['rows']
    compiler=DataFrameCompiler()
    return compiler.execute(compiler.compile(p,schema,question=question),{'Events':frame},schema,
        question=question,max_rows=100)['rows']


def aliased_plan(source,project=False):
    nodes=[Node(id='s',kind='source',source=source)]
    if project:nodes.append(Node(id='p',kind='project',inputs=['s'],expressions=[N(name='site',expression=col('s','site'))]))
    incoming='p' if project else 's'
    nodes.extend([Node(id='a',kind='aggregate',inputs=[incoming],group_by=['site'],grain=['site'],expressions=[
        N(name='site',expression=col(incoming,'site')),
        N(name='value',expression=E(kind='aggregate',op='sum',args=[col('s','Profit')]))]),
        Node(id='o',kind='project',inputs=['a'],expressions=[N(name='site',expression=col('a','site')),
            N(name='Profit',expression=col('a','value'))])])
    return plan(nodes,[('site','string'),('Profit','number')])


@pytest.mark.parametrize('project',[False,True])
def test_supported_metric_inside_arbitrary_alias_is_repaired_and_executes(authored_measures,project):
    schema,source,connector,frame=authored_measures
    candidate=aliased_plan(source,project)
    question='Show Profit by site'
    before=verify_plan(candidate,schema,question)[0]
    assert any(d.constraint=='schema_reference' for d in before.failures)
    repaired,affected=deterministic_repair(candidate,before,schema,question)
    assert repaired and affected
    rows=execute(repaired,schema,connector,frame,question)
    assert {r['site']:r['Profit'] for r in rows}=={'A':8,'B':12}
    assert 'Profit' not in verify_plan(repaired,schema,question)[1].shapes['s'].fields
    assert candidate.nodes[-2].expressions[-1].expression.args[0].name=='Profit'


def test_derived_operand_recovery_cannot_cross_distinct_grain(authored_measures):
    schema,source,_,_=authored_measures
    candidate=aliased_plan(source,True)
    candidate.nodes[1].duplicates='distinct'
    repaired,_=deterministic_repair(candidate,verify_plan(candidate,schema,'Show Profit by site')[0],schema,'Show Profit by site')
    assert not repaired or not verify_plan(repaired,schema,'Show Profit by site')[0].verified


@pytest.mark.parametrize('logical_name',['Profit','Total_Profit'])
def test_sort_reuses_approved_aggregate_under_an_arbitrary_internal_alias(authored_measures,logical_name):
    schema,source,connector,frame=authored_measures
    candidate=aliased_plan(source)
    candidate.nodes.insert(-1,Node(id='ranked',kind='sort',inputs=['a'],
        order_by=[Order(expression=col('s',logical_name),descending=True)],requirements=['r']))
    output=candidate.nodes[-1]
    output.inputs=['ranked']
    for named in output.expressions:named.expression.ref='ranked'
    question='Show Profit by site descending'
    repaired,_=deterministic_repair(candidate,verify_plan(candidate,schema,question)[0],schema,question)
    assert repaired
    ordering=next(n for n in repaired.nodes if n.id=='ranked').order_by
    assert ordering[0].expression==col('a','value')
    assert execute(repaired,schema,connector,frame,question)==[{'site':'B','Profit':12},{'site':'A','Profit':8}]


def test_existing_row_calculation_is_forwarded_not_replaced_by_physical_alias(authored_measures):
    schema,source,connector,frame=authored_measures
    row=E(kind='binary',op='mul',args=[E(kind='binary',op='sub',args=[col('s','sell'),col('s','cost')]),col('s','units')])
    candidate=plan([Node(id='s',kind='source',source=source),
        Node(id='d',kind='derive',inputs=['s'],expressions=[N(name='site',expression=col('s','site')),N(name='Profit',expression=row)]),
        Node(id='p',kind='project',inputs=['d'],expressions=[N(name='site',expression=col('d','site'))]),
        Node(id='a',kind='aggregate',inputs=['p'],group_by=['site'],grain=['site'],expressions=[
            N(name='site',expression=col('p','site')),N(name='Profit',expression=E(kind='aggregate',op='sum',args=[col('p','Profit')]))])],
        [('site','string'),('Profit','number')])
    question='Show Profit by site'
    repaired,_=deterministic_repair(candidate,verify_plan(candidate,schema,question)[0],schema,question)
    assert repaired
    assert next(n for n in repaired.nodes if n.id=='a').expressions[-1].expression.args[0]==col('p','Profit')
    assert {e.name for e in next(n for n in repaired.nodes if n.id=='p').expressions}=={'site','Profit'}
    assert {r['site']:r['Profit'] for r in execute(repaired,schema,connector,frame,question)}=={'A':8,'B':12}


@pytest.mark.parametrize('modifier,distinct',[('all',False),('distinct',True),('unique',True)])
def test_single_source_attribute_listing_preserves_requested_multiplicity(authored_measures,modifier,distinct):
    schema,source,connector,frame=authored_measures
    question=f'Show me {modifier} site in every units from Events'
    decision=resolve_deterministic(question,schema)
    assert decision.plan and decision.strategy=='attribute_projection'
    assert [n.kind for n in decision.plan.nodes]==['source','project']
    assert decision.plan.nodes[-1].duplicates==('distinct' if distinct else 'preserve')
    expected=frame[['site','units']].drop_duplicates() if distinct else frame[['site','units']]
    assert execute(decision.plan,schema,connector,frame,question)==expected.to_dict('records')


def test_unnecessary_join_is_removed_only_for_complete_attribute_retrieval(authored_measures):
    schema,source,connector,frame=authored_measures
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='b',kind='source',source=source),
        Node(id='j',kind='join',inputs=['s','b'],predicate=E(kind='binary',op='eq',args=[col('s','site'),col('b','absent')]),
            expressions=[N(name='site',expression=col('s','site')),N(name='units',expression=col('s','units'))])],
        [('site','string'),('units','integer')])
    candidate.requirements[0].kind='output'
    question='Show all site and units from Events'
    repaired,_=deterministic_repair(candidate,verify_plan(candidate,schema,question)[0],schema,question)
    assert repaired and not any(n.kind=='join' for n in repaired.nodes)
    assert repaired.requirements==candidate.requirements
    assert execute(repaired,schema,connector,frame,question)==frame[['site','units']].to_dict('records')


@pytest.mark.parametrize('question',['Show all site and units where units above 1',
    'Show all site and units without matching entries', 'Show all site and units sorted by units',
    'Show all site and unknown', 'Show all Profit and site'])
def test_partial_attribute_match_never_discards_other_semantics(authored_measures,question):
    schema,_,_,_=authored_measures
    assert resolve_deterministic(question,schema).strategy!='attribute_projection'


def test_metric_evidence_prevents_unrelated_physical_source_expansion(authored_measures):
    schema,source,_,_=authored_measures
    schema=copy.deepcopy(schema)
    schema['excel']['Other']={'columns':{'Profit':{'type':'number'}}}
    candidate=aliased_plan(source)
    question='Show Profit by site'
    assert missing_physical_references(candidate,schema,question)==set()
    captured={}
    class Capture:
        compact_planning=True
        def generate_analysis(self,system,raw,grammar):
            captured.update(json.loads(raw))
            raise ValueError('Captured the real repair context')
    with pytest.raises(ValueError,match='Captured'):
        RequirementExtractor(Capture()).propose(question,schema,previous=candidate,
            diagnostics=verify_plan(candidate,schema,question)[0].failures)
    assert 'Other' not in captured['schema']['excel']
    assert all(m['source']['source_id']!='Other' for m in captured.get('metric_resolutions',[]))


def test_unresolved_metric_does_not_block_independent_model_structural_repair(authored_measures):
    schema,source,_,_=authored_measures
    candidate=metric_plan(source)
    candidate.definitions=[Definition(id='missing',text='Unsupported secondary measure',evidence='',origin='unresolved')]
    # A sort expression has two stale operands, so simple alias repair cannot
    # infer it. The proposal can restore the existing verified metric ordering.
    candidate.nodes[-1].order_by=[Order(expression=E(kind='binary',op='add',args=[col('a','unknown1'),col('a','unknown2')]))]
    calls=[]
    def alternative(previous,diagnostics):
        calls.append([d.constraint for d in diagnostics])
        previous.nodes[-1].order_by=[Order(expression=col('a','Profit'),descending=True)]
        return previous
    result=ToTController().search(candidate,schema,ExecutionBudget(max_reasoning_calls=2,max_repairs=3),
        question='Show Profit by site',alternative=alternative)
    assert calls
    assert not result.report.verified
    assert any(d.category=='USER_AMBIGUITY' for d in result.report.failures)
    assert not any(d.constraint=='schema_reference' for d in result.report.failures)
    assert any(r['repair_history'] and r['repair_history'][-1]['kind']=='model_assisted' for r in result.candidates)


def test_missing_physical_operand_is_not_fabricated(authored_measures):
    schema,source,_,_=authored_measures
    schema=copy.deepcopy(schema)
    table=schema['sql']['databases']['events']['tables']['Events'] if source.kind=='sql' else schema['excel']['Events']
    table['columns'].pop('cost')
    candidate=aliased_plan(source)
    repaired,_=deterministic_repair(candidate,verify_plan(candidate,schema,'Show Profit by site')[0],schema,'Show Profit by site')
    assert not repaired or not verify_plan(repaired,schema,'Show Profit by site')[0].verified


def test_formula_authorization_under_alias_does_not_authorize_wrong_operands(authored_measures):
    schema,source,_,_=authored_measures
    candidate=aliased_plan(source)
    repaired,_=deterministic_repair(candidate,verify_plan(candidate,schema,'Show Profit by site')[0],schema,'Show Profit by site')
    assert verify_plan(repaired,schema,'Show Profit by site')[0].verified
    calculation=next(n for n in repaired.nodes if n.id=='a').expressions[-1].expression
    calculation.args[0].args[0].op='add'
    report=verify_plan(repaired,schema,'Show Profit by site')[0]
    assert not report.verified and any(d.constraint=='defined_metric' for d in report.failures)


def test_approved_calculation_does_not_define_another_business_label(authored_measures):
    from agent.reasoning.analytical_ir import OutputField
    schema,source,_,_=authored_measures
    candidate=metric_plan(source)
    candidate.nodes[1].expressions.append(N(name='Yield',expression=copy.deepcopy(candidate.nodes[1].expressions[1].expression)))
    candidate.contract.fields.append(OutputField(name='Yield',dtype='number',requirements=['r']))
    report=verify_plan(candidate,schema,'Show Profit and Yield by site')[0]
    assert not report.verified
    assert any(d.constraint=='business_definition' and 'Yield' in d.reason for d in report.failures)


def test_approved_row_component_cannot_replace_the_required_aggregation(authored_measures):
    schema,source,_,_=authored_measures
    row=metric_plan(source).nodes[1].expressions[1].expression.args[0]
    candidate=plan([Node(id='s',kind='source',source=source),Node(id='d',kind='derive',inputs=['s'],
        expressions=[N(name='site',expression=col('s','site')),N(name='Profit',expression=row)])],
        [('site','string'),('Profit','number')])
    report=verify_plan(candidate,schema,'Show Profit by site')[0]
    assert not report.verified
    assert any(d.constraint=='defined_metric' and 'matching executable calculation' in d.reason for d in report.failures)


def test_exhausted_repair_reserve_preserves_proved_unresolved_evidence(authored_measures,monkeypatch):
    schema,source,_,_=authored_measures
    candidate=metric_plan(source)
    candidate.definitions=[Definition(id='missing',text='No verified definition for secondary measure',origin='unresolved',evidence='')]
    candidate.nodes[-1].order_by=[Order(expression=E(kind='binary',op='add',args=[col('a','missing1'),col('a','missing2')]))]
    budget=ExecutionBudget(max_reasoning_calls=2,max_repairs=3)
    monkeypatch.setattr(budget,'can_start_model',lambda **kwargs:False)
    def forbidden(*args):raise AssertionError('No model may start without its repair reserve')
    result=ToTController().search(candidate,schema,budget,question='Show Profit by site',alternative=forbidden)
    assert not result.report.verified
    assert any(d.category=='USER_AMBIGUITY' for d in result.report.failures)
    assert any(r.get('repair_skipped')=='INSUFFICIENT_PLANNING_BUDGET' for r in result.candidates)


@pytest.mark.parametrize('dialect',['mssql','mysql'])
def test_attribute_projection_compiles_for_supported_server_dialects(dialect):
    import sqlglot
    from test_atlas_v2 import sql_schema
    schema=sql_schema(dialect)
    question='Show all bucket and reading from Observations'
    decision=resolve_deterministic(question,schema)
    artifact=SQLCompiler().compile(decision.plan,schema,question=question)
    tree=sqlglot.parse_one(artifact.query.sql,read='tsql' if dialect=='mssql' else dialect)
    assert tree and not list(tree.find_all(sqlglot.exp.Join))
    assert not list(tree.find_all(sqlglot.exp.AggFunc))


def test_stream_nesting_ignores_brackets_and_escapes_in_strings():
    from agent.runtime.structured_output import check_json_nesting
    text=json.dumps({'nodes':[{'name':'brackets '+('['*500)+' and quote " and slash \\'}]})
    state=(0,False,False)
    for piece in text:state=check_json_nesting(piece,state)
    assert state==(0,False,False)
    ordinary='{"nodes":[{"expression":'+('['*60)+'1'+(']'*60)+'}]}'
    assert check_json_nesting(ordinary)==(0,False,False)


def test_unfinished_expression_loop_is_rejected_before_it_becomes_a_node():
    from agent.runtime.structured_output import check_json_nesting,ModelOutputRepetition
    raw='{"nodes":[{"expressions":{"value":'+('["mul",'*405)
    with pytest.raises(ModelOutputRepetition) as caught:
        check_json_nesting(raw,content=raw)
    assert caught.value.partial_output==raw
    assert 'finite expression' in str(caught.value)


@pytest.mark.parametrize('asynchronous',[False,True])
def test_owned_model_stream_closes_on_unfinished_expression_loop(asynchronous):
    from agent.llm_provider import LLMProvider
    from agent.reasoning.analytical_ir import AnalyticalPlan
    from agent.runtime.structured_output import ModelOutputRepetition
    from agent.runtime.execution_budget import active_budget
    state={'closed':False,'transport_closed':False,'emitted':0}
    def chunks():
        try:
            yield {'message':{'content':'{"nodes":[{"expressions":{"value":'}}
            for _ in range(405):
                state['emitted']+=1
                yield {'message':{'content':'["mul",'}}
        finally:state['closed']=True
    provider=object.__new__(LLMProvider)
    provider.model,provider.support_model='sql','reasoning'
    if asynchronous:
        class Transport:
            async def aclose(self):state['transport_closed']=True
        class Client:
            _client=Transport()
            async def chat(self,**kwargs):
                async def stream():
                    iterator=chunks()
                    try:
                        for piece in iterator:yield piece
                    finally:iterator.close()
                return stream()
        provider._async_client_factory=lambda **kwargs:Client()
    else:
        provider._async_client_factory=None
        provider.client=SimpleNamespace(chat=lambda **kwargs:chunks())
    token=active_budget.set(ExecutionBudget(timeout_seconds=3,execution_reserve_seconds=0))
    try:
        with pytest.raises(ModelOutputRepetition):
            provider.generate_analysis('system','request',AnalyticalPlan.model_json_schema())
    finally:active_budget.reset(token)
    assert state['closed'] and state['emitted']<405
    if asynchronous:assert state['transport_closed']
