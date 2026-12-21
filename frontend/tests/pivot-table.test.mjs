import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';

const require = createRequire(import.meta.url);
for (const suffix of ['.ts', '.tsx']) {
  require.extensions[suffix] = (module, filename) => {
    const compiled = ts.transpileModule(readFileSync(filename, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
        target: ts.ScriptTarget.ES2022,
      },
    });
    module._compile(compiled.outputText, filename);
  };
}

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { buildPivot, getPivotFields, toPivotNumber } = require('../src/lib/pivot.ts');
const PivotView = require('../src/components/PivotView.tsx').default;
const ResultView = require('../src/components/ResultView.tsx').default;
const { ThemeProvider } = require('../src/lib/theme.tsx');

test('pivot handles numeric SQL strings (DECIMAL) and integer dimensions like booking_year', () => {
  assert.equal(toPivotNumber('17241.44'), 17241.44);
  assert.equal(toPivotNumber('1,250.50'), 1250.5);
  assert.equal(toPivotNumber('abc'), null);

  const rows = [
    { project_name: 'Oakridge', booking_year: 2024, total_sales: '12500000.00' },
    { project_name: 'Oakridge', booking_year: 2025, total_sales: '18500000.00' },
    { project_name: 'Greenwood', booking_year: 2024, total_sales: '9200000.00' },
    { project_name: 'Greenwood', booking_year: 2025, total_sales: '14100000.00' },
  ];
  const fields = getPivotFields(rows);
  assert.ok(fields.dimensions.includes('project_name'));
  assert.ok(fields.dimensions.includes('booking_year'));
  assert.deepEqual(fields.measures, ['total_sales']);

  const pivot = buildPivot(rows, 'project_name', 'booking_year', 'total_sales', 'sum');
  assert.deepEqual(pivot.rowLabels, ['Oakridge', 'Greenwood']);
  assert.deepEqual(pivot.columnLabels, ['2024', '2025']);
  assert.equal(pivot.grandTotal, 54300000);
});

test('pivot supports 1-dimension + multi-measure SQL results and enables Pivot tab in ResultView', () => {
  const rows = [
    { project_name: 'Oakridge', avg_booking_value: 25000000, booking_count: 140 },
    { project_name: 'Greenwood', avg_booking_value: 19500000, booking_count: 95 },
  ];
  const fields = getPivotFields(rows);
  assert.deepEqual(fields.dimensions, ['project_name']);
  assert.deepEqual(fields.measures, ['avg_booking_value', 'booking_count']);

  const pivot1d = buildPivot(rows, 'project_name', '', 'avg_booking_value', 'sum');
  assert.deepEqual(pivot1d.rowLabels, ['Oakridge', 'Greenwood']);
  assert.equal(pivot1d.grandTotal, 44500000);

  // PivotView renders actual pivot table markup (not the old "needs at least two categorical columns" error)
  const pivotHtml = renderToStaticMarkup(
    React.createElement(PivotView, {
      result: {
        rows,
        columns: ['project_name', 'avg_booking_value', 'booking_count'],
        row_count: 2,
        truncated: false,
      },
    }),
  );
  assert.match(pivotHtml, /Oakridge/);
  assert.match(pivotHtml, /Greenwood/);
  assert.doesNotMatch(pivotHtml, /needs at least two categorical columns/);

  // ResultView enables the Pivot tab (not disabled)
  const rvHtml = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(ResultView, {
        result: {
          rows,
          columns: ['project_name', 'avg_booking_value', 'booking_count'],
          row_count: 2,
          truncated: false,
          sql: 'SELECT project_name, AVG(sale_value) AS avg_booking_value, COUNT(*) AS booking_count FROM bookings GROUP BY project_name',
        },
      }),
    ),
  );
  assert.match(rvHtml, />Pivot</);
  assert.doesNotMatch(rvHtml, /disabled=""[^>]*>[^<]*Pivot/);
});
