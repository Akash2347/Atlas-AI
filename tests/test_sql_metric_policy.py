import copy

import pytest
from test_atlas_v2 import associated_model_json
from test_sql_calculation_binding import ledger, ratio

from agent.reasoning.engine import ReasoningEngine
from agent.runtime.reasoning_cache import fingerprint
from agent.verification.plan_verifier import verify_plan
from agent.verification.question_constraints import (
    metric_resolution_evidence,
    metric_resolution_schema,
)
from metadata.business_metadata import (
    apply_metadata,
    BusinessMetadata,
    BusinessMetadataStore,
)


@pytest.mark.parametrize('policy',['strict','inferred','approved'])
def test_policy_controls_business_meaning_and_real_sql_execution(ledger,policy):
    schema,source,connector,_=ledger
    definition='Efficiency means SUM(charged) / SUM(units)'
    schema['inferred_definitions']={'efficiency':definition}
    schema['allow_inferred_metrics']=policy=='inferred'
    if policy=='approved':schema['verified_definitions']={'efficiency':definition}
    candidate=ratio(source)
    class Provider:
        def generate_analysis(self,system,raw,grammar):return associated_model_json(candidate,raw)
    engine=ReasoningEngine(Provider())
    _,result,_=engine.run('Show Efficiency by site',schema,{'fixture':connector},{})
    expected={'strict':'UNSUPPORTED','inferred':'INFERRED','approved':'VERIFIED'}[policy]
    assert result['metric_resolution']['state']==expected,result
    assert not result.get('clarification')
    if policy=='strict':
        assert not result['rows']
        assert all(not c['execution_permitted'] for c in result['metric_resolution']['candidates'])
    else:
        assert {r['site']:r['Efficiency'] for r in result['rows']}=={'A':pytest.approx(16/3),'B':3,'C':None}
        assert (definition in result['assumptions'])==(policy=='inferred')
    assert not schema.get('verified_definitions') or policy=='approved'


@pytest.mark.parametrize('defect',['missing','ambiguous','units','formula','group'])
def test_authorized_assumption_never_bypasses_verification(ledger,defect):
    schema,source,_,_=ledger
    schema.update(allow_inferred_metrics=True,inferred_definitions={'efficiency':'Efficiency means SUM(charged) / SUM(units)'})
    candidate=ratio(source)
    fields=schema['sql']['databases']['fixture']['tables']['Ledger']['columns']
    if defect=='missing':fields.pop('charged')
    elif defect=='ambiguous':
        fields['CHARGED']=fields.pop('charged');fields['Charged']=copy.deepcopy(fields['CHARGED'])
    elif defect=='units':
        schema['inferred_definitions']={'efficiency':'Efficiency means SUM(charged-expense)'}
        fields['expense']['unit']='EUR'
    elif defect=='formula':candidate.nodes[-1].expressions[-1].expression.op='mul'
    else:candidate.nodes[1].group_by=['missing']
    assert not verify_plan(candidate,schema,'Show Efficiency by site')[0].verified


def test_inferred_registry_is_not_an_approved_definition(ledger):
    schema,_,_,_=ledger
    schema.update(allow_inferred_metrics=True,inferred_definitions={'efficiency':'Efficiency means SUM(charged) / SUM(units)'})
    resolved=metric_resolution_schema('Show Efficiency by site',schema)
    assert resolved['metric_resolutions'][0]['semantic_state']=='INFERRED'
    assert not resolved['verified_definitions']
    schema['allow_inferred_metrics']=False
    assert not metric_resolution_evidence('Show Efficiency by site',schema)


def test_persisted_definitions_are_invalidated_by_schema_change(ledger,tmp_path):
    schema,_,_,_=ledger
    signature=fingerprint({key:schema.get(key,{}) for key in ('sql','excel')})
    metadata=BusinessMetadata(definitions={'efficiency':'Efficiency means SUM(charged) / SUM(units)'},
        inferred_definitions={'estimate':'Estimate means SUM(charged)'},allow_inferred_metrics=True,
        definition_schema_fingerprint=signature)
    store=BusinessMetadataStore(tmp_path/'metadata.db')
    envelope=store.put(7,metadata)
    assert store.get(8)['version']==0
    assert apply_metadata(schema,envelope,{})['verified_definitions']==metadata.definitions
    schema['sql']['databases']['fixture']['tables']['Ledger']['columns']['charged']['type']='TEXT'
    stale=apply_metadata(schema,envelope,{})
    assert not stale['verified_definitions'] and not stale['inferred_definitions'] and not stale['allow_inferred_metrics']
    assert store.get(7)==envelope
