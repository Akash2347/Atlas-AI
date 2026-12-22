import { Suspense, lazy, memo, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Code2,
  Columns3,
  Download,
  GripVertical,
  LoaderCircle,
  Maximize2,
  MessageSquare,
  Minimize2,
  RefreshCw,
  Settings2,
  SlidersHorizontal,
  Trash2,
  X,
} from 'lucide-react';
import type { DashboardAnomaly, DashboardWidget } from '../../lib/api';
import { DASHBOARD_TOKENS } from '../../lib/dashboardTokens';
import { sanitizeErrorMessage } from '../../lib/errorSanitizer';
import { compatibleCharts, type ChartType } from '../../lib/chartContract';
import { prepareChartData } from '../../lib/chartData';
import { downloadCsv, human } from '../../lib/utils';
import { ChartErrorBoundary } from '../ResultView';
import DashboardKpiWidget from './DashboardKpiWidget';
import DashboardTableWidget from './DashboardTableWidget';
import { validateWidgetSpec } from './widgetRegistry';

const LazyResponsiveChart = lazy(() => import('../ChartRenderer'));

type Props = {
  widget: DashboardWidget;
  canEdit: boolean;
  refreshing: boolean;
  canMovePrev: boolean;
  canMoveNext: boolean;
  inKpiStrip?: boolean;
  highlighted?: boolean;
  collapsing?: boolean;
  anomalies?: DashboardAnomaly[];
  onAskAboutWidget?: (widget: DashboardWidget, prompt?: string) => void;
  onRefresh: () => void;
  onRemove: () => void;
  onChartTypeChange: (chartType: ChartType) => void;
  onResize: (nextWidth: number) => void;
  onMove: (direction: -1 | 1) => void;
  onUpdateConfig: (updates: { title: string; widget_type: DashboardWidget['widget_type'] }) => void;
  onDrilldown: (column: string, value: unknown) => void;
  onDragStart: () => void;
  onDragOver: (e: React.DragEvent) => void;
  onDrop: () => void;
};

const WIDTH_STEPS = [4, 6, 8, 12];

export function resolveEffectiveWidgetType(widget: DashboardWidget): 'kpi' | 'chart' | 'table' {
  const rows = widget.display_rows ?? widget.rows ?? [];
  const columns = widget.columns?.length ? widget.columns : rows[0] ? Object.keys(rows[0]) : [];
  if (!rows.length) return widget.widget_type;
  const nums = columns.filter(c => rows.some(r => typeof r[c] === 'number' && Number.isFinite(r[c] as number)));
  const dims = columns.filter(c => !nums.includes(c));

  // Hard BI invariant: never render a single-row scalar aggregate as a chart.
  if (rows.length === 1 && nums.length > 0) return 'kpi';
  if (widget.widget_type === 'kpi' && rows.length === 1) return 'kpi';
  if (widget.widget_type === 'table') return 'table';
  if (!nums.length) return 'table';
  if (!dims.length && (nums.length < 2 || rows.length < 3)) return 'table';
  return 'chart';
}

function colSpanClass(w: number): string {
  if (w <= 4) return 'col-span-12 md:col-span-6 xl:col-span-4';
  if (w <= 6) return 'col-span-12 lg:col-span-6';
  if (w <= 8) return 'col-span-12 lg:col-span-8';
  return 'col-span-12';
}

function readableTitle(title: string, targetCurrency?: string): string {
  // Convert raw SQL-alias-like titles (e.g. total_sales_value) into human-readable labels,
  // and strip contradictory source-currency tags when displayed in a converted target currency.
  const base = /^[a-z0-9]+(?:_[a-z0-9]+)+$/i.test(title.trim()) ? human(title) : title;
  if (!targetCurrency) return base;
  const cleaned = base.replace(/\s*\((?:INR|USD|EUR|GBP|AED|JPY|CAD|AUD|SGD|CHF)(?:\s*[/,&]\s*(?:INR|USD|EUR|GBP|AED|JPY|CAD|AUD|SGD|CHF))*\)\s*$/i, '').trim();
  return cleaned || base;
}

function WidgetCard({
  widget,
  canEdit,
  refreshing,
  canMovePrev,
  canMoveNext,
  inKpiStrip = false,
  highlighted = false,
  collapsing = false,
  anomalies = [],
  onAskAboutWidget,
  onRefresh,
  onRemove,
  onChartTypeChange,
  onResize,
  onMove,
  onUpdateConfig,
  onDrilldown,
  onDragStart,
  onDragOver,
  onDrop,
}: Props) {
  const [showSql, setShowSql] = useState(false);
  const [showConfig, setShowConfig] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [draftTitle, setDraftTitle] = useState(widget.title);
  const [draftType, setDraftType] = useState<DashboardWidget['widget_type']>(widget.widget_type);

  const rows = widget.display_rows ?? widget.rows ?? [];
  const columns = widget.columns?.length ? widget.columns : rows[0] ? Object.keys(rows[0]) : [];
  const effectiveType = resolveEffectiveWidgetType(widget);
  const activeWidgetCurrency = Object.values(widget.column_semantics ?? {}).find(s => s?.type === 'currency' && s.currency)?.currency;
  const displayTitle = readableTitle(widget.title, activeWidgetCurrency);

  const { numericCols, categoryCols, allowedCharts, activeChartType, activeCategory, activeSeries, chartData, hasValidChart } = useMemo(() => {
    const nums = columns.filter(c => rows.some(r => typeof r[c] === 'number' && Number.isFinite(r[c] as number)));
    const cats = columns.filter(c => !nums.includes(c));
    const compat = compatibleCharts(nums, cats);
    const vizType = widget.visualization?.chart_type;
    const validType = vizType && compat.some(c => c.type === vizType) ? vizType : (compat[0]?.type ?? 'bar');
    const candidateCat = widget.visualization?.category_field || widget.visualization?.x_axis || cats[0] || '';
    const ser =
      widget.visualization?.series?.length && widget.visualization.series.every(s => nums.includes(s))
        ? widget.visualization.series
        : nums.slice(0, validType === 'scatter' ? 2 : 1);
    const isScatter = validType === 'scatter' && ser.length >= 2 && ser[0] !== ser[1];
    // Never allow X-axis to duplicate the plotted aggregate column.
    const cat = isScatter ? ser[0] : (candidateCat && !ser.includes(candidateCat) ? candidateCat : cats[0] || '');
    const prepared = prepareChartData(rows as Record<string, any>[], ser);
    const validChart = rows.length >= 2 && prepared.length >= 2 && ser.length >= 1 && (isScatter || (Boolean(cat) && cat !== ser[0]));
    return {
      numericCols: nums,
      categoryCols: cats,
      allowedCharts: compat,
      activeChartType: validType,
      activeCategory: cat,
      activeSeries: ser,
      chartData: prepared,
      hasValidChart: validChart,
    };
  }, [columns, rows, widget.visualization]);

  const currentWidth = widget.layout?.w ?? (effectiveType === 'table' ? 12 : 6);
  const drillDimension = widget.drilldown?.enabled
    ? widget.drilldown.dimension || activeCategory || categoryCols[0] || null
    : null;
  const drillValues = useMemo(() => {
    if (!drillDimension || !rows.length || effectiveType !== 'chart') return [];
    const seen = new Set<string>();
    const out: unknown[] = [];
    for (const r of rows) {
      const v = r[drillDimension];
      if (v === null || v === undefined || v === '') continue;
      const key = String(v);
      if (!seen.has(key)) {
        seen.add(key);
        out.push(v);
      }
      if (out.length >= 5) break;
    }
    return out;
  }, [drillDimension, rows, effectiveType]);

  function cycleWidth() {
    const idx = WIDTH_STEPS.indexOf(currentWidth);
    onResize(WIDTH_STEPS[(idx + 1) % WIDTH_STEPS.length]);
  }

  function handleExport() {
    if (widget.result_id) {
      window.open(`/api/results/${encodeURIComponent(widget.result_id)}/export`, '_blank', 'noopener');
      return;
    }
    downloadCsv(
      { rows, columns, row_count: rows.length, truncated: false },
      `${widget.title.toLowerCase().replace(/[^a-z0-9]+/g, '_') || 'widget'}.csv`,
    );
  }

  function saveConfig() {
    onUpdateConfig({ title: draftTitle.trim() || widget.title, widget_type: draftType });
    setShowConfig(false);
  }

  const specCheck = validateWidgetSpec(widget);

  function renderBody(chartHeightClass: string) {
    if (!specCheck.valid) {
      return (
        <div className="flex h-24 items-center justify-center rounded-lg border border-dashed border-[#D4CCBC] text-xs text-[#3E4A63] dark:border-[#2C3038] dark:text-[#C5C9D0]">
          Widget configuration could not be validated.
        </div>
      );
    }
    const hasExistingData = rows.length > 0;
    if (refreshing && !hasExistingData) {
      return (
        <div className="flex h-28 flex-col items-center justify-center gap-2 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
          <LoaderCircle size={18} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
          <span>Loading widget...</span>
        </div>
      );
    }
    if (widget.status === 'error' || widget.status === 'unavailable') {
      return (
        <div className="flex flex-col items-start gap-2 rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] p-3 text-xs text-[#943939] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777]">
          <div className="flex items-center gap-1.5 font-semibold">
            <AlertTriangle size={14} />
            <span>{widget.status === 'unavailable' ? 'Data source unavailable' : 'Widget could not load'}</span>
          </div>
          <p className="text-[11px] leading-4 opacity-90">
            {widget.error
              ? sanitizeErrorMessage(widget.error, 'dashboard')
              : 'This visualization could not be generated right now.'}
          </p>
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1 rounded-md border border-[#E8B0B0] bg-white px-2 py-1 text-[11px] font-semibold text-[#A84141] hover:bg-[#F9DFDF] dark:border-[#D97777]/40 dark:bg-[#1C1E22] dark:text-[#D97777]"
          >
            <RefreshCw size={11} />
            Retry widget
          </button>
        </div>
      );
    }
    if (widget.status === 'stale' || widget.snapshot_expired) {
      return (
        <div className="flex h-24 flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-[#B8AF9D] p-3 text-center text-xs text-[#3E4A63] dark:border-[#3C424D] dark:text-[#C5C9D0]">
          <span>Cached snapshot expired.</span>
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1 rounded-md bg-[#14213D] px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-[#1E3159]"
          >
            <RefreshCw size={11} />
            Refresh data
          </button>
        </div>
      );
    }
    if (rows.length === 0) {
      return (
        <div className="flex h-24 items-center justify-center rounded-lg border border-dashed border-[#D4CCBC] text-xs text-[#3E4A63] dark:border-[#2C3038] dark:text-[#C5C9D0]">
          No matching records for the current filters.
        </div>
      );
    }
    if (effectiveType === 'kpi') {
      return <DashboardKpiWidget widget={widget} highlighted={highlighted} />;
    }
    if (effectiveType === 'table' || !hasValidChart || !numericCols.length) {
      return <DashboardTableWidget widget={widget} onDrilldown={onDrilldown} />;
    }
    return (
      <div className="flex flex-col gap-2">
        <div className={`${chartHeightClass} w-full min-w-0`}>
          <ChartErrorBoundary key={activeChartType}>
            <Suspense
              fallback={
                <div className="flex h-full w-full items-center justify-center gap-2 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  <LoaderCircle size={16} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
                  <span>Loading chart…</span>
                </div>
              }
            >
              <LazyResponsiveChart
                type={activeChartType}
                rows={chartData}
                category={activeCategory}
                series={activeSeries}
                semantics={widget.column_semantics ?? {}}
              />
            </Suspense>
          </ChartErrorBoundary>
        </div>
        {drillDimension && drillValues.length > 0 && (
          <div className="flex flex-wrap items-center gap-1 border-t border-[#D4CCBC] pt-2 text-[11px] dark:border-[#2C3038]">
            <span className="text-[#3E4A63] dark:text-[#C5C9D0]">Drill down ({human(drillDimension)}):</span>
            {drillValues.map(v => (
              <button
                key={String(v)}
                type="button"
                onClick={() => onDrilldown(drillDimension, v)}
                title={`Drill down into ${String(v)}`}
                className="rounded-full border border-[#C7D4FA] bg-[#D9E2FF] px-2 py-0.5 font-medium text-[#14213D] transition-colors hover:bg-[#14213D] hover:text-white dark:border-[#EEC067]/30 dark:bg-[#EEC067]/15 dark:text-[#EEC067] dark:hover:bg-[#EEC067] dark:hover:text-white"
              >
                {String(v).slice(0, 24)}
              </button>
            ))}
          </div>
        )}
      </div>
    );
  }

  const hasAnomaly = anomalies.length > 0;
  const baseCard = hasAnomaly
    ? DASHBOARD_TOKENS.cardAttention
    : highlighted
      ? DASHBOARD_TOKENS.cardHighlighted
      : DASHBOARD_TOKENS.card;
  const cardClass = `${inKpiStrip ? baseCard : `${colSpanClass(currentWidth)} ${baseCard}`}${
    collapsing ? ' pointer-events-none scale-[0.97] opacity-0 transition-all duration-200 ease-out' : ''
  }`;

  return (
    <>
      <div
        draggable={canEdit}
        onDragStart={onDragStart}
        onDragOver={onDragOver}
        onDrop={onDrop}
        data-testid={`dashboard-widget-${widget.id}`}
        data-widget-type={effectiveType}
        className={cardClass}
      >
        {inKpiStrip && (
          <div className="pointer-events-none absolute inset-x-0 top-0 h-0.5 rounded-t-xl bg-[#14213D] dark:bg-[#EEC067]" />
        )}

        {/* Header */}
        <div className="mb-2.5 flex min-w-0 flex-wrap items-start justify-between gap-2">
          <div className="flex min-w-[120px] flex-1 items-start gap-1.5">
            {canEdit && (
              <span
                className="mt-0.5 shrink-0 cursor-grab text-[#6E778C] hover:text-[#3E4A63] dark:hover:text-[#C5C9D0]"
                title="Drag to reorder widget"
              >
                <GripVertical size={14} />
              </span>
            )}
            <div className="min-w-0 flex-1">
              <h4
                className={
                  inKpiStrip
                    ? 'truncate text-xs font-medium text-[#3E4A63] dark:text-[#C5C9D0]'
                    : 'truncate text-[13px] font-semibold text-[#14213D] dark:text-[#FAF7F2]'
                }
                title={displayTitle}
              >
                {displayTitle}
              </h4>
              {anomalies.length > 0 && (
                <button
                  type="button"
                  onClick={() =>
                    onAskAboutWidget?.(
                      widget,
                      `Investigate the anomaly for ${anomalies[0].dimension_label} on ${anomalies[0].metric} in ${widget.title}`,
                    )
                  }
                  title={anomalies[0].summary}
                  data-testid={`widget-anomaly-badge-${widget.id}`}
                  className="mt-0.5 inline-flex items-center gap-1 rounded border border-[#EAD5A7] bg-[#FDF6E7] px-1.5 py-0.5 font-mono text-[10px] font-medium text-[#8E6420] hover:bg-[#F9EBCC] dark:border-[#5C4924] dark:bg-[#292113] dark:text-[#F2C97D] dark:hover:bg-[#382C18]"
                >
                  <AlertTriangle size={10} />
                  {anomalies.length} anomal{anomalies.length === 1 ? 'y' : 'ies'}
                </button>
              )}
              {widget.description && !inKpiStrip && (
                <p className="mt-0.5 line-clamp-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  {widget.description}
                </p>
              )}
            </div>
          </div>

          {/* Widget Toolbar */}
          <div className="flex max-w-full flex-wrap items-center justify-end gap-0.5">
            {refreshing && rows.length > 0 && (
              <span
                data-testid={`widget-updating-${widget.id}`}
                className="mr-1 inline-flex items-center gap-1 rounded-full bg-[#D9E2FF] px-1.5 py-0.5 text-[10px] font-medium text-[#14213D] dark:bg-[#EEC067]/15 dark:text-[#EEC067]"
              >
                <LoaderCircle size={10} className="animate-spin" />
                Updating
              </span>
            )}
            {onAskAboutWidget && (
              <button
                type="button"
                onClick={() => onAskAboutWidget(widget, `Explain ${widget.title} and highlight key drivers.`)}
                title="Ask Atlas about this widget"
                data-testid={`widget-ask-atlas-${widget.id}`}
                className="rounded p-1 text-[#3E4A63] transition-colors hover:bg-[#D9E2FF] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#262A32] dark:hover:text-[#EEC067]"
              >
                <MessageSquare size={12} />
              </button>
            )}
            {effectiveType === 'chart' && hasValidChart && allowedCharts.length > 1 && canEdit && (
              <select
                aria-label={`Chart type for ${displayTitle}`}
                title="Switch chart type"
                value={activeChartType}
                onChange={e => onChartTypeChange(e.target.value as ChartType)}
                className="mr-0.5 max-w-[145px] truncate rounded-md border border-[#D4CCBC] bg-[#FCF9F4] px-1.5 py-0.5 text-[11px] text-[#3B4D48] focus:border-[#14213D] focus:outline-none dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0]"
              >
                {allowedCharts.map(c => (
                  <option key={c.type} value={c.type}>
                    {c.label}
                  </option>
                ))}
              </select>
            )}
            {canEdit && canMovePrev && (
              <button
                type="button"
                onClick={() => onMove(-1)}
                title="Move widget left/up"
                aria-label="Move widget left or up"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <ArrowLeft size={12} />
              </button>
            )}
            {canEdit && canMoveNext && (
              <button
                type="button"
                onClick={() => onMove(1)}
                title="Move widget right/down"
                aria-label="Move widget right or down"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <ArrowRight size={12} />
              </button>
            )}
            {canEdit && !inKpiStrip && (
              <button
                type="button"
                onClick={cycleWidth}
                title={`Resize width (currently ${currentWidth}/12 columns)`}
                aria-label="Resize widget width"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <Columns3 size={12} />
              </button>
            )}
            {!inKpiStrip && (
              <button
                type="button"
                onClick={() => setExpanded(true)}
                title="Fullscreen widget view"
                aria-label="Open widget fullscreen"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <Maximize2 size={12} />
              </button>
            )}
            {canEdit && (
              <button
                type="button"
                onClick={() => {
                  setDraftTitle(displayTitle);
                  setDraftType(effectiveType);
                  setShowConfig(v => !v);
                }}
                title="Configure widget"
                aria-label="Configure widget"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <Settings2 size={12} />
              </button>
            )}
            <button
              type="button"
              onClick={onRefresh}
              disabled={refreshing}
              title="Refresh widget"
              aria-label="Refresh widget"
              className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] disabled:opacity-40 dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
            >
              <RefreshCw size={12} className={refreshing ? 'animate-spin' : ''} />
            </button>
            {widget.executable_sql && (
              <button
                type="button"
                onClick={() => setShowSql(v => !v)}
                title="View verified SQL"
                aria-label="Toggle verified SQL"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <Code2 size={12} />
              </button>
            )}
            {rows.length > 0 && !inKpiStrip && (
              <button
                type="button"
                onClick={handleExport}
                title="Export widget CSV"
                aria-label="Export widget CSV"
                className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
              >
                <Download size={12} />
              </button>
            )}
            {canEdit && (
              <button
                type="button"
                onClick={onRemove}
                title="Remove widget"
                aria-label="Remove widget"
                className="rounded p-1 text-[#6E778C] hover:bg-[#FDEEEE] hover:text-[#C45151] dark:hover:bg-[#D97777]/15 dark:hover:text-[#D97777]"
              >
                <Trash2 size={12} />
              </button>
            )}
          </div>
        </div>

        {/* Inline Config Editor */}
        {showConfig && canEdit && (
          <div className="mb-3 rounded-lg border border-[#B6C6F2] bg-[#D9E2FF]/60 p-2.5 text-xs dark:border-[#EEC067]/35 dark:bg-[#1C1E22]">
            <div className="mb-2 flex items-center justify-between font-semibold text-[#1E3159] dark:text-[#EEC067]">
              <span className="inline-flex items-center gap-1">
                <SlidersHorizontal size={12} />
                Widget settings
              </span>
              <button type="button" onClick={() => setShowConfig(false)} aria-label="Close settings">
                <X size={12} />
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <input
                type="text"
                value={draftTitle}
                onChange={e => setDraftTitle(e.target.value)}
                placeholder="Widget title"
                className="w-full min-w-0 rounded border border-[#B8AF9D] bg-white px-2 py-1 text-xs dark:border-[#3C424D] dark:bg-[#0E0F11] dark:text-[#FAF7F2]"
              />
              <select
                value={draftType}
                onChange={e => setDraftType(e.target.value as DashboardWidget['widget_type'])}
                className="w-full min-w-0 rounded border border-[#B8AF9D] bg-white px-2 py-1 text-xs dark:border-[#3C424D] dark:bg-[#0E0F11] dark:text-[#FAF7F2]"
              >
                <option value="kpi">KPI Card</option>
                {rows.length >= 2 && <option value="chart">Chart</option>}
                <option value="table">Table</option>
              </select>
            </div>
            <div className="mt-2 flex justify-end gap-1.5">
              <button
                type="button"
                onClick={() => setShowConfig(false)}
                className="rounded px-2 py-1 text-[11px] text-[#3E4A63] hover:bg-white/60"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={saveConfig}
                className="rounded bg-[#14213D] px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-[#1E3159]"
              >
                Save
              </button>
            </div>
          </div>
        )}

        <div className={`flex-1 transition-opacity duration-150 ${refreshing && rows.length > 0 ? 'opacity-65' : 'opacity-100'}`}>
          {renderBody('h-[270px]')}
        </div>

        {showSql && widget.executable_sql && (
          <pre className="mt-3 max-h-40 overflow-auto rounded-lg border border-[#D4CCBC] bg-[#14213D] p-2.5 text-[11px] text-[#D4CCBC] dark:border-[#2C3038]">
            {widget.executable_sql}
          </pre>
        )}
      </div>

      {/* Per-Widget Fullscreen Modal */}
      {expanded && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-xs">
          <div className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-[#D4CCBC] bg-white shadow-2xl dark:border-[#2C3038] dark:bg-[#141619]">
            <div className="flex items-center justify-between border-b border-[#D4CCBC] px-5 py-3.5 dark:border-[#2C3038]">
              <div>
                <h3 className="text-sm font-bold text-[#14213D] dark:text-[#FAF7F2]">{displayTitle}</h3>
                {widget.description && (
                  <p className="text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{widget.description}</p>
                )}
              </div>
              <div className="flex items-center gap-2">
                {rows.length > 0 && (
                  <button
                    type="button"
                    onClick={handleExport}
                    className="inline-flex items-center gap-1 rounded-lg border border-[#D4CCBC] px-2.5 py-1 text-xs font-medium text-[#3B4D48] hover:bg-[#FCF9F4] dark:border-[#2C3038] dark:text-[#C5C9D0]"
                  >
                    <Download size={12} />
                    Export CSV
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setExpanded(false)}
                  title="Exit fullscreen"
                  aria-label="Exit widget fullscreen"
                  className="rounded-lg border border-[#D4CCBC] p-1.5 text-[#3E4A63] hover:bg-[#F6F2EA] dark:border-[#2C3038] dark:text-[#C5C9D0]"
                >
                  <Minimize2 size={14} />
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto p-5">{renderBody('h-[460px]')}</div>
          </div>
        </div>
      )}
    </>
  );
}

export default memo(WidgetCard);
