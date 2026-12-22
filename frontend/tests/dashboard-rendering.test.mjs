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
const ChatMessage = require('../src/components/ChatMessage.tsx').default;
const { getFriendlyProcessingCopy } = require('../src/components/ProcessingIndicator.tsx');
const { resolveEffectiveWidgetType } = require('../src/components/dashboard/WidgetCard.tsx');
const { isValidDateRange } = require('../src/components/dashboard/DashboardFilterBar.tsx');
const { affectedWidgetsForFilters } = require('../src/components/dashboard/DashboardCanvas.tsx');
const { formatExactValue, formatMetricLabel, formatValue, formatAxisCategory, inferSemantic } = require('../src/utils/format_number.ts');
const { human } = require('../src/lib/utils.ts');

test('native BI dashboard renders KPI, chart, table, filters, and partial widget error inside chat message', () => {
  const html = renderToStaticMarkup(
    React.createElement(ChatMessage, {
      message: {
        id: 42,
        role: 'assistant',
        content: 'Created **Operations Dashboard** with 3 active widget(s).',
        result: {
          rows: [],
          columns: [],
          row_count: 0,
          truncated: false,
          verification: { status: 'VERIFIED' },
          dashboard: {
            dashboard_id: 'dash-001',
            title: 'Operations Dashboard',
            description: 'Dynamic overview',
            version: 2,
            active_version: 2,
            role: 'owner',
            source_ids: ['db_1'],
            filters: [
              {
                id: 'f_region',
                label: 'Region',
                table: 'shipments',
                column: 'region',
                filter_type: 'category',
                options: ['North', 'South'],
              },
              {
                id: 'f_date',
                label: 'Shipped Date',
                table: 'shipments',
                column: 'shipped_date',
                filter_type: 'date_range',
              },
            ],
            widgets: [
              {
                id: 'w_kpi',
                widget_type: 'kpi',
                title: 'Total Shipments',
                question: 'Count shipments',
                layout: { x: 0, y: 0, w: 4, h: 2 },
                rows: [{ total_shipments: 1240 }],
                columns: ['total_shipments'],
                row_count: 1,
                status: 'ready',
              },
              {
                id: 'w_table',
                widget_type: 'table',
                title: 'Regional Summary',
                question: 'Summary by region',
                layout: { x: 0, y: 2, w: 12, h: 5 },
                rows: [
                  { region: 'North', volume: 700 },
                  { region: 'South', volume: 540 },
                ],
                columns: ['region', 'volume'],
                row_count: 2,
                drilldown: { enabled: true, dimension: 'region' },
                status: 'ready',
              },
              {
                id: 'w_failed',
                widget_type: 'chart',
                title: 'Failed Widget',
                question: 'Broken metric',
                layout: { x: 4, y: 0, w: 6, h: 4 },
                rows: [],
                columns: [],
                row_count: 0,
                status: 'error',
                error: 'Could not verify query for this widget.',
              },
            ],
          },
        },
      },
      userInitials: 'AK',
      onEmail: () => {},
    }),
  );

  assert.match(html, /data-testid="atlas-bi-dashboard"/);
  assert.match(html, /Operations Dashboard/);
  assert.match(html, /v2/);
  assert.match(html, /data-testid="dashboard-filter-bar"/);
  assert.match(html, /Total Shipments/);
  assert.match(html, /1,240/);
  assert.match(html, /Regional Summary/);
  assert.match(html, /North/);
  // Partial failure is isolated: failed widget shows retry card while healthy widgets render
  assert.match(html, /1 widget could not load/);
  assert.match(html, /Retry widget/);
});

test('processing indicator only accepts whitelisted friendly dashboard copy and hides internals', () => {
  const friendly = getFriendlyProcessingCopy('chat', 1, 'Generating visualizations...');
  assert.equal(friendly.title, 'Generating visualizations');

  // Non-whitelisted internal diagnostics must NEVER leak into user UI
  const leaked = getFriendlyProcessingCopy('chat', 1, 'Gemini SQL generation attempt 2 failed');
  assert.doesNotMatch(leaked.title, /Gemini|SQL|attempt/i);
  assert.equal(leaked.title, 'Atlas AI is analyzing your request');
});

test('scalar aggregate marked as chart is auto-promoted to KPI strip with INR crore and count formatting', () => {
  const scalarAsChart = {
    id: 'w_scalar_sales',
    widget_type: 'chart',
    title: 'total_sales_value',
    question: 'Total sales value',
    layout: { x: 0, y: 0, w: 6, h: 4 },
    rows: [{ total_sales_value: 63541367.58612 }],
    columns: ['total_sales_value'],
    column_semantics: { total_sales_value: { type: 'currency', currency: 'INR' } },
    row_count: 1,
    status: 'ready',
  };
  const countWithPrior = {
    id: 'w_bookings',
    widget_type: 'kpi',
    title: 'total_bookings',
    question: 'Total bookings vs previous',
    layout: { x: 0, y: 0, w: 3, h: 2 },
    rows: [{ total_bookings: 8012, previous_bookings: 7400 }],
    columns: ['total_bookings', 'previous_bookings'],
    column_semantics: {
      total_bookings: { type: 'count' },
      previous_bookings: { type: 'count' },
    },
    row_count: 1,
    status: 'ready',
  };
  const negativeKpi = {
    id: 'w_neg',
    widget_type: 'kpi',
    title: 'Net Loss',
    question: 'Net profit/loss',
    layout: { x: 0, y: 0, w: 3, h: 2 },
    rows: [{ net_profit: -450000 }],
    columns: ['net_profit'],
    column_semantics: { net_profit: { type: 'currency', currency: 'INR' } },
    row_count: 1,
    status: 'ready',
  };
  const emptyWidget = {
    id: 'w_empty',
    widget_type: 'table',
    title: 'Empty Table',
    question: 'Filtered rows',
    layout: { x: 0, y: 2, w: 12, h: 4 },
    rows: [],
    columns: ['region', 'amount'],
    row_count: 0,
    status: 'empty',
  };

  assert.equal(resolveEffectiveWidgetType(scalarAsChart), 'kpi');

  const html = renderToStaticMarkup(
    React.createElement(ChatMessage, {
      message: {
        id: 99,
        role: 'assistant',
        content: 'Dashboard ready.',
        result: {
          rows: [],
          columns: [],
          row_count: 0,
          truncated: false,
          dashboard: {
            dashboard_id: 'dash-viz-1',
            title: 'Executive Overview',
            version: 1,
            active_version: 1,
            role: 'owner',
            source_ids: ['db1'],
            filters: [
              { id: 'f_active', label: 'Region', table: 'sales', column: 'region', filter_type: 'category', options: ['North', 'South'], value: ['North'] },
              { id: 'f_irrelevant', label: 'Constant', table: 'sales', column: 'const', filter_type: 'category', options: ['OnlyOne'] },
            ],
            widgets: [scalarAsChart, countWithPrior, negativeKpi, emptyWidget],
          },
        },
      },
      userInitials: 'AK',
      onEmail: () => {},
    }),
  );

  // KPI strip rendered with humanized titles (no raw SQL aliases) and proper Indian formatting
  assert.match(html, /data-testid="dashboard-kpi-strip"/);
  assert.match(html, /Total Sales Value/);
  assert.match(html, /₹6\.35 crore/);
  // Exact value is preserved in hover title attribute, NOT printed as cluttered full-number subtitle text
  assert.match(html, /title="Exact value: ₹6,35,41,367\.59"/);
  assert.doesNotMatch(html, />₹6,35,41,367\.59</);
  assert.match(html, /Total Bookings/);
  assert.match(html, /8,012/);
  assert.match(html, /\+8\.3%/); // valid comparison computed from real prior value
  assert.match(html, /-₹4\.5 lakh/);
  assert.match(html, /No matching records for the current filters/);
  // Applied filter chip shown; irrelevant 1-option filter hidden
  assert.match(html, /Applied:/);
  assert.doesNotMatch(html, /Constant:/);
});

test('centralized Indian financial formatting matches across KPI, axis, tooltip, and dashboard table surfaces', () => {
  const inr = { type: 'currency', currency: 'INR' };

  assert.equal(human('total_sales_value'), 'Total Sales Value');
  assert.equal(human('total_bookings'), 'Total Bookings');

  // Exact threshold and magnitude rules across answer, axis, tooltip, and dashboard_table surfaces
  for (const surface of ['answer', 'axis', 'tooltip', 'dashboard_table']) {
    assert.equal(formatValue(0, inr, { surface }), '₹0');
    assert.equal(formatValue(75_000, inr, { surface }), '₹75,000');
    assert.equal(formatValue(100_000, inr, { surface }), '₹1 lakh');
    assert.equal(formatValue(2_500_000, inr, { surface }), '₹25 lakh');
    assert.equal(formatValue(10_000_000, inr, { surface }), '₹1 crore');
    assert.equal(formatValue(1_000_000_000, inr, { surface }), '₹100 crore');
    assert.equal(formatValue(100_000_000_000, inr, { surface }), '₹10,000 crore');
    assert.equal(formatValue(50_909_343_710, inr, { surface }), '₹5,090.93 crore');
    assert.equal(formatValue(509_093_437_100, inr, { surface }), '₹50,909.34 crore');
    assert.equal(formatValue(104_653_593_600, inr, { surface }), '₹10,465.36 crore');
    assert.equal(formatValue(60_523_158_500, inr, { surface }), '₹6,052.32 crore');
    assert.equal(formatValue(63_541_367.58612, inr, { surface }), '₹6.35 crore');
    assert.equal(formatValue(-450_000, inr, { surface }), '-₹4.5 lakh');
    assert.equal(formatValue(-50_909_343_710, inr, { surface }), '-₹5,090.93 crore');
    assert.equal(formatValue(12_345.678, inr, { surface }), '₹12,345.68');
    assert.equal(formatValue(null, inr, { surface }), '—');
  }

  // Axis ticks match Power BI / Indian convention cleanly
  assert.equal(formatValue(5_000_000_000, inr, { surface: 'axis' }), '₹500 crore');
  assert.equal(formatValue(10_000_000_000, inr, { surface: 'axis' }), '₹1,000 crore');
  assert.equal(formatValue(15_000_000_000, inr, { surface: 'axis' }), '₹1,500 crore');

  // Exact underlying values retained for hover tooltips
  assert.equal(formatExactValue(509_093_437_100, inr), '₹5,09,09,34,37,100');
  assert.equal(formatExactValue(63_541_367.58612, inr), '₹6,35,41,367.59');

  // Non-financial values are NEVER converted to lakh/crore or given currency symbols
  assert.equal(formatValue(8012, inferSemantic('total_bookings'), { surface: 'answer' }), '8,012');
  assert.equal(formatValue(150_000, inferSemantic('total_bookings'), { surface: 'answer' }), '1,50,000');
  assert.equal(formatValue(7386, inferSemantic('units_sold'), { surface: 'dashboard_table' }), '7,386');
  assert.equal(formatValue(26.8, inferSemantic('profit_margin'), { surface: 'dashboard_table' }), '26.8%');
  assert.equal(formatValue(1_250_000, { type: 'currency', currency: 'USD' }, { surface: 'axis' }), '$1.3M');

  // Dashboard table renders mixed financial and non-financial columns with compact crore/lakh + exact hover tooltip
  const DashboardTableWidget = require('../src/components/dashboard/DashboardTableWidget.tsx').default;
  const tableRows = [
    { project_name: 'Alpha', total_sales_value: 509_093_437_100, total_bookings: 8012, profit_margin: 26.8 },
    { project_name: 'Beta', total_sales_value: 2_500_000, total_bookings: 150_000, profit_margin: 14.2 },
  ];
  const tableHtml = renderToStaticMarkup(
    React.createElement(DashboardTableWidget, {
      widget: {
        id: 'w_tbl_mix',
        widget_type: 'table',
        title: 'Project Summary',
        question: 'Summary',
        layout: { x: 0, y: 0, w: 12, h: 4 },
        rows: tableRows,
        columns: ['project_name', 'total_sales_value', 'total_bookings', 'profit_margin'],
        column_semantics: {
          total_sales_value: { type: 'currency', currency: 'INR' },
          total_bookings: { type: 'count' },
          profit_margin: { type: 'percentage' },
        },
        row_count: 2,
        status: 'ready',
      },
    }),
  );
  assert.match(tableHtml, /₹50,909\.34 crore/);
  assert.match(tableHtml, /title="Exact value: ₹5,09,09,34,37,100"/);
  assert.match(tableHtml, /₹25 lakh/);
  assert.match(tableHtml, /8,012/);
  assert.match(tableHtml, /1,50,000/);
  assert.match(tableHtml, /26\.8%/);
  // Raw underlying numbers remain unmodified for sorting and export
  assert.equal(typeof tableRows[0].total_sales_value, 'number');
  assert.equal(tableRows[0].total_sales_value, 509_093_437_100);

  assert.equal(formatAxisCategory('2026-01', 16), "Jan '26");
  assert.equal(formatAxisCategory('2026-01-15', 40), 'Jan 15, 2026');
  assert.equal(formatAxisCategory('Very Long Category Name That Exceeds Limit', 14), 'Very Long Cat…');

  // Regression guard: singular 'sale' columns (total_sale_value, total_sale_value_sum) & brokerage classify as currency
  assert.equal(inferSemantic('total_sale_value').type, 'currency');
  assert.equal(inferSemantic('total_sale_value_sum').type, 'currency');
  assert.equal(inferSemantic('total_brokerage_amount').type, 'currency');

  // Component-level rendering proof: KPI card, Bar/Line ChartRenderer SVG axes, and Table cells all show crore/lakh
  const DashboardKpiWidget = require('../src/components/dashboard/DashboardKpiWidget.tsx').default;
  const { ChartRenderer } = require('../src/components/ChartRenderer.tsx');
  const kpiHtml = renderToStaticMarkup(
    React.createElement(DashboardKpiWidget, {
      widget: {
        id: 'kpi_total_sales',
        widget_type: 'kpi',
        title: 'Total Sales Value',
        question: 'Total sales value',
        layout: { x: 0, y: 0, w: 3, h: 2 },
        rows: [{ total_sale_value_sum: 509_093_437_100 }],
        columns: ['total_sale_value_sum'],
        column_semantics: { total_sale_value_sum: { type: 'currency', currency: 'INR' } },
        row_count: 1,
        status: 'ready',
      },
    }),
  );
  assert.match(kpiHtml, />₹50,909\.34 crore</);
  assert.doesNotMatch(kpiHtml, />₹?5,09,09,34,37,100</);
  assert.doesNotMatch(kpiHtml, />509093437100</);

  const barHtml = renderToStaticMarkup(
    React.createElement(ChartRenderer, {
      type: 'bar',
      width: 600,
      height: 300,
      category: 'project_name',
      series: ['total_sale_value'],
      semantics: { total_sale_value: { type: 'currency', currency: 'INR' } },
      rows: [
        { project_name: 'The Aurelian', total_sale_value: 104_653_593_600 },
        { project_name: 'Magnolia Crest', total_sale_value: 60_523_158_500 },
      ],
    }),
  );
  assert.match(barHtml, /₹.*crore/);
  assert.doesNotMatch(barHtml, /104653593600/);

  const lineHtml = renderToStaticMarkup(
    React.createElement(ChartRenderer, {
      type: 'line',
      width: 600,
      height: 300,
      category: 'booking_month',
      series: ['total_sale_value'],
      semantics: { total_sale_value: { type: 'currency', currency: 'INR' } },
      rows: [
        { booking_month: '2021-04-01', total_sale_value: 3_390_573_300 },
        { booking_month: '2022-04-01', total_sale_value: 15_485_300_000 },
      ],
    }),
  );
  assert.match(lineHtml, /₹.*crore/);
  assert.doesNotMatch(lineHtml, /15485300000/);

  // International currencies use billion/million and locale-aware symbols, NEVER lakh/crore
  assert.equal(formatValue(6_109_121_245.2, { type: 'currency', currency: 'USD' }, { surface: 'answer' }), '$6.11 billion');
  assert.equal(formatValue(12_500_000, { type: 'currency', currency: 'EUR' }, { surface: 'answer' }), '€12.5 million');
  assert.equal(formatValue(4_200_000, { type: 'currency', currency: 'GBP' }, { surface: 'answer' }), '£4.2 million');
  assert.equal(formatValue(18_400_000, { type: 'currency', currency: 'AED' }, { surface: 'answer' }), 'AED 18.4 million');
  assert.equal(formatValue(75_000, { type: 'currency', currency: 'USD' }, { surface: 'answer' }), '$75,000');
  assert.equal(formatValue(500_000_000, { type: 'currency', currency: 'USD' }, { surface: 'axis' }), '$500M');

  // Converted DashboardCanvas renders currency selector, active FX rate badge, USD KPI + original INR hover hint
  const DashboardCanvas = require('../src/components/dashboard/DashboardCanvas.tsx').default;
  const usdDashHtml = renderToStaticMarkup(
    React.createElement(DashboardCanvas, {
      initialDashboard: {
        dashboard_id: 'dash-usd-1',
        title: 'Global Sales',
        version: 1,
        active_version: 1,
        role: 'owner',
        source_ids: ['db1'],
        filters: [],
        display_currency: 'USD',
        currency_conversion: {
          source_currency: 'INR',
          target_currency: 'USD',
          rate: '0.012',
          effective_date: '2026-12-11',
          provider: 'frankfurter',
        },
        widgets: [
          {
            id: 'w_usd_kpi',
            widget_type: 'kpi',
            title: 'Total Sales Value',
            question: 'Total sales',
            layout: { x: 0, y: 0, w: 4, h: 2 },
            rows: [{ total_sale_value_sum: 509_093_437_100 }],
            display_rows: [{ total_sale_value_sum: 6_109_121_245.2 }],
            columns: ['total_sale_value_sum'],
            column_semantics: { total_sale_value_sum: { type: 'currency', currency: 'USD' } },
            currency_conversion: {
              target_currency: 'USD',
              conversions: {
                total_sale_value_sum: { source_currency: 'INR', target_currency: 'USD', rate: '0.012', timestamp: '2026-12-11', provider: 'frankfurter' },
              },
            },
            row_count: 1,
            status: 'ready',
          },
        ],
      },
    }),
  );
  assert.match(usdDashHtml, /data-testid="dashboard-currency-select"/);
  assert.doesNotMatch(usdDashHtml, /data-testid="dashboard-currency-rate-badge"/);
  assert.match(usdDashHtml, /\$6\.11 billion/);
  assert.match(usdDashHtml, /Original \(INR\): ₹50,909\.34 crore/);
  assert.doesNotMatch(usdDashHtml, />Export \(USD\)</);
  assert.match(usdDashHtml, /data-testid="dashboard-export-csv-action"/);
  assert.match(usdDashHtml, /Export as CSV/);
  assert.match(usdDashHtml, /currency=USD/);
  assert.match(usdDashHtml, /data-testid="dashboard-email-action"/);
  assert.match(usdDashHtml, /Email dashboard/);

  // Exact acceptance criteria rendering tests (Test A: €5.09 billion, Test B: £4.07 billion, stale INR label stripped)
  assert.equal(formatValue(5_090_934_000, { type: 'currency', currency: 'EUR' }, { surface: 'answer' }), '€5.09 billion');
  assert.equal(formatValue(4_072_747_200, { type: 'currency', currency: 'GBP' }, { surface: 'answer' }), '£4.07 billion');
  assert.equal(formatMetricLabel('total_sale_value_inr', { type: 'currency', currency: 'EUR' }, true), 'Total Sale Value');
  assert.equal(formatMetricLabel('Total Sales Value (EUR / GBP)', { type: 'currency', currency: 'EUR' }, true), 'Total Sales Value');
  const eurKpiHtml = renderToStaticMarkup(
    React.createElement(DashboardKpiWidget, {
      widget: {
        id: 'kpi_eur_exact',
        widget_type: 'kpi',
        title: 'Total Sales Value (EUR / GBP)',
        question: 'Total sales',
        layout: { x: 0, y: 0, w: 4, h: 2 },
        rows: [{ total_sale_value_inr: 509_093_400_000 }],
        display_rows: [{ total_sale_value_inr: 5_090_934_000 }],
        columns: ['total_sale_value_inr'],
        column_semantics: { total_sale_value_inr: { type: 'currency', currency: 'EUR' } },
        currency_conversion: {
          target_currency: 'EUR',
          conversions: {
            total_sale_value_inr: { source_currency: 'INR', target_currency: 'EUR', rate: '0.0100', timestamp: '2026-12-11', provider: 'frankfurter' },
          },
        },
        row_count: 1,
        status: 'ready',
      },
    }),
  );
  assert.match(eurKpiHtml, />€5\.09 billion</);
  assert.doesNotMatch(eurKpiHtml, /€509\.09 billion/);
});

test('instant filter bar has no Apply button, validates date ranges, and scopes affected widgets only', () => {
  const DashboardFilterBar = require('../src/components/dashboard/DashboardFilterBar.tsx').default;
  const html = renderToStaticMarkup(
    React.createElement(DashboardFilterBar, {
      filters: [
        { id: 'f_proj', label: 'Project', table: 'projects', column: 'project_name', filter_type: 'category', options: ['Project A', 'Project B'], value: 'Project A' },
        { id: 'f_date', label: 'Booking Date', table: 'bookings', column: 'booking_date', filter_type: 'date_range', value: { from: '2026-01-01', to: '2026-03-31' } },
      ],
      refreshing: false,
      onFilterChange: () => {},
    }),
  );
  // Zero Apply button!
  assert.doesNotMatch(html, />Apply<\/button>/);
  // Applied filter chips and Reset all button render immediately
  assert.match(html, /Project: Project A/);
  assert.match(html, /Booking Date: 2026-01-01 → 2026-03-31/);
  assert.match(html, /Reset all/);

  // Date range validation
  assert.equal(isValidDateRange({ from: '2026-01-01', to: '2026-03-31' }), true);
  assert.equal(isValidDateRange({ from: '2026-05-01', to: '2026-01-01' }), false);
  assert.equal(isValidDateRange({ from: '2026-01-01' }), true);

  // Dependency-scoped affected widgets: changing f_proj only marks bookings widgets, NOT support widget!
  const affected = affectedWidgetsForFilters(
    [
      { id: 'w_sales', affected_filter_ids: ['f_proj', 'f_date'] },
      { id: 'w_tickets', affected_filter_ids: ['f_prio'] },
    ],
    ['f_proj'],
  );
  assert.deepEqual(affected, ['w_sales']);
});

test('DashboardEmailModal renders email composition form with PDF attachment preview and handles missing SMTP', () => {
  const DashboardEmailModal = require('../src/components/dashboard/DashboardEmailModal.tsx').default;

  const missingSmtpHtml = renderToStaticMarkup(
    React.createElement(DashboardEmailModal, {
      dashboardId: 'dash-1',
      dashboardTitle: 'Executive Sales',
      displayCurrency: 'USD',
      isConverted: true,
      filters: [{ id: 'f1', label: 'Region', table: 'sales', column: 'region', filter_type: 'category', value: 'West' }],
      initialAccounts: [],
      onClose: () => {},
    }),
  );
  assert.match(missingSmtpHtml, /data-testid="dashboard-email-no-smtp"/);
  assert.match(missingSmtpHtml, /No email account configured/);

  const formHtml = renderToStaticMarkup(
    React.createElement(DashboardEmailModal, {
      dashboardId: 'dash-1',
      dashboardTitle: 'Executive Sales',
      displayCurrency: 'USD',
      isConverted: true,
      filters: [{ id: 'f1', label: 'Region', table: 'sales', column: 'region', filter_type: 'category', value: 'West' }],
      initialAccounts: [{ id: 7, email: 'reports@atlas.ai', smtp_host: 'smtp.atlas.ai', smtp_port: 587, is_default: true }],
      onClose: () => {},
    }),
  );
  assert.match(formHtml, /data-testid="dashboard-email-modal"/);
  assert.match(formHtml, /reports@atlas\.ai/);
  assert.match(formHtml, /Atlas Dashboard: Executive Sales \(USD\)/);
  assert.match(formHtml, /atlas-Executive_Sales-usd\.pdf/);
  assert.match(formHtml, /1 active filter/);
  assert.match(formHtml, /data-testid="dashboard-email-submit"/);
});
