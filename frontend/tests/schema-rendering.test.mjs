import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
const require = createRequire(import.meta.url);
require.extensions['.ts'] = require.extensions['.tsx'] = (module, filename) => {
  const compiled = ts.transpileModule(readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2022 },
  });
  module._compile(compiled.outputText, filename);
};
require.extensions['.css'] = () => {};
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { AdvisoryDescription, schemaTableItems } = require('../src/pages/Schema.tsx');

test('schema explorer renders generated descriptions and honest unavailable states', () => {
  assert.match(renderToStaticMarkup(React.createElement(AdvisoryDescription, { description: 'One customer order.', status: 'ready' })), /One customer order\./);
  assert.match(renderToStaticMarkup(React.createElement(AdvisoryDescription, { status: 'physical_metadata_only' })), /AI advisory unavailable/);
  assert.match(renderToStaticMarkup(React.createElement(AdvisoryDescription, { status: 'ready' })), /Not described/);
});

test('schema explorer keeps the table description with physical column metadata', () => {
  const [table] = schemaTableItems({ schema: { sql: { source: {
    label: 'Source', tables: { orders: { description: 'One order per row.', columns: { order_id: { type: 'INTEGER' } } } }, relationships: [],
  } }, excel: {} }, status: { source: 'ready' } });
  assert.equal(table.description, 'One order per row.');
  assert.equal(table.columns.order_id.type, 'INTEGER');
});
