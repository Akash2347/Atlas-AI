import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Download,
  LayoutDashboard,
  LoaderCircle,
  Maximize2,
  Minimize2,
  Plus,
  RefreshCw,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  api,
  type DashboardData,
  type DashboardDrilldownResult,
  type DashboardFilter,
  type DashboardWidget,
} from '../../lib/api';
import type { ChartType } from '../../lib/chartContract';
import { downloadCsv, human } from '../../lib/utils';
import { formatExactValue, formatValue, inferSemantic } from '../../utils/format_number';
import AddWidgetModal from './AddWidgetModal';
import DashboardFilterBar from './DashboardFilterBar';
import WidgetCard, { resolveEffectiveWidgetType } from './WidgetCard';

type Props = {
  initialDashboard: DashboardData;
};

function filterFingerprint(list: DashboardFilter[]): string {
  const norm = list
    .map(f => {
      const v = f.value;
      const canon = Array.isArray(v) ? [...v].sort() : v && typeof v === 'object' ? { from: v.from || null, to: v.to || null } : v || null;
      return [f.id, canon];
    })
    .sort((a, b) => String(a[0]).localeCompare(String(b[0])));
  return JSON.stringify(norm);
}

export function affectedWidgetsForFilters(widgets: DashboardWidget[], changedIds: string[]): string[] {
  if (!changedIds.length) return [];
  const changed = new Set(changedIds);
  return widgets
    .filter(w => {
      const deps = w.affected_filter_ids;
      // If dependency metadata is present, refresh ONLY widgets affected by changed filters.
      if (Array.isArray(deps) && deps.length > 0) {
        return deps.some(id => changed.has(id));
      }
      // If backend explicitly marked [] (depends on zero filters), skip unless it's unknown (undefined).
      if (Array.isArray(deps) && deps.length === 0) return false;
      return true;
    })
    .map(w => w.id);
}

export default function DashboardCanvas({ initialDashboard }: Props) {
  const [dashboard, setDashboard] = useState<DashboardData>(initialDashboard);
  const [filters, setFilters] = useState<DashboardFilter[]>(initialDashboard.filters ?? []);
  const [refreshingAll, setRefreshingAll] = useState(false);
  const [refreshingWidgets, setRefreshingWidgets] = useState<Record<string, boolean>>({});
  const [addingWidget, setAddingWidget] = useState(false);
  const [showAddModal, setShowAddModal] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [draggedWidgetId, setDraggedWidgetId] = useState<string | null>(null);
  const [switchingCurrency, setSwitchingCurrency] = useState(false);
  const [drilldown, setDrilldown] = useState<DashboardDrilldownResult | null>(null);
  const [drillLoading, setDrillLoading] = useState(false);

  const filterSeqRef = useRef(0);
  const filterAbortRef = useRef<AbortController | null>(null);
  const filterTimerRef = useRef<number | null>(null);
  const pendingChangedIdsRef = useRef<Set<string>>(new Set());
  const lastAppliedFingerprintRef = useRef<string>(filterFingerprint(initialDashboard.filters ?? []));

  useEffect(() => {
    setDashboard(initialDashboard);
    setFilters(initialDashboard.filters ?? []);
    lastAppliedFingerprintRef.current = filterFingerprint(initialDashboard.filters ?? []);
  }, [initialDashboard]);

  useEffect(
    () => () => {
      if (filterTimerRef.current !== null) window.clearTimeout(filterTimerRef.current);
      filterAbortRef.current?.abort();
    },
    [],
  );

  const canEdit = dashboard.role === 'owner' || dashboard.role === 'editor';
  const failedCount = dashboard.widgets.filter(w => w.status === 'error' || w.status === 'unavailable').length;
  const anyWidgetRefreshing = refreshingAll || Object.values(refreshingWidgets).some(Boolean);
  const hasMonetaryWidgets = dashboard.widgets.some(w =>
    Object.values(w.column_semantics ?? {}).some(s => s?.type === 'currency')
    || (w.columns ?? []).some(c => inferSemantic(c, w.column_semantics?.[c]).type === 'currency'),
  );
  const activeCurrency = dashboard.display_currency || 'INR';
  const activeRateMeta = dashboard.currency_conversion;
  const isConverted = Boolean(activeRateMeta?.provider && activeRateMeta.provider !== 'identity' && activeRateMeta.rate);

  async function handleCurrencyChange(nextCurrency: string) {
    if (!nextCurrency || nextCurrency === activeCurrency) return;
    setSwitchingCurrency(true);
    try {
      const updated = await api.patchDashboard(dashboard.dashboard_id, {
        display_currency: nextCurrency,
        change_summary: `Display currency changed to ${nextCurrency}`,
      });
      setDashboard(updated);
      const lim = updated.currency_conversion?.limitations?.[0];
      if (lim) {
        toast.warning(lim);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not switch currency.');
    } finally {
      setSwitchingCurrency(false);
    }
  }

  async function persistWidgets(nextWidgets: DashboardWidget[], changeSummary: string) {
    const prev = dashboard;
    setDashboard(d => ({ ...d, widgets: nextWidgets }));
    try {
      const saved = await api.patchDashboard(dashboard.dashboard_id, {
        widgets: nextWidgets.map(w => ({
          id: w.id,
          title: w.title,
          description: w.description,
          widget_type: w.widget_type,
          visualization: w.visualization,
          config: w.config,
          layout: w.layout,
        })),
        change_summary: changeSummary,
      });
      setDashboard(saved);
    } catch (err) {
      setDashboard(prev);
      toast.error(err instanceof Error ? err.message : 'Could not save dashboard changes.');
    }
  }

  async function executeLiveFilterRefresh(nextFilters: DashboardFilter[], changedIds: string[]) {
    const fp = filterFingerprint(nextFilters);
    if (fp === lastAppliedFingerprintRef.current) return;

    const affectedIds = affectedWidgetsForFilters(dashboard.widgets, changedIds);
    // Cancel any obsolete in-flight filter request immediately.
    filterAbortRef.current?.abort();
    const controller = new AbortController();
    filterAbortRef.current = controller;
    const seq = ++filterSeqRef.current;

    if (affectedIds.length > 0) {
      const nextBusy: Record<string, boolean> = {};
      for (const wid of affectedIds) nextBusy[wid] = true;
      setRefreshingWidgets(nextBusy);
    }

    try {
      const updated = await api.refreshDashboard(
        dashboard.dashboard_id,
        {
          filters: nextFilters,
          changed_filter_ids: changedIds,
          bypass_cache: false,
          request_version: seq,
        },
        controller.signal,
      );
      // Ignore stale responses so an older request can NEVER overwrite newer filter results.
      if (seq !== filterSeqRef.current || controller.signal.aborted || updated.stale) return;
      lastAppliedFingerprintRef.current = fp;
      setDashboard(prev => {
        if (!updated.widgets?.length) return prev;
        const incomingById = new Map(updated.widgets.map(w => [w.id, w]));
        return {
          ...prev,
          ...updated,
          filters: nextFilters,
          widgets: prev.widgets.map(w => incomingById.get(w.id) ?? w),
        };
      });
    } catch (err) {
      if (controller.signal.aborted || (err instanceof Error && err.name === 'AbortError')) return;
      if (seq !== filterSeqRef.current) return;
      toast.error(err instanceof Error ? err.message : 'Could not update filtered widgets.');
    } finally {
      if (seq === filterSeqRef.current) {
        setRefreshingWidgets({});
      }
    }
  }

  function handleLiveFilterChange(
    nextFilters: DashboardFilter[],
    changedIds: string[],
    options?: { immediate?: boolean },
  ) {
    // 1. Update visual filter state & applied chips immediately.
    setFilters(nextFilters);
    if (!changedIds.length) return;
    for (const cid of changedIds) pendingChangedIdsRef.current.add(cid);

    if (filterTimerRef.current !== null) {
      window.clearTimeout(filterTimerRef.current);
      filterTimerRef.current = null;
    }
    const flush = () => {
      const batched = Array.from(pendingChangedIdsRef.current);
      pendingChangedIdsRef.current.clear();
      void executeLiveFilterRefresh(nextFilters, batched);
    };

    if (options?.immediate) {
      flush();
    } else {
      // Short 180ms batching debounce combines rapid multi-select/date interactions cleanly.
      filterTimerRef.current = window.setTimeout(flush, 180);
    }
  }

  async function handleRefreshAll() {
    filterAbortRef.current?.abort();
    const seq = ++filterSeqRef.current;
    setRefreshingAll(true);
    try {
      const updated = await api.refreshDashboard(dashboard.dashboard_id, {
        filters,
        bypass_cache: true,
        request_version: seq,
      });
      if (seq !== filterSeqRef.current || updated.stale) return;
      setDashboard(updated);
      setFilters(updated.filters ?? filters);
      lastAppliedFingerprintRef.current = filterFingerprint(updated.filters ?? filters);
      toast.success('Dashboard refreshed');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not refresh dashboard.');
    } finally {
      if (seq === filterSeqRef.current) setRefreshingAll(false);
    }
  }

  async function handleRefreshWidget(widgetId: string) {
    setRefreshingWidgets(s => ({ ...s, [widgetId]: true }));
    try {
      const updated = await api.refreshDashboard(dashboard.dashboard_id, {
        widget_id: widgetId,
        filters,
        bypass_cache: true,
      });
      if (updated.stale) return;
      setDashboard(updated);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not refresh widget.');
    } finally {
      setRefreshingWidgets(s => ({ ...s, [widgetId]: false }));
    }
  }

  async function handleAddWidget(payload: { question: string; widget_type?: 'kpi' | 'chart' | 'table'; preferred_chart_type?: string }) {
    setAddingWidget(true);
    try {
      const updated = await api.addDashboardWidget(dashboard.dashboard_id, payload);
      setDashboard(updated);
      setShowAddModal(false);
      toast.success('Widget added to dashboard');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not add widget.');
    } finally {
      setAddingWidget(false);
    }
  }

  function handleRemoveWidget(widgetId: string) {
    if (dashboard.widgets.length <= 1) {
      toast.error('A dashboard must have at least one widget.');
      return;
    }
    const next = dashboard.widgets.filter(w => w.id !== widgetId);
    void persistWidgets(next, `Removed widget ${widgetId}`);
  }

  function handleChartTypeChange(widgetId: string, chartType: ChartType) {
    const next = dashboard.widgets.map(w =>
      w.id === widgetId
        ? {
            ...w,
            visualization: { ...(w.visualization ?? { recommended: true }), recommended: true, chart_type: chartType },
          }
        : w,
    );
    void persistWidgets(next, `Changed chart type of ${widgetId} to ${chartType}`);
  }

  function handleResizeWidget(widgetId: string, nextW: number) {
    const next = dashboard.widgets.map(w =>
      w.id === widgetId ? { ...w, layout: { ...(w.layout ?? { x: 0, y: 0, w: 6, h: 4 }), w: nextW } } : w,
    );
    void persistWidgets(next, `Resized widget ${widgetId}`);
  }

  function handleMoveWidget(index: number, direction: -1 | 1) {
    const targetIdx = index + direction;
    if (targetIdx < 0 || targetIdx >= dashboard.widgets.length) return;
    const next = [...dashboard.widgets];
    const [moved] = next.splice(index, 1);
    next.splice(targetIdx, 0, moved);
    void persistWidgets(next, `Reordered widget ${moved.title}`);
  }

  function handleDropWidget(targetId: string) {
    if (!draggedWidgetId || draggedWidgetId === targetId) {
      setDraggedWidgetId(null);
      return;
    }
    const fromIdx = dashboard.widgets.findIndex(w => w.id === draggedWidgetId);
    const toIdx = dashboard.widgets.findIndex(w => w.id === targetId);
    setDraggedWidgetId(null);
    if (fromIdx < 0 || toIdx < 0) return;
    const next = [...dashboard.widgets];
    const [moved] = next.splice(fromIdx, 1);
    next.splice(toIdx, 0, moved);
    void persistWidgets(next, `Repositioned widget ${moved.title}`);
  }

  function handleUpdateWidgetConfig(widgetId: string, updates: { title: string; widget_type: DashboardWidget['widget_type'] }) {
    const next = dashboard.widgets.map(w =>
      w.id === widgetId ? { ...w, title: updates.title, widget_type: updates.widget_type } : w,
    );
    void persistWidgets(next, `Updated configuration for ${updates.title}`);
  }

  async function handleDrilldown(widgetId: string, column: string, value: unknown) {
    setDrillLoading(true);
    try {
      const res = await api.drilldownWidget(dashboard.dashboard_id, widgetId, {
        dimension_column: column,
        dimension_value: value,
      });
      setDrilldown(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Drill-down query failed.');
    } finally {
      setDrillLoading(false);
    }
  }

  const containerCls = fullscreen
    ? 'fixed inset-0 z-40 overflow-y-auto bg-[#F5F7FB] p-5 dark:bg-[#0F172A]'
    : 'mt-4 rounded-2xl border border-[#CBD5E1] bg-[#F8FAFC]/80 p-4 dark:border-[#29384F] dark:bg-[#0F172A]/60';

  return (
    <section className={containerCls} data-testid="atlas-bi-dashboard" aria-label={dashboard.title}>
      {/* Dashboard Header */}
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-[#2563EB] text-white dark:bg-[#3B82F6]">
              <LayoutDashboard size={14} />
            </span>
            <h3 className="truncate font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
              {dashboard.title}
            </h3>
            <span className="rounded-full border border-[#DBEAFE] bg-[#EFF6FF] px-2 py-0.5 text-[10px] font-semibold text-[#2563EB] dark:border-[#60A5FA]/30 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
              v{dashboard.version}
            </span>
            <span className="text-[11px] text-[#64748B] dark:text-[#94A3B8]">
              {dashboard.widgets.length} widget{dashboard.widgets.length === 1 ? '' : 's'}
            </span>
            {isConverted && activeRateMeta?.rate && (
              <span
                data-testid="dashboard-currency-rate-badge"
                title={`Exchange rate source: ${activeRateMeta.provider ?? 'FX service'}${activeRateMeta.effective_date ? ` (${activeRateMeta.effective_date})` : ''}. Original database values remain unchanged.`}
                className="rounded-full border border-[#A7F3D0] bg-[#ECFDF5] px-2 py-0.5 text-[10px] font-semibold text-[#047857] dark:border-[#34D399]/35 dark:bg-[#34D399]/15 dark:text-[#34D399]"
              >
                {activeCurrency} · 1 {activeRateMeta.source_currency ?? 'INR'} = {Number(activeRateMeta.rate).toFixed(4)} {activeCurrency}
                {activeRateMeta.effective_date ? ` (${activeRateMeta.effective_date})` : ''}
              </span>
            )}
          </div>
          {dashboard.description && (
            <p className="mt-1 text-xs text-[#64748B] dark:text-[#94A3B8]">{dashboard.description}</p>
          )}
        </div>

        {/* Global Dashboard Actions */}
        <div className="flex flex-wrap items-center gap-1.5">
          {hasMonetaryWidgets && (
            <label className="inline-flex items-center gap-1 rounded-lg border border-[#E2E8F0] bg-white px-2 py-1 text-xs font-semibold text-[#334155] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#E2E8F0]" title="Display currency (original database values remain unchanged)">
              <span className="text-[10px] uppercase tracking-wider text-[#64748B] dark:text-[#94A3B8]">Currency</span>
              <select
                aria-label="Display currency"
                data-testid="dashboard-currency-select"
                value={activeCurrency}
                disabled={switchingCurrency}
                onChange={e => void handleCurrencyChange(e.target.value)}
                className="cursor-pointer bg-transparent text-xs font-semibold text-[#111827] focus:outline-none disabled:opacity-50 dark:text-[#F1F5F9]"
              >
                {['INR', 'USD', 'EUR', 'GBP', 'AED', 'JPY', 'CAD', 'AUD'].map(code => (
                  <option key={code} value={code} className="bg-white text-[#111827] dark:bg-[#172338] dark:text-[#F1F5F9]">
                    {code}
                  </option>
                ))}
              </select>
            </label>
          )}
          {canEdit && (
            <button
              type="button"
              onClick={() => setShowAddModal(true)}
              className="inline-flex items-center gap-1 rounded-lg border border-[#BFDBFE] bg-[#EFF6FF] px-2.5 py-1.5 text-xs font-semibold text-[#2563EB] transition-colors hover:bg-[#DBEAFE] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]"
            >
              <Plus size={13} />
              Add Widget
            </button>
          )}
          <button
            type="button"
            disabled={refreshingAll}
            onClick={() => void handleRefreshAll()}
            className="inline-flex items-center gap-1 rounded-lg border border-[#E2E8F0] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#334155] transition-colors hover:bg-[#F1F5F9] disabled:opacity-50 dark:border-[#29384F] dark:bg-[#172338] dark:text-[#E2E8F0]"
          >
            <RefreshCw size={12} className={refreshingAll ? 'animate-spin' : ''} />
            {refreshingAll ? 'Refreshing...' : 'Refresh'}
          </button>
          <a
            href={`/api/dashboards/${encodeURIComponent(dashboard.dashboard_id)}/export${isConverted ? '?converted=true' : ''}`}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 rounded-lg border border-[#E2E8F0] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#334155] transition-colors hover:bg-[#F1F5F9] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#E2E8F0]"
          >
            <Download size={12} />
            {isConverted ? `Export (${activeCurrency})` : 'Export'}
          </a>
          <button
            type="button"
            onClick={() => setFullscreen(f => !f)}
            title={fullscreen ? 'Exit fullscreen' : 'Expand dashboard'}
            className="rounded-lg border border-[#E2E8F0] bg-white p-1.5 text-[#475569] hover:bg-[#F1F5F9] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1]"
          >
            {fullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
        </div>
      </div>

      {/* Partial Failure Banner */}
      {failedCount > 0 && (
        <div className="mb-3 flex items-center gap-2 rounded-lg border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-xs text-[#92400E] dark:border-[#FBBF24]/35 dark:bg-[#FBBF24]/12 dark:text-[#FDE68A]">
          <AlertTriangle size={14} className="shrink-0 text-[#D97706] dark:text-[#FBBF24]" />
          <span>
            {failedCount} widget{failedCount === 1 ? '' : 's'} could not load. Remaining widgets are active — you can retry failed widgets individually.
          </span>
        </div>
      )}

      {/* Global Filter Bar (Instant Auto-Apply — no Apply button) */}
      {filters.length > 0 && (
        <div className="mb-3">
          <DashboardFilterBar
            filters={filters}
            refreshing={anyWidgetRefreshing}
            onFilterChange={handleLiveFilterChange}
          />
        </div>
      )}

      {/* Power BI Layout Hierarchy: KPI Strip -> Analytical Charts -> Detailed Tables */}
      {(() => {
        const indexed = dashboard.widgets.map((widget, index) => ({
          widget,
          index,
          effectiveType: resolveEffectiveWidgetType(widget),
        }));
        const kpiItems = indexed.filter(item => item.effectiveType === 'kpi');
        const chartItems = indexed.filter(item => item.effectiveType === 'chart');
        const tableItems = indexed.filter(item => item.effectiveType === 'table');
        const mainItems = [...chartItems, ...tableItems];
        const kpiCols =
          kpiItems.length === 1
            ? 'grid-cols-1 sm:max-w-sm'
            : kpiItems.length === 2
              ? 'grid-cols-1 sm:grid-cols-2'
              : kpiItems.length === 3
                ? 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3'
                : 'grid-cols-1 sm:grid-cols-2 xl:grid-cols-4';

        return (
          <div className="space-y-4">
            {kpiItems.length > 0 && (
              <div className={`grid gap-3 ${kpiCols}`} data-testid="dashboard-kpi-strip">
                {kpiItems.map(({ widget, index }) => (
                  <WidgetCard
                    key={widget.id}
                    widget={widget}
                    inKpiStrip
                    canEdit={canEdit}
                    refreshing={refreshingAll || Boolean(refreshingWidgets[widget.id])}
                    canMovePrev={index > 0}
                    canMoveNext={index < dashboard.widgets.length - 1}
                    onRefresh={() => void handleRefreshWidget(widget.id)}
                    onRemove={() => handleRemoveWidget(widget.id)}
                    onChartTypeChange={ct => handleChartTypeChange(widget.id, ct)}
                    onResize={w => handleResizeWidget(widget.id, w)}
                    onMove={dir => handleMoveWidget(index, dir)}
                    onUpdateConfig={u => handleUpdateWidgetConfig(widget.id, u)}
                    onDrilldown={(col, val) => void handleDrilldown(widget.id, col, val)}
                    onDragStart={() => setDraggedWidgetId(widget.id)}
                    onDragOver={e => e.preventDefault()}
                    onDrop={() => handleDropWidget(widget.id)}
                  />
                ))}
              </div>
            )}

            {mainItems.length > 0 && (
              <div className="grid grid-cols-12 gap-3.5" data-testid="dashboard-main-grid">
                {mainItems.map(({ widget, index }) => (
                  <WidgetCard
                    key={widget.id}
                    widget={widget}
                    canEdit={canEdit}
                    refreshing={refreshingAll || Boolean(refreshingWidgets[widget.id])}
                    canMovePrev={index > 0}
                    canMoveNext={index < dashboard.widgets.length - 1}
                    onRefresh={() => void handleRefreshWidget(widget.id)}
                    onRemove={() => handleRemoveWidget(widget.id)}
                    onChartTypeChange={ct => handleChartTypeChange(widget.id, ct)}
                    onResize={w => handleResizeWidget(widget.id, w)}
                    onMove={dir => handleMoveWidget(index, dir)}
                    onUpdateConfig={u => handleUpdateWidgetConfig(widget.id, u)}
                    onDrilldown={(col, val) => void handleDrilldown(widget.id, col, val)}
                    onDragStart={() => setDraggedWidgetId(widget.id)}
                    onDragOver={e => e.preventDefault()}
                    onDrop={() => handleDropWidget(widget.id)}
                  />
                ))}
              </div>
            )}
          </div>
        );
      })()}

      {/* Drill-down Modal */}
      {(drillLoading || drilldown) && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-xs">
          <div className="max-h-[80vh] w-full max-w-3xl overflow-hidden rounded-2xl border border-[#E2E8F0] bg-white shadow-xl dark:border-[#29384F] dark:bg-[#172338]">
            <div className="flex items-center justify-between border-b border-[#E2E8F0] px-4 py-3 dark:border-[#29384F]">
              <div className="text-xs font-bold text-[#111827] dark:text-[#F1F5F9]">
                {drillLoading
                  ? 'Loading drill-down...'
                  : `Drill-down: ${human(drilldown?.dimension_column ?? '')} = ${String(drilldown?.dimension_value ?? '')}`}
              </div>
              <div className="flex items-center gap-2">
                {drilldown && drilldown.rows.length > 0 && (
                  <button
                    type="button"
                    onClick={() =>
                      downloadCsv(
                        { rows: drilldown.rows, columns: drilldown.columns, row_count: drilldown.rows.length, truncated: false },
                        'drilldown.csv',
                      )
                    }
                    className="inline-flex items-center gap-1 rounded border border-[#E2E8F0] px-2 py-1 text-[11px] font-medium text-[#334155] hover:bg-[#F8FAFC] dark:border-[#29384F] dark:text-[#CBD5E1]"
                  >
                    <Download size={11} />
                    CSV
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setDrilldown(null);
                    setDrillLoading(false);
                  }}
                  className="rounded p-1 text-[#64748B] hover:bg-[#F1F5F9] dark:hover:bg-[#1E2D47]"
                >
                  <X size={14} />
                </button>
              </div>
            </div>

            <div className="max-h-[65vh] overflow-auto p-4">
              {drillLoading ? (
                <div className="flex h-36 items-center justify-center gap-2 text-xs text-[#64748B]">
                  <LoaderCircle size={16} className="animate-spin text-[#2563EB]" />
                  <span>Loading drill-down details...</span>
                </div>
              ) : drilldown?.status === 'error' ? (
                <div className="rounded-lg border border-[#FECACA] bg-[#FEF2F2] p-3 text-xs text-[#991B1B]">
                  {drilldown.error || 'Could not load drill-down data.'}
                </div>
              ) : !drilldown?.rows.length ? (
                <div className="py-8 text-center text-xs text-[#64748B]">No matching drill-down rows found.</div>
              ) : (
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="bg-[#F8FAFC] text-[11px] font-semibold text-[#475569] dark:bg-[#111C31] dark:text-[#94A3B8]">
                    <tr>
                      {drilldown.columns.map(col => (
                        <th key={col} className="whitespace-nowrap border-b border-[#E2E8F0] px-2.5 py-2 dark:border-[#29384F]">
                          {human(col)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#E2E8F0] dark:divide-[#29384F]">
                    {drilldown.rows.map((r, i) => (
                      <tr key={i}>
                        {drilldown.columns.map(col => {
                          const sem = inferSemantic(col, drilldown.column_semantics?.[col]);
                          const formatted = formatValue(r[col], sem, { surface: 'dashboard_table' });
                          const exact = formatExactValue(r[col], sem);
                          return (
                            <td
                              key={col}
                              title={exact !== formatted ? `Exact value: ${exact}` : undefined}
                              className="whitespace-nowrap px-2.5 py-1.5 text-[#1E293B] tabular-nums dark:text-[#E2E8F0]"
                            >
                              {formatted}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}

      {showAddModal && (
        <AddWidgetModal
          busy={addingWidget}
          onClose={() => setShowAddModal(false)}
          onSubmit={handleAddWidget}
        />
      )}
    </section>
  );
}
