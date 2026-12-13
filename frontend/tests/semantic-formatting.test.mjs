import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
const require = createRequire(import.meta.url);
for (const suffix of ['.ts', '.tsx']) require.extensions[suffix] = (module, filename) => module._compile(ts.transpileModule(readFileSync(filename, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2022 } }).outputText, filename);
const { formatValue, inferSemantic } = require('../src/utils/format_number.ts');

test('formats Indian financial, percentage and count semantics without changing raw values', () => {
  assert.match(formatValue(11_307_432_020, { type: 'currency', currency: 'INR' }, { surface: 'answer' }), /₹/);
  assert.match(formatValue(-11_178_502_780, { type: 'currency', currency: 'INR' }, { surface: 'answer' }), /₹/);
  assert.equal(formatValue(0.1567, 'percentage_fraction'), '15.67%');
  assert.equal(formatValue(45.5, 'percentage'), '45.5%');
  assert.equal(formatValue(150_000, 'count', { surface: 'answer' }), '1,50,000');
  assert.equal(formatValue(150_000, 'count', { exact: true }), '1,50,000');
  assert.equal(formatValue(0.00045678, 'decimal'), '0.000457');
  assert.equal(formatValue(null, 'currency'), '—');
});

test('ambiguous decimals remain generic and identifiers preserve leading zeros', () => {
  assert.equal(inferSemantic('measurement').type, 'unknown');
  assert.equal(formatValue(0.25, inferSemantic('measurement')), '0.25');
  assert.equal(formatValue('00125', 'identifier'), '00125');
});

test('a currency choice never changes non-monetary semantics', () => {
  assert.equal(formatValue(1423, { type: 'count' }, { currency: 'USD' }), '1,423');
  assert.equal(formatValue(123, { type: 'identifier' }, { currency: 'USD' }), '123');
  assert.equal(formatValue(250, { type: 'decimal' }, { currency: 'USD' }), '250');
  assert.equal(formatValue(12.5, { type: 'percentage' }, { currency: 'USD' }), '12.5%');
  assert.match(formatValue(1200.5, { type: 'currency', currency: 'USD' }), /\$/);
});

test('query result table surface removes currency symbols while keeping Indian comma grouping and raw numbers intact', () => {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const ResultView = require('../src/components/ResultView.tsx').default;
  const { buildPivot } = require('../src/lib/pivot.ts');
  const { prepareChartData } = require('../src/components/ResultView.tsx');

  assert.equal(formatValue(50_910_166_100, { type: 'currency', currency: 'INR' }, { surface: 'table' }), '50,91,01,66,100');
  assert.equal(formatValue(39_602_734_080, { type: 'currency', currency: 'INR' }, { surface: 'table' }), '39,60,27,34,080');
  assert.equal(formatValue(11_307_432_020, { type: 'currency', currency: 'INR' }, { surface: 'table' }), '11,30,74,32,020');
  assert.equal(formatValue(11_307_432_020, { type: 'currency', currency: 'INR' }, { surface: 'answer' }), '₹1,130.74 crore');

  const rawRow = {
    'Project Name': 'Magnolia Crest',
    'Region': 'South',
    'Total Sales Value': 50_910_166_100,
    'Total Estimated Cost': 39_602_734_080,
    'Profit': 11_307_432_020,
  };
  const result = {
    columns: Object.keys(rawRow),
    rows: [rawRow],
    row_count: 1,
    total_row_count: 1,
    truncated: false,
    column_semantics: {
      'Total Sales Value': { type: 'currency', currency: 'INR' },
      'Total Estimated Cost': { type: 'currency', currency: 'INR' },
      'Profit': { type: 'currency', currency: 'INR' },
    },
  };

  const html = renderToStaticMarkup(React.createElement(ResultView, { result }));
  assert.match(html, /50,91,01,66,100/);
  assert.match(html, /39,60,27,34,080/);
  assert.match(html, /11,30,74,32,020/);
  assert.doesNotMatch(html, /₹/);
  assert.doesNotMatch(html, /\bINR\b/);

  // Raw numeric values remain untouched for pivot tables and charts
  assert.equal(typeof result.rows[0]['Profit'], 'number');
  assert.equal(result.rows[0]['Profit'], 11_307_432_020);
  const pivot = buildPivot(result.rows, 'Project Name', 'Region', 'Profit', 'sum');
  assert.equal(pivot.grandTotal, 11_307_432_020);
  const chartData = prepareChartData(result.rows, ['Profit']);
  assert.equal(chartData.length, 1);
  assert.equal(chartData[0]['Profit'], 11_307_432_020);
});

test('dynamic semantic classification distinguishes counts, margins, per-unit monetary metrics, ratios, and IDs', () => {
  assert.equal(inferSemantic('number_of_sales').type, 'count');
  assert.equal(inferSemantic('Number of Sales').type, 'count');
  assert.equal(inferSemantic('Sales Count').type, 'count');
  assert.equal(inferSemantic('Number of Orders').type, 'count');
  assert.equal(inferSemantic('Average Number of Orders').type, 'count');
  assert.equal(inferSemantic('Units Sold').type, 'count');
  assert.equal(inferSemantic('Total Revenue').type, 'currency');
  assert.equal(inferSemantic('Profit').type, 'currency');
  assert.equal(inferSemantic('Average Order Value').type, 'currency');
  assert.equal(inferSemantic('Revenue Per Customer').type, 'currency');
  assert.equal(inferSemantic('Profit Per Unit').type, 'currency');
  assert.equal(inferSemantic('Profit Margin').type, 'percentage');
  assert.equal(inferSemantic('Growth Rate').type, 'percentage');
  assert.equal(inferSemantic('Discount Percentage').type, 'percentage');
  assert.equal(inferSemantic('Conversion Ratio').type, 'ratio');
  assert.equal(inferSemantic('project_id').type, 'identifier');
  assert.equal(inferSemantic('Invoice Number').type, 'identifier');

  assert.equal(formatValue(188, inferSemantic('Number of Sales'), { surface: 'answer', currency: 'INR' }), '188');
  assert.equal(formatValue(103_671_606_500, inferSemantic('Total Revenue'), { surface: 'answer', currency: 'INR' }), '₹10,367.16 crore');
  assert.equal(formatValue(33_086_910_500, inferSemantic('Profit'), { surface: 'answer', currency: 'INR' }), '₹3,308.69 crore');
  assert.equal(formatValue(250_000, inferSemantic('Average Order Value'), { surface: 'answer', currency: 'INR' }), '₹2.5 lakh');
  assert.equal(formatValue(25.5, inferSemantic('Profit Margin'), { surface: 'answer', currency: 'INR' }), '25.5%');
});

test('dynamic KPI cards format counts, currency, and percentages from structured rows and skip multi-row tables', () => {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const KpiCards = require('../src/components/KpiCards.tsx').default;

  const singleRowResult = {
    columns: ['project_id', 'Project Name', 'Number of Sales', 'Total Revenue', 'Profit', 'Profit Margin'],
    rows: [{
      project_id: 42,
      'Project Name': 'The Aurelian',
      'Number of Sales': 188,
      'Total Revenue': 103_671_606_500,
      Profit: 33_086_910_500,
      'Profit Margin': 31.92,
    }],
    row_count: 1,
    total_row_count: 1,
    truncated: false,
    column_semantics: {
      project_id: { type: 'identifier' },
      'Number of Sales': { type: 'count' },
      'Total Revenue': { type: 'currency', currency: 'INR' },
      Profit: { type: 'currency', currency: 'INR' },
      'Profit Margin': { type: 'percentage' },
    },
  };

  const kpiHtml = renderToStaticMarkup(React.createElement(KpiCards, { result: singleRowResult }));
  assert.match(kpiHtml, /Number of Sales/);
  assert.match(kpiHtml, />188</);
  assert.doesNotMatch(kpiHtml, /₹188/);
  assert.match(kpiHtml, /₹10,367\.16 crore/);
  assert.match(kpiHtml, /₹3,308\.69 crore/);
  assert.match(kpiHtml, /31\.92%/);
  assert.doesNotMatch(kpiHtml, /project_id/i);

  const multiRowResult = {
    ...singleRowResult,
    rows: [singleRowResult.rows[0], { ...singleRowResult.rows[0], 'Project Name': 'Second Row' }],
    row_count: 2,
    total_row_count: 2,
  };
  const emptyMarkup = renderToStaticMarkup(React.createElement(KpiCards, { result: multiRowResult }));
  assert.equal(emptyMarkup, '');
});

test('SQL tab is enabled in ResultView, formats dialect labels, and preserves Table/Pivot/Chart alongside executable SQL', () => {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const ResultView = require('../src/components/ResultView.tsx').default;
  const { formatDialectLabel } = require('../src/components/ResultView.tsx');

  assert.equal(formatDialectLabel('mssql'), 'SQL Server (T-SQL)');
  assert.equal(formatDialectLabel('tsql'), 'SQL Server (T-SQL)');
  assert.equal(formatDialectLabel('mysql'), 'MySQL');

  const sqlResult = {
    columns: ['Project Name', 'Region', 'Total Revenue'],
    rows: [
      { 'Project Name': 'Aurelian', Region: 'South', 'Total Revenue': 500000 },
      { 'Project Name': 'Magnolia', Region: 'North', 'Total Revenue': 350000 },
    ],
    row_count: 2,
    total_row_count: 2,
    truncated: false,
    dialect: 'mssql',
    source_kind: 'sql',
    sql: 'SELECT [Project Name], [Region], SUM([Revenue]) AS [Total Revenue]\nFROM [dbo].[Bookings]\nWHERE [Region] = :p0\nGROUP BY [Project Name], [Region]',
    executable_sql:
      "SELECT [Project Name], [Region], SUM([Revenue]) AS [Total Revenue]\nFROM [dbo].[Bookings]\nWHERE [Region] = 'South'\nGROUP BY [Project Name], [Region]",
    sql_parameters: ['South'],
    sql_is_parameterized: true,
    sql_standalone_executable: true,
  };

  const html = renderToStaticMarkup(React.createElement(ResultView, { result: sqlResult }));
  // Verify Table, Pivot, Chart, and SQL tabs are all present and SQL tab is NOT disabled
  assert.match(html, /Table/);
  assert.match(html, /Pivot/);
  assert.match(html, /Chart/);
  assert.match(html, /SQL/);
  const sqlTabButton = (html.match(/<button\b[\s\S]*?<\/button>/g) || []).find(b => b.includes(' SQL</button>'));
  assert.ok(sqlTabButton, 'SQL tab button must be rendered');
  assert.doesNotMatch(sqlTabButton, /disabled/, 'SQL tab button must not be disabled');

  // Even for Excel/CSV results without SQL, the SQL tab button is clickable (shows empty state when clicked)
  const excelResult = {
    columns: ['Region', 'Total Revenue'],
    rows: [{ Region: 'South', 'Total Revenue': 500000 }],
    row_count: 1,
    total_row_count: 1,
    truncated: false,
    source_kind: 'spreadsheet',
    sql: null,
    executable_sql: null,
  };
  const excelHtml = renderToStaticMarkup(React.createElement(ResultView, { result: excelResult }));
  const excelSqlTab = (excelHtml.match(/<button\b[\s\S]*?<\/button>/g) || []).find(b => b.includes(' SQL</button>'));
  assert.ok(excelSqlTab);
  assert.doesNotMatch(excelSqlTab, /disabled/);
});
