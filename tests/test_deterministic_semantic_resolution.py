import copy
import json

import pytest
from test_atlas_v2 import associated_model_json, plan
from test_sql_calculation_binding import aggregate, ledger, ratio

from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
)
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.requirements import RequirementExtractor
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import metric_resolution_schema


@pytest.mark.parametrize('policy',['approved','inferred','denied'])
def test_resolution_contract_preserves_business_authority(ledger,policy):
    schema,_,_,_=ledger
    key='verified_definitions' if policy=='approved' else 'inferred_definitions'
    schema[key]={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    schema['allow_inferred_metrics']=policy=='inferred'
    resolved=metric_resolution_schema('Show Efficiency by site',schema)
    contracts=resolved.get('metric_resolution_outcomes',[])
    if policy=='denied':
        assert contracts[0]['outcome']=='RESOLVED_INFERRED'
        assert not contracts[0]['execution_authorized']
        assert not resolved['metric_resolutions']
        return
    assert len(contracts)==1
    contract=contracts[0]
    assert contract['outcome']==('RESOLVED_VERIFIED' if policy=='approved' else 'RESOLVED_INFERRED')
    assert contract['execution_authorized'] and len(contract['physical_bindings'])==2
    assert contract['candidate_expression']['op']=='div'
    if policy=='inferred':assert not resolved['verified_definitions']


def test_conflicting_approved_definitions_are_ambiguous_and_not_executable(ledger):
    schema,source,_,_=ledger
    schema['verified_definitions']={'a':'Efficiency means SUM(charged) / SUM(units)',
        'b':'Efficiency means SUM(charged) * SUM(units)'}
    resolved=metric_resolution_schema('Show Efficiency by site',schema)
    assert {c['outcome'] for c in resolved['metric_resolution_outcomes']}=={'AMBIGUOUS'}
    assert all(not c['execution_authorized'] for c in resolved['metric_resolution_outcomes'])
    assert not verify_plan(ratio(source),schema,'Show Efficiency by site')[0].verified


def test_missing_operand_is_unsupported_before_model_generation(ledger):
    schema,_,_,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(absent)'}
    outcome=metric_resolution_schema('Show Efficiency by site',schema)['metric_resolution_outcomes']
    assert outcome[0]['outcome']=='UNSUPPORTED' and not outcome[0]['execution_authorized']


def aliased_group(source):
    node=aggregate()
    node.expressions=[N(name='site_code',expression=col('s','site')),
        N(name='Score',expression=E(kind='aggregate',op='sum',args=[col('s','charged')]))]
    node.group_by=node.grain=['site_code']
    return plan([Node(id='s',kind='source',source=source),node],[('Site Code','string'),('Score','integer')])


@pytest.mark.parametrize('supported',[True,False])
def test_alias_repair_avoids_semantic_retry_and_keeps_grouping(ledger,supported):
    schema,source,connector,_=ledger
    if supported:schema['verified_definitions']={'score':'Score means SUM(charged)'}
    candidate=aliased_group(source)
    class Provider:
        calls=0
        def generate_analysis(self,system,raw,grammar):
            self.calls+=1
            self.context=json.loads(raw)
            return associated_model_json(candidate,raw)
    provider=Provider()
    _,result,metrics=ReasoningEngine(provider).run('Show Score by site',schema,{'fixture':connector},{})
    assert provider.calls==1 and metrics['reasoning_model_calls']==1
    assert metrics.get('model_assisted_repair_attempts',0)==0
    assert result['metric_resolution']['state']==('VERIFIED' if supported else 'UNSUPPORTED')
    assert result['analysis_audit']['semantic_resolution']['request_id']==metrics['request_id']
    if supported:
        assert {r['Site Code']:r['Score'] for r in result['rows']}=={'A':16,'B':9,'C':7}
        assert provider.context['metric_resolution_outcomes'][0]['execution_authorized']
    else:
        assert not result['rows']
        final=result['analysis_audit']['candidate_search'][-1]
        assert all(d['repair_kind']=='SEMANTIC_EVIDENCE_MISSING' for d in final['failures'])


def test_ambiguous_output_spelling_is_never_repaired_by_guessing(ledger):
    schema,source,_,_=ledger
    candidate=aliased_group(source)
    candidate.nodes[-1].expressions.insert(1,N(name='site-code',expression=col('s','site')))
    candidate.nodes[-1].group_by.append('site-code');candidate.nodes[-1].grain.append('site-code')
    search=ToTController().search(candidate,schema,ExecutionBudget(max_reasoning_calls=0),question='Show Score by site')
    assert not search.report.verified
    assert any(d.constraint=='output_contract' for d in search.report.failures)


def test_binding_and_policy_changes_invalidate_semantic_context(ledger):
    schema,_,_,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    first=metric_resolution_schema('Show Efficiency by site',schema)
    schema['sql']['databases']['fixture']['tables']['Ledger']['columns'].pop('units')
    second=metric_resolution_schema('Show Efficiency by site',schema)
    assert first['metric_resolution_outcomes'][0]['outcome']=='RESOLVED_VERIFIED'
    assert second['metric_resolution_outcomes'][0]['outcome']=='UNSUPPORTED'


def test_conditional_model_retry_for_real_structural_error(ledger):
    schema,source,connector,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    valid=ratio(source)
    invalid=copy.deepcopy(valid)
    invalid.nodes.insert(1,Node(id='f',kind='filter',inputs=['s'],predicate=E(kind='literal',value='not a boolean')))
    invalid.nodes[2].inputs=['f']
    for named in invalid.nodes[2].expressions:
        for value in named.expression.walk():
            if value.kind=='column':value.ref='f'
    class Provider:
        calls=0
        def generate_analysis(self,system,raw,grammar):
            self.calls+=1
            return associated_model_json(invalid if self.calls==1 else valid,raw)
    provider=Provider()
    _,result,metrics=ReasoningEngine(provider).run('Show Efficiency by site',schema,{'fixture':connector},{})
    assert result['verification']['status']=='VERIFIED',result
    assert provider.calls==2 and metrics['model_assisted_repair_attempts']==1
    assert {r['site']:r['Efficiency'] for r in result['rows']}=={'A':pytest.approx(16/3),'B':3,'C':None}


def test_diagnostic_limits_do_not_change_planning_result(ledger,tmp_path,monkeypatch):
    import config
    schema,source,_,_=ledger
    schema['verified_definitions']={'efficiency':'Efficiency means SUM(charged) / SUM(units)'}
    directory=tmp_path/'analysis_proposals';directory.mkdir()
    (directory/'existing.json').write_text('{}')
    monkeypatch.setattr(config,'DB_PATH',str(tmp_path/'history.db'))
    monkeypatch.setenv('ATLAS_DEBUG_ERRORS','1')
    monkeypatch.setenv('ATLAS_DIAGNOSTIC_MAX_FILES','1')
    extractor=RequirementExtractor(None)
    extractor._capture_proposal('some captured proposal')
    assert list(directory.glob('*.json'))==[directory/'existing.json']
    search=ToTController().search(ratio(source),schema,ExecutionBudget(max_reasoning_calls=0),question='Show Efficiency by site')
    assert search.report.verified


def test_revoked_inference_cannot_survive_enriched_schema_reuse(ledger):
    schema,source,_,_=ledger
    schema.update(allow_inferred_metrics=True,inferred_definitions={'efficiency':'Efficiency means SUM(charged) / SUM(units)'})
    enriched=metric_resolution_schema('Show Efficiency by site',schema)
    assert verify_plan(ratio(source),enriched,'Show Efficiency by site')[0].verified
    enriched['allow_inferred_metrics']=False
    assert not verify_plan(ratio(source),enriched,'Show Efficiency by site')[0].verified


def test_removed_source_definition_cannot_become_a_cached_approved_formula(ledger):
    schema,source,_,_=ledger
    table=schema['sql']['databases']['fixture']['tables']['Ledger']
    table['description']='Efficiency means SUM(charged) / SUM(units)'
    enriched=metric_resolution_schema('Show Efficiency by site',schema)
    assert enriched['verified_definitions']
    enriched['sql']['databases']['fixture']['tables']['Ledger'].pop('description')
    assert not verify_plan(ratio(source),enriched,'Show Efficiency by site')[0].verified
