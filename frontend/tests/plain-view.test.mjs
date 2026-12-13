import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';

const require = createRequire(import.meta.url);
require.extensions['.ts'] = require.extensions['.tsx'] = (module, filename) => {
  const compiled = ts.transpileModule(readFileSync(filename, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2022 } });
  module._compile(compiled.outputText, filename);
};
require.extensions['.css'] = () => {};
const { buildGraph } = require('../src/components/PlainView.tsx');

test('plain view scopes relationships and keeps duplicate table names distinct', () => {
  const sources = {
    alpha: { label: 'Warehouse', tables: { 'sales.orders': { columns: { id: { type: 'int' }, customer_id: { type: 'int' } } }, customers: { columns: { id: { type: 'int' } } }, audit: { columns: { id: { type: 'int' } } } }, relationships: [{ from_table: 'sales.orders', from_columns: ['customer_id'], to_table: 'customers', to_columns: ['id'] }] },
    beta: { label: 'Reporting', tables: { orders: { columns: { id: { type: 'int' } } }, customers: { columns: { id: { type: 'int' } } } }, relationships: [{ from_table: 'orders', from_columns: ['missing'], to_table: 'customers', to_columns: ['id'] }] },
  };
  const all = buildGraph(sources, 'all');
  assert.equal(all.nodes.length, 5);
  assert.equal(new Set(all.nodes.map(node => node.id)).size, 5);
  assert.equal(all.edges.length, 1);
  assert.equal(all.skippedRelationships, 1);
  assert.match(all.edges[0].source, /^alpha:Warehouse:sales:orders$/);
  assert.equal(buildGraph(sources, 'beta').edges.length, 0);
  assert.deepEqual(buildGraph(sources, 'alpha').nodes.map(node => node.data.sourceId), ['alpha', 'alpha', 'alpha']);
  const alpha = all.nodes.filter(node => node.data.sourceId === 'alpha');
  const beta = all.nodes.filter(node => node.data.sourceId === 'beta');
  assert.ok(Math.min(...beta.map(node => node.position.x)) > Math.max(...alpha.map(node => node.position.x + 260)));
});

test('plain view has no minimap dependency', () => {
  assert.doesNotMatch(readFileSync(new URL('../src/components/PlainView.tsx', import.meta.url), 'utf8'), /MiniMap/);
});
