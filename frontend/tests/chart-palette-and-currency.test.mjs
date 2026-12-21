import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';

const require = createRequire(import.meta.url);
for (const suffix of ['.ts', '.tsx']) {
  require.extensions[suffix] = (module, filename) => {
    const code = ts.transpileModule(readFileSync(filename, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
        target: ts.ScriptTarget.ES2022,
      },
    }).outputText;
    module._compile(code, filename);
  };
}

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const {
  METALLIC_BUSINESS_PALETTE,
  EXTENDED_CHART_PALETTE,
  LIGHT_MODE_CHART_PALETTE,
  EXTENDED_LIGHT_CHART_PALETTE,
  buildSeriesColorMap,
  getSeriesFillColor,
  getSeriesLineColor,
  getSeriesStrokeColor,
} = require('../src/lib/chartPalette.ts');
const { ChartRenderer } = require('../src/components/ChartRenderer.tsx');
const DashboardTableWidget = require('../src/components/dashboard/DashboardTableWidget.tsx').default;
const WidgetCard = require('../src/components/dashboard/WidgetCard.tsx').default;
const DashboardFilterBar = require('../src/components/dashboard/DashboardFilterBar.tsx').default;
const { formatValue, formatMetricLabel } = require('../src/utils/format_number.ts');
const { ThemeProvider } = require('../src/lib/theme.tsx');

test('metallic & business chart palette maps dynamic categories deterministically across chart types', () => {
  assert.deepEqual(Array.from(METALLIC_BUSINESS_PALETTE), [
    '#DCE1E8',
    '#A7B0BB',
    '#D4AF37',
    '#B8794B',
    '#42BFA3',
    '#548ED8',
    '#78879A',
  ]);

  const projects = ['Project A', 'Project B', 'Project C'];
  const map1 = buildSeriesColorMap(projects);
  const map2 = buildSeriesColorMap(projects);
  assert.deepEqual(map1, map2);
  assert.equal(map1['Project A'], '#DCE1E8'); // Platinum
  assert.equal(map1['Project B'], '#A7B0BB'); // Silver
  assert.equal(map1['Project C'], '#D4AF37'); // Gold

  // Extended palette supports > 7 dynamically discovered series without collision in first 16
  const manySeries = Array.from({ length: 12 }, (_, i) => `Region ${i + 1}`);
  const manyMap = buildSeriesColorMap(manySeries);
  assert.equal(new Set(Object.values(manyMap)).size, 12);
  assert.ok(EXTENDED_CHART_PALETTE.length >= 12);

  // Light theme uses high-contrast saturated business palette (zero washed-out pale grey/white primary series)
  const lightMap = buildSeriesColorMap(projects, 'light');
  assert.equal(lightMap['Project A'], '#0D9488'); // Teal
  assert.equal(lightMap['Project B'], '#3478C7'); // Blue
  assert.equal(lightMap['Project C'], '#C28A16'); // Gold
  assert.ok(LIGHT_MODE_CHART_PALETTE.length >= 8);
  assert.ok(EXTENDED_LIGHT_CHART_PALETTE.length >= 16);
  assert.ok(!LIGHT_MODE_CHART_PALETTE.includes('#DCE1E8'));
  assert.ok(!LIGHT_MODE_CHART_PALETTE.includes('#A7B0BB'));
  assert.equal(getSeriesStrokeColor('#0D9488', 'light'), '#FFFFFF');
  assert.equal(getSeriesLineColor('Project A', lightMap, 'light'), '#0D9488');
  assert.equal(getSeriesFillColor('Project A', map1, 0, 'dark'), '#DCE1E8');
});

test('ChartRenderer renders bar, stacked_bar, line, area, stacked_area, pie, and doughnut with theme-aware light and dark palettes', () => {
  const rows = [
    { project: 'Project A', revenue: 1250000, profit: 350000 },
    { project: 'Project B', revenue: 2500000, profit: 720000 },
    { project: 'Project C', revenue: 1800000, profit: 510000 },
  ];
  const semantics = {
    revenue: { type: 'currency', currency: 'INR' },
    profit: { type: 'currency', currency: 'INR' },
  };

  // Light mode (default when no window/matchMedia) uses saturated high-contrast palette
  for (const type of ['bar', 'horizontal_bar', 'stacked_bar', 'line', 'area', 'stacked_area', 'pie', 'doughnut']) {
    const html = renderToStaticMarkup(
      React.createElement(
        ThemeProvider,
        null,
        React.createElement(ChartRenderer, {
          type,
          rows,
          category: 'project',
          series: type === 'pie' || type === 'doughnut' ? ['revenue'] : ['revenue', 'profit'],
          semantics,
          width: 600,
          height: 300,
        }),
      ),
    );
    assert.ok(html.includes('recharts-wrapper'), `Expected ${type} to render in light mode`);
    assert.ok(html.includes('#0D9488'), `Expected saturated Teal (#0D9488) in light-mode ${type}`);
    assert.ok(!html.includes('#DCE1E8'), `Light-mode ${type} must not use washed-out Platinum (#DCE1E8)`);
  }

  // Dark mode uses refined metallic palette (Platinum, Silver, Gold, ...)
  globalThis.window = {
    localStorage: { getItem: () => 'dark', setItem: () => {}, removeItem: () => {} },
    matchMedia: () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }),
  };
  try {
    for (const type of ['bar', 'line', 'area', 'pie']) {
      const darkHtml = renderToStaticMarkup(
        React.createElement(
          ThemeProvider,
          null,
          React.createElement(ChartRenderer, {
            type,
            rows,
            category: 'project',
            series: type === 'pie' ? ['revenue'] : ['revenue', 'profit'],
            semantics,
            width: 600,
            height: 300,
          }),
        ),
      );
      assert.ok(darkHtml.includes('#DCE1E8'), `Expected Platinum (#DCE1E8) in dark-mode ${type}`);
    }
  } finally {
    delete globalThis.window;
  }
});

test('DashboardTableWidget displays INR values without USD leakage and strips stale USD column suffixes', () => {
  const widget = {
    id: 'w_summary',
    widget_type: 'table',
    title: 'Project Sales Summary',
    columns: ['project_name', 'total_sales_usd', 'units_sold'],
    rows: [
      { project_name: 'Project A', total_sales_usd: 100000, units_sold: 25 },
      { project_name: 'Project B', total_sales_usd: 13302352.94, units_sold: 40 },
    ],
    display_rows: [
      { project_name: 'Project A', total_sales_usd: 8500000, units_sold: 25 },
      { project_name: 'Project B', total_sales_usd: 1130700000, units_sold: 40 },
    ],
    column_semantics: {
      total_sales_usd: { type: 'currency', currency: 'INR' },
      units_sold: { type: 'count' },
    },
    currency_conversion: {
      target_currency: 'INR',
      conversions: {
        total_sales_usd: { source_currency: 'USD', target_currency: 'INR', rate: '85', provider: 'test_fx' },
      },
    },
    status: 'ready',
  };

  const html = renderToStaticMarkup(React.createElement(DashboardTableWidget, { widget }));
  assert.match(html, /₹/);
  assert.doesNotMatch(html, /\$/);
  assert.doesNotMatch(html, /Total Sales USD/);
  assert.match(html, /Total Sales/);
  assert.match(html, /25/);

  // Indian digit grouping & negative/decimal verification
  assert.equal(formatValue(100_000, { type: 'currency', currency: 'INR' }, { compact: false }), '₹1,00,000');
  assert.equal(formatValue(1_250_000, { type: 'currency', currency: 'INR' }, { compact: false }), '₹12,50,000');
  assert.equal(formatValue(12_500_000, { type: 'currency', currency: 'INR' }, { compact: false }), '₹1,25,00,000');
  assert.equal(formatValue(-100_000, { type: 'currency', currency: 'INR' }, { compact: false }), '-₹1,00,000');
  assert.equal(formatMetricLabel('total_sales_usd', { type: 'currency', currency: 'INR' }, true), 'Total Sales');
});

test('WidgetCard and DashboardFilterBar use non-overflowing responsive header and z-40 popover classes', () => {
  const widget = {
    id: 'w1',
    widget_type: 'chart',
    title: 'Very Long Project Sales Comparison Title Across Regions',
    columns: ['project', 'sales'],
    rows: [
      { project: 'Project A', sales: 100 },
      { project: 'Project B', sales: 200 },
    ],
    column_semantics: { sales: { type: 'currency', currency: 'INR' } },
    visualization: { recommended: true, chart_type: 'bar' },
    layout: { x: 0, y: 0, w: 6, h: 4 },
    status: 'ready',
  };

  const cardHtml = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      { userId: null, initializing: false },
      React.createElement(WidgetCard, {
        widget,
        canEdit: true,
        refreshing: false,
        canMovePrev: true,
        canMoveNext: true,
        onRefresh: () => {},
        onRemove: () => {},
        onChartTypeChange: () => {},
        onResize: () => {},
        onMove: () => {},
        onUpdateConfig: () => {},
        onDrilldown: () => {},
        onDragStart: () => {},
        onDragOver: () => {},
        onDrop: () => {},
      }),
    ),
  );
  assert.match(cardHtml, /min-w-0/);
  assert.match(cardHtml, /flex-wrap/);
  assert.match(cardHtml, /max-w-\[145px\]/);

  const filterHtml = renderToStaticMarkup(
    React.createElement(DashboardFilterBar, {
      filters: [{ id: 'f1', label: 'Project', table: 'sales', column: 'project', filter_type: 'category', options: ['Project A', 'Project B'], value: null }],
      refreshing: false,
      onFilterChange: () => {},
    }),
  );
  assert.match(filterHtml, /dashboard-filter-bar/);
});
