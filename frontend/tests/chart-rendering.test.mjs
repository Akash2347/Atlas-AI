import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import test from 'node:test';

const bundle = await build({
  entryPoints: [fileURLToPath(new URL('../src/components/ResultView.tsx', import.meta.url))],
  bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external', jsx: 'automatic', tsconfigRaw: {},
  plugins: [{ name: 'local-source', setup(builder) {
    builder.onResolve({ filter: /.*/ }, args => {
      if (args.kind !== 'entry-point' && !args.path.startsWith('.')) return { path: args.path, external: true };
      const base = path.resolve(args.importer ? path.dirname(args.importer) : process.cwd(), args.path);
      const resolved = [base, base + '.ts', base + '.tsx'].find(candidate => existsSync(candidate));
      if (!resolved) throw new Error('Missing source: ' + base);
      return { path: resolved, namespace: 'source' };
    });
    builder.onLoad({ filter: /.*/, namespace: 'source' }, args => ({
      contents: readFileSync(args.path, 'utf8'), loader: args.path.endsWith('.tsx') ? 'tsx' : 'ts',
    }));
  } }],
});
const module = { exports: {} };
new Function('require', 'module', 'exports', bundle.outputFiles[0].text)(createRequire(import.meta.url), module, module.exports);

const rows = [{ category: 'East', first: 12, second: 8 }, { category: 'West', first: 7, second: 11 }];
const cases = [
  ['bar', ['first']], ['horizontal_bar', ['first']], ['grouped_bar', ['first', 'second']], ['stacked_bar', ['first', 'second']],
  ['line', ['first']], ['multi_line', ['first', 'second']], ['area', ['first']], ['stacked_area', ['first', 'second']],
  ['pie', ['first']], ['doughnut', ['first']], ['scatter', ['first', 'second']],
];

test('chart data preparation keeps valid numeric points for every registered chart type', () => {
  for (const [type, series] of cases) {
    assert.equal(module.exports.prepareChartData(rows, series).length, rows.length, type);
  }
  assert.equal(module.exports.prepareChartData([{ category: 'East', first: null }, { category: 'West', first: '12' }], ['first']).length, 0);
});

test('chart renderer forwards dimensions and emits Recharts SVG markup', () => {
  for (const [type, series] of cases) {
    const markup = renderToStaticMarkup(React.createElement(module.exports.ChartRenderer, { type, rows, category: 'category', series, width: 800, height: 360 }));
    assert.match(markup, /<svg/, `${type} chart should render SVG when dimensions are supplied`);
  }
});
