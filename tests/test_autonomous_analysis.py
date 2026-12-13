"""Request boundaries and terminal evidence gaps exercise real planning/execution."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json

import pytest
from test_atlas_v2 import (
    associated_model_json,
    connector,
    excel_schema,
    frame_sources,
    grouped,
    sql_schema,
)
from test_atlas_v2_api import api_client, events

from agent.reasoning.ambiguity_resolver import PendingAnalysis, starts_new_analysis
from agent.reasoning.analytical_ir import Definition
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.requirements import RequirementExtractor
from agent.runtime.reasoning_cache import fingerprint


class CapturingProvider:
    def __init__(self, ambiguous=False):
        self.requests = []
        self.ambiguous = ambiguous

    def generate_analysis(self, system, raw, grammar):
        self.requests.append(json.loads(raw))
        candidate = grouped('excel')
        if self.ambiguous:
            candidate.definitions = [Definition(id='missing', text='Which metric definition should I use?',
                origin='unresolved', evidence='')]
        return associated_model_json(candidate, raw)


@pytest.mark.parametrize('question', ['Which restaurant generated the most revenue?',
    'What is the total reading?', 'How many rows are in Observations?',
    'Please show all records from Observations', 'Calculate the average reading',
    'Rank buckets by reading', 'Count rows in Observations'])
def test_independent_question_does_not_resume_old_requirements(question):
    assert starts_new_analysis(question)
    schema = excel_schema()
    prior = grouped('excel')
    prior.requirements[0].text = 'Profit and Quantity Sold and most-sold-item ranking'
    pending = PendingAnalysis('Show profit and the most-sold item in each group', fingerprint(schema),
        [], prior, ['Profit and Quantity Sold unavailable'], 'chat')
    provider = CapturingProvider()
    _, result, _ = ReasoningEngine(provider).run(question, schema, {}, frame_sources(),
        history=[{'role': 'user', 'content': pending.question}], scope='chat',
        resume_id=pending.id, pending_state=pending.to_dict())
    if provider.requests:
        assert 'previous_plan' not in provider.requests[0]
    for payload in provider.requests:
        assert payload['question'] == question
        assert not payload['conversation']
        assert 'Profit' not in json.dumps(payload) and 'Quantity Sold' not in json.dumps(payload)
    candidate = result.get('analysis_audit', {}).get('last_plan')
    if candidate:
        assert all(c['text'] in question for c in candidate['question_clauses'])
        assert 'Profit and Quantity Sold' not in json.dumps(candidate)


@pytest.mark.parametrize('question', ['And show those results descending', 'What about the previous result?',
                                     'Use the stated column sum'])
def test_explicit_followup_is_not_independent(question):
    assert not starts_new_analysis(question)


def test_sequential_unrelated_requests_repeated_question_and_cache_values():
    provider = CapturingProvider()
    engine = ReasoningEngine(provider)
    schema, sheets = excel_schema(), frame_sources()
    first = 'Analyze total reading by bucket'
    old = [{'role': 'user', 'content': 'Show unrelated metric Z and its ranking'}]
    _, result, metrics = engine.run(first, schema, {}, sheets, history=old, scope='A')
    assert result['verification']['status'] == 'VERIFIED', result
    assert {r['bucket']: r['total'] for r in result['rows']} == {'x': 10, 'y': None, None: 10}
    assert provider.requests[0]['conversation'] == []
    _, count, _ = engine.run('Count rows in Observations', schema, {}, sheets,
        history=[{'role': 'user', 'content': first}], scope='A')
    assert count['rows'] == [{'count': 4}]
    # Cached plans are reused; actual values must always be executed again.
    changed = copy.deepcopy(sheets)
    changed['Observations'].loc[0, 'reading'] = 104
    _, repeated, metrics = engine.run(first, schema, {}, changed, history=old, scope='A')
    assert metrics['cache_hits'] >= 1
    assert {r['bucket']: r['total'] for r in repeated['rows']}['x'] == 110
    assert len(provider.requests) == 1


def test_explicit_followup_retains_context_but_independent_extraction_does_not():
    provider = CapturingProvider()
    history = [{'role': 'user', 'content': 'Analyze total reading by bucket'}]
    extractor = RequirementExtractor(provider)
    extractor.propose('And show those results descending', excel_schema(), history)
    assert provider.requests[-1]['conversation'] == history
    extractor.propose('Analyze counts by bucket', excel_schema(), history)
    assert provider.requests[-1]['conversation'] == []


def test_concurrent_sessions_share_only_immutable_plans_not_values_or_semantics():
    engine = ReasoningEngine(CapturingProvider())
    schema = excel_schema()
    # Prime the plan to exercise concurrent cache hits rather than model ordering.
    engine.run('Analyze total reading by bucket', schema, {}, frame_sources())
    def run_session(index):
        sheets = frame_sources()
        sheets['Observations'].loc[0, 'reading'] = index
        _, result, _ = engine.run('Analyze total reading by bucket', copy.deepcopy(schema), {}, sheets,
            scope=str(index), authorization=str(index), history=[{'role':'user','content':f'Unrelated {index}'}])
        assert result['verification']['status'] == 'VERIFIED'
        return {r['bucket']:r['total'] for r in result['rows']}['x']
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(run_session, [11, 21, 31])) == [17, 27, 37]


def test_unresolved_never_creates_pending_and_does_not_poison_next_analysis():
    provider = CapturingProvider(ambiguous=True)
    engine = ReasoningEngine(provider)
    _, result, metrics = engine.run('Analyze this collection', excel_schema(), {}, frame_sources())
    assert result['verification']['status'] == 'UNRESOLVED'
    assert metrics['workflow_state'] == 'UNRESOLVED'
    assert 'clarification' not in result and 'pending_analysis' not in result
    assert not engine.pending._items
    assert '?' not in result['answer'] and 'clarify' not in result['answer'].lower()
    _, valid, _ = engine.run('Count rows in Observations', excel_schema(), {}, frame_sources())
    assert valid['rows'] == [{'count':4}]


@pytest.mark.parametrize('backend', ['sql', 'excel'])
def test_terminal_policy_preserves_verified_real_execution(backend, connector):
    schema = sql_schema() if backend == 'sql' else excel_schema()
    _, result, metrics = ReasoningEngine(object()).run('Count rows in Observations', schema,
        {'synth':connector} if backend == 'sql' else {}, frame_sources() if backend == 'excel' else {})
    assert result['verification']['status'] == 'VERIFIED'
    assert result['rows'] == [{'count':4}]
    assert metrics['model_calls'] == 0 and not result.get('clarification')


def test_api_ignores_stale_resume_before_lookup_for_new_question(api_client):
    client, server, user = api_client
    chat = client.post('/api/chats').json()['id']
    response = client.post('/api/chat/ask', json={'question':'Count rows in Frame',
        'chat_id':chat, 'resume_id':'no-such-stale-pending-id'})
    answer = next(data for kind, data in events(response) if kind == 'answer')
    assert answer['result']['rows'] == [{'count':3}]
    assert not answer['result'].get('clarification')


def test_public_terminal_explanation_keeps_private_diagnostic_evidence():
    from web_api.formatters import public_result
    raw = {'verification':{'status':'UNRESOLVED','diagnostics':[{'constraint':'business_definition',
        'reason':"Which inspected measure or approved definition establishes the requested metric 'Margin'?"}]}}
    public = public_result(raw)
    assert "metric 'Margin'" in public['verification']['diagnostics'][0]['reason']
    assert '?' not in public['verification']['diagnostics'][0]['reason']
    assert raw['verification']['diagnostics'][0]['reason'].endswith('?')
