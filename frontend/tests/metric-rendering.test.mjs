import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
const require = createRequire(import.meta.url);
for (const suffix of ['.ts', '.tsx']) require.extensions[suffix] = (module, filename) => {
  const compiled = ts.transpileModule(readFileSync(filename, 'utf8'), {
    compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2022},
  });
  module._compile(compiled.outputText, filename);
};
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const ChatMessage = require('../src/components/ChatMessage.tsx').default;
const render = result => renderToStaticMarkup(React.createElement(ChatMessage, {
  message:{id:1,role:'assistant',content:'Analysis',result},userInitials:'U',onEmail:()=>{},
}));

for (const state of ['VERIFIED', 'INFERRED', 'UNSUPPORTED', 'AMBIGUOUS']) {
  test(`actual React rendering: ${state}`, () => {
    const unavailable = ['UNSUPPORTED','AMBIGUOUS'].includes(state);
    const html = render({ rows: unavailable ? [] : [{amount:17}], row_count: unavailable ? 0 : 1,
      truncated:false, columns:['amount'], verification:{status:state === 'UNSUPPORTED'?'UNRESOLVED':'VERIFIED', diagnostics:[{constraint:'business_definition',reason:'Evidence details'}]},
      metric_resolution:{state,metrics:state === 'INFERRED'?[{definition:'Estimate means SUM(inspected_value)',semantic_state:'INFERRED'}]:[]}});
    assert.match(html,/Technical diagnostics/);
    if (unavailable) { assert.match(html,state === 'UNSUPPORTED' ? /Unavailable evidence/ : /Multiple metric interpretations/); assert.doesNotMatch(html,/<table/); }
    else assert.match(html,/17/);
    if (state === 'INFERRED') { assert.match(html,/Inferred business meaning/); assert.match(html,/SUM\(inspected_value\)/); }
  });
}

test('unapproved candidate shows its evidence and scoped authorization workflow', () => {
  const html=render({rows:[],row_count:0,truncated:false,metric_resolution:{state:'UNSUPPORTED',metrics:[],outcomes:[{
    requested_metric:'Estimate',outcome:'RESOLVED_INFERRED',execution_authorized:false,evidence:['Estimate means SUM(inspected_measure)'],
    candidate_expression:{kind:'aggregate',op:'sum'},
  }]}});
  assert.match(html,/requires explicit authorization/);
  assert.match(html,/SUM\(inspected_measure\)/);
  assert.match(html,/href="\/schema"/);
  assert.doesNotMatch(html,/<table/);
});

test('untrusted model proposal remains visible without approving it', () => {
  const html=render({rows:[],row_count:0,truncated:false,metric_resolution:{state:'UNSUPPORTED',metrics:[],candidates:[{
    metric:'Unestablished Measure',expression:{kind:'aggregate',op:'sum'},provenance:[['sql','fixture','Probe','amount']],
    structurally_valid:true,execution_permitted:false,limitation:'Business meaning has not been established.',
  }]}});
  assert.match(html,/Unsupported proposal for Unestablished Measure/);
  assert.match(html,/No semantic approval or execution authorization/);
  assert.match(html,/Probe.amount/);
  assert.doesNotMatch(html,/<table/);
});

test('unsupported candidates never expose an authorization action', () => {
  const html = renderToStaticMarkup(React.createElement(ChatMessage, {
    message: {id: 3, role: 'assistant', content: 'Missing profit evidence', result: {
      rows: [], row_count: 0, truncated: false, metric_resolution: {state: 'UNSUPPORTED', metrics: [], outcomes: [{
        requested_metric: 'Profit', outcome: 'UNSUPPORTED', semantic_state: 'UNSUPPORTED', execution_authorized: false,
        concept_id: 'finance.net_profit', candidate_id: 'invalid', candidate_expression: {kind: 'aggregate', op: 'sum', args: [{kind: 'column', name: 'sales'}]},
        evidence: ['Reported profit or compatible costs and expenses are missing'],
      }]},
    }}, userInitials: 'U', onEmail: () => {}, onAuthorizeInference: () => {},
  }));
  assert.doesNotMatch(html, /Authorize this interpretation/);
  assert.match(html, /Proposed formula: <code>SUM\(sales\)<\/code>/);
  assert.match(html, /Technical expression details/);
});

test('disabled runtime is explained without offering authorization', () => {
  const html = render({rows: [], row_count: 0, truncated: false, metric_resolution: {
    state: 'UNSUPPORTED', metrics: [], ontology: {enabled: false}, candidates: [],
  }});
  assert.match(html, /Financial metric discovery is disabled/);
  assert.doesNotMatch(html, /Authorize this interpretation/);
});

test('ontology inference displays assumptions and explicit authorization', () => {
  const html = renderToStaticMarkup(React.createElement(ChatMessage, {
    message: {id: 9, role: 'assistant', content: 'Review interpretation', result: {
      rows: [], row_count: 0, truncated: false, metric_resolution: {state: 'UNSUPPORTED', metrics: [], outcomes: [{
        requested_metric: 'Revenue', outcome: 'RESOLVED_INFERRED', execution_authorized: false,
        candidate_id: 'ontology_fixture', concept_id: 'finance.revenue', evidence: ['Revenue means SUM(invoice_total)'],
        physical_bindings: [{name: 'invoice_total'}], assumptions: ['Includes unverified tax treatment'],
        missing_information: ['Confirm recognition timing'], candidate_expression: {kind: 'aggregate', op: 'sum'},
      }]},
    }}, userInitials: 'U', onEmail: () => {}, onAuthorizeInference: () => {}, busy: true,
  }));
  assert.match(html, /Authorize this interpretation and rerun original question/);
  assert.match(html, /disabled/);
  assert.match(html, /Inspected operands: invoice_total/);
  assert.match(html, /Assumption: Includes unverified tax treatment/);
  assert.match(html, /Needs confirmation: Confirm recognition timing/);
  assert.doesNotMatch(html, /<table/);
});
