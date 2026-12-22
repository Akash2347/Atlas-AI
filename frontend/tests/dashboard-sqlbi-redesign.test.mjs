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
const { inferMetricPolarity, resolveDeltaTone } = require('../src/lib/dashboardTokens.ts');
const { validateWidgetSpec } = require('../src/components/dashboard/widgetRegistry.ts');
const { CHART_REGISTRY, compatibleCharts } = require('../src/lib/chartContract.ts');
const { ChartRenderer } = require('../src/components/ChartRenderer.tsx');
const { ThemeProvider } = require('../src/lib/theme.tsx');
const DashboardKpiWidget = require('../src/components/dashboard/DashboardKpiWidget.tsx').default;
const DashboardCanvas = require('../src/components/dashboard/DashboardCanvas.tsx').default;

test('SQLBI Rule 11: inverse metrics resolve rising deltas as negative and falling deltas as positive', () => {
  assert.equal(inferMetricPolarity('cancellation_rate', 'Cancellation Rate'), 'negative_good');
  assert.equal(inferMetricPolarity('operating_cost', 'Operating Cost'), 'negative_good');
  assert.equal(inferMetricPolarity('total_revenue', 'Total Revenue'), 'positive_good');
  assert.equal(inferMetricPolarity('sensor_temp', 'Zone Temperature'), 'neutral');

  assert.equal(resolveDeltaTone(12.5, 'negative_good'), 'negative');
  assert.equal(resolveDeltaTone(-8.0, 'negative_good'), 'positive');
  assert.equal(resolveDeltaTone(12.5, 'positive_good'), 'positive');
  assert.equal(resolveDeltaTone(-8.0, 'positive_good'), 'negative');
  assert.equal(resolveDeltaTone(0, 'negative_good'), 'neutral');
});

test('Controlled widget registry validates approved widget types and rejects malformed specs', () => {
  assert.equal(validateWidgetSpec({ id: 'w1', widget_type: 'kpi', title: 'Total Sales' }).valid, true);
  assert.equal(validateWidgetSpec({ id: 'w2', widget_type: 'chart', title: 'Sales Trend' }).valid, true);
  assert.equal(validateWidgetSpec({ id: 'w3', widget_type: 'table', title: 'Breakdown' }).valid, true);
  assert.equal(validateWidgetSpec({ id: '', widget_type: 'kpi', title: 'Missing ID' }).valid, false);
  assert.equal(validateWidgetSpec({ id: 'w4', widget_type: 'unknown_kind', title: 'Bad Type' }).valid, false);
});

test('ChartContract and ChartRenderer support stacked_bar_100 and histogram with low-noise styling', () => {
  const types = CHART_REGISTRY.map(c => c.type);
  assert.ok(types.includes('stacked_bar_100'));
  assert.ok(types.includes('histogram'));
  assert.ok(compatibleCharts(['a', 'b'], ['region']).some(c => c.type === 'stacked_bar_100'));
  assert.ok(compatibleCharts(['freq'], ['bucket']).some(c => c.type === 'histogram'));

  const html100 = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(ChartRenderer, {
        type: 'stacked_bar_100',
        rows: [
          { region: 'North', online: 60, retail: 40 },
          { region: 'South', online: 30, retail: 70 },
        ],
        category: 'region',
        series: ['online', 'retail'],
        width: 480,
        height: 260,
      }),
    ),
  );
  assert.match(html100, /<svg/);

  const htmlHist = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(ChartRenderer, {
        type: 'histogram',
        rows: [
          { bucket: '0-10', freq: 12 },
          { bucket: '10-20', freq: 28 },
        ],
        category: 'bucket',
        series: ['freq'],
        width: 480,
        height: 260,
      }),
    ),
  );
  assert.match(htmlHist, /<svg/);
});

test('DashboardKpiWidget applies inverse polarity tone and DashboardCanvas renders 3-layer switcher and quality badge', () => {
  const kpiHtml = renderToStaticMarkup(
    React.createElement(DashboardKpiWidget, {
      highlighted: true,
      widget: {
        id: 'kpi_cancel',
        widget_type: 'kpi',
        title: 'Cancellation Rate',
        question: 'Cancellation rate',
        layout: { x: 0, y: 0, w: 4, h: 2 },
        columns: ['cancellation_rate', 'pct_change'],
        rows: [{ cancellation_rate: 14.2, pct_change: 3.1 }],
        row_count: 1,
        status: 'ready',
      },
    }),
  );
  assert.match(kpiHtml, /data-delta-tone="negative"/);
  assert.match(kpiHtml, /unfavorable change/);

  const canvasHtml = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(DashboardCanvas, {
        initialDashboard: {
          dashboard_id: 'dash-3layer',
          title: 'Executive Operations',
          description: 'Operations performance across regions.',
          purpose: 'Track throughput and regional mix.',
          version: 1,
          active_version: 1,
          role: 'owner',
          source_ids: ['src-1'],
          filters: [],
          quality: {
            overall_status: 'verified',
            data_verified: true,
            data_integrity_score: 100,
            design_quality_score: 96,
            dimensions_evaluated: ['metric_validity', 'chart_suitability'],
            issue_counts: { critical: 0, high: 0, medium: 0, low: 0 },
            issues: [],
            auto_corrections: [],
          },
          widgets: [
            {
              id: 'w_kpi',
              widget_type: 'kpi',
              title: 'Total Output',
              question: 'Total output',
              layout: { x: 0, y: 0, w: 4, h: 2 },
              columns: ['total_output'],
              rows: [{ total_output: 12000 }],
              row_count: 1,
              status: 'ready',
              layer: 'overview',
              priority: 1,
            },
            {
              id: 'w_chart',
              widget_type: 'chart',
              title: 'Output by Region',
              question: 'Output by region',
              layout: { x: 0, y: 2, w: 6, h: 4 },
              columns: ['region', 'total_output'],
              rows: [
                { region: 'North', total_output: 7000 },
                { region: 'South', total_output: 5000 },
              ],
              row_count: 2,
              status: 'ready',
              visualization: {
                recommended: true,
                chart_type: 'bar',
                category_field: 'region',
                value_field: 'total_output',
                series: ['total_output'],
              },
              layer: 'analysis',
            },
            {
              id: 'w_table',
              widget_type: 'table',
              title: 'Detailed Records',
              question: 'Detailed records',
              layout: { x: 0, y: 6, w: 12, h: 5 },
              columns: ['region', 'total_output'],
              rows: [
                { region: 'North', total_output: 7000 },
                { region: 'South', total_output: 5000 },
              ],
              row_count: 2,
              status: 'ready',
              layer: 'details',
            },
          ],
        },
      }),
    ),
  );
  assert.match(canvasHtml, /data-testid="dashboard-layer-switcher"/);
  assert.match(canvasHtml, /data-testid="dashboard-quality-badge"/);
  assert.match(canvasHtml, /Verified/);
  assert.match(canvasHtml, /data-testid="dashboard-kpi-strip"/);
  assert.match(canvasHtml, /data-testid="dashboard-main-grid"/);
  assert.match(canvasHtml, /data-testid="dashboard-details-section"/);
  assert.match(canvasHtml, /data-testid="dashboard-actions-menu-btn"/);
});

test('DeleteDashboardModal shows dashboard title, warning copy, and hides owner actions from viewers', () => {
  const DeleteDashboardModal = require('../src/components/dashboard/DeleteDashboardModal.tsx').default;
  const modalHtml = renderToStaticMarkup(
    React.createElement(DeleteDashboardModal, {
      dashboardTitle: 'Executive Operations',
      deleting: false,
      error: null,
      onConfirm: () => {},
      onCancel: () => {},
    }),
  );
  assert.match(modalHtml, /data-testid="delete-dashboard-modal"/);
  assert.match(modalHtml, /Executive Operations/);
  assert.match(modalHtml, /data-testid="delete-dashboard-confirm"/);
  assert.match(modalHtml, /data-testid="delete-dashboard-cancel"/);
  assert.match(modalHtml, /will not be affected/);

  // Viewer role must NOT see the owner actions menu (delete option)
  const viewerHtml = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(DashboardCanvas, {
        initialDashboard: {
          dashboard_id: 'dash-viewer',
          title: 'Shared Read-Only Dashboard',
          version: 1,
          active_version: 1,
          role: 'viewer',
          source_ids: ['src-1'],
          filters: [],
          widgets: [
            {
              id: 'w1',
              widget_type: 'kpi',
              title: 'Total Output',
              question: 'Total output',
              layout: { x: 0, y: 0, w: 4, h: 2 },
              columns: ['total_output'],
              rows: [{ total_output: 100 }],
              row_count: 1,
              status: 'ready',
            },
          ],
        },
      }),
    ),
  );
  // Viewer role sees overflow menu (Export as CSV + Email dashboard) but NOT Delete dashboard
  assert.match(viewerHtml, /data-testid="dashboard-actions-menu-btn"/);
  assert.match(viewerHtml, /data-testid="dashboard-export-csv-action"/);
  assert.match(viewerHtml, /data-testid="dashboard-email-action"/);
  assert.doesNotMatch(viewerHtml, /data-testid="dashboard-delete-action"/);
});
