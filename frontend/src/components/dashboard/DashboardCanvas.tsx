import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  LayoutDashboard,
  LoaderCircle,
  Mail,
  Maximize2,
  Minimize2,
  MoreVertical,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  api,
  type DashboardAnomaly,
  type DashboardAskResponse,
  type DashboardData,
  type DashboardDrilldownResult,
  type DashboardFilter,
  type DashboardIntelligence,
  type DashboardWidget,
} from '../../lib/api';
import type { ChartType } from '../../lib/chartContract';
import { DASHBOARD_TOKENS, type DashboardLayer } from '../../lib/dashboardTokens';
import { sanitizeErrorMessage } from '../../lib/errorSanitizer';
import { downloadCsv, human } from '../../lib/utils';
import { formatExactValue, formatValue, inferSemantic } from '../../utils/format_number';
import { AnimatedCheckmark, SegmentedTabs } from '../UI';
import { useDeleteCollapse } from '../../lib/useDeleteCollapse';
import AddWidgetModal from './AddWidgetModal';
import DashboardEmailModal from './DashboardEmailModal';
import DashboardFilterBar from './DashboardFilterBar';
import DashboardIntelligencePanel from './DashboardIntelligencePanel';
import DeleteDashboardModal from './DeleteDashboardModal';
import WidgetCard, { resolveEffectiveWidgetType } from './WidgetCard';

type Props = {
  initialDashboard: DashboardData;
  onDeleted?: (dashboardId: string) => void;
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

export default function DashboardCanvas({ initialDashboard, onDeleted }: Props) {
  const [dashboard, setDashboard] = useState<DashboardData>(initialDashboard);
  const [filters, setFilters] = useState<DashboardFilter[]>(initialDashboard.filters ?? []);
  const [refreshingAll, setRefreshingAll] = useState(false);
  const [refreshingWidgets, setRefreshingWidgets] = useState<Record<string, boolean>>({});
  const [addingWidget, setAddingWidget] = useState(false);
  const [showAddModal, setShowAddModal] = useState(false);
  const [showActionsMenu, setShowActionsMenu] = useState(false);
  const [showEmailModal, setShowEmailModal] = useState(false);
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const actionsMenuRef = useRef<HTMLDivElement>(null);
  const [deletingDashboard, setDeletingDashboard] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deletedSelf, setDeletedSelf] = useState(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const savedTimerRef = useRef<number | null>(null);
  const widgetDelete = useDeleteCollapse();

  function flashSaved(label = 'Saved') {
    setSavedNotice(label);
    if (savedTimerRef.current !== null && typeof window !== 'undefined') {
      window.clearTimeout(savedTimerRef.current);
    }
    if (typeof window !== 'undefined') {
      savedTimerRef.current = window.setTimeout(() => {
        setSavedNotice(null);
        savedTimerRef.current = null;
      }, 2600);
    }
  }
  const [fullscreen, setFullscreen] = useState(false);
  const [activeLayer, setActiveLayer] = useState<DashboardLayer>('all');
  const [draggedWidgetId, setDraggedWidgetId] = useState<string | null>(null);
  const [switchingCurrency, setSwitchingCurrency] = useState(false);
  const [drilldown, setDrilldown] = useState<DashboardDrilldownResult | null>(null);
  const [drillLoading, setDrillLoading] = useState(false);

  // Dashboard Intelligence state (non-blocking hybrid lifecycle)
  const [intelligence, setIntelligence] = useState<DashboardIntelligence | null>(null);
  const [intelLoading, setIntelLoading] = useState(false);
  const [intelRefreshing, setIntelRefreshing] = useState(false);
  const [intelError, setIntelError] = useState<string | null>(null);
  const [intelCollapsed, setIntelCollapsed] = useState(false);
  const [intelTab, setIntelTab] = useState<'insights' | 'anomalies' | 'cross_widget' | 'recommendations' | 'ask'>('insights');
  const [focusedWidget, setFocusedWidget] = useState<DashboardWidget | null>(null);
  const [askDraft, setAskDraft] = useState('');
  const [askResponse, setAskResponse] = useState<DashboardAskResponse | null>(null);
  const [asking, setAsking] = useState(false);
  const [askHistory, setAskHistory] = useState<Array<{ role: string; content: string; result?: unknown }>>([]);
  const intelSeqRef = useRef(0);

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

  // Non-blocking intelligence fetch on dashboard open, version, currency, or filter change
  useEffect(() => {
    const controller = new AbortController();
    const seq = ++intelSeqRef.current;
    setIntelLoading(true);
    setIntelError(null);
    api
      .dashboardIntelligence(dashboard.dashboard_id, false, controller.signal)
      .then(data => {
        if (seq !== intelSeqRef.current || controller.signal.aborted) return;
        setIntelligence(data);
      })
      .catch(err => {
        if (controller.signal.aborted || (err instanceof Error && err.name === 'AbortError')) return;
        if (seq !== intelSeqRef.current) return;
        setIntelError(sanitizeErrorMessage(err, 'dashboard'));
      })
      .finally(() => {
        if (seq === intelSeqRef.current) setIntelLoading(false);
      });
    return () => controller.abort();
  }, [dashboard.dashboard_id, dashboard.version, dashboard.display_currency]);

  async function handleRefreshIntelligence() {
    if (intelRefreshing) return;
    const seq = ++intelSeqRef.current;
    setIntelRefreshing(true);
    setIntelError(null);
    try {
      const data = await api.refreshDashboardIntelligence(dashboard.dashboard_id, {
        filters,
        use_qwen: false,
      });
      if (seq !== intelSeqRef.current) return;
      setIntelligence(data);
    } catch (err) {
      if (seq !== intelSeqRef.current) return;
      setIntelError(sanitizeErrorMessage(err, 'dashboard'));
      setIntelligence(prev => (prev ? { ...prev, stale: true } : prev));
    } finally {
      if (seq === intelSeqRef.current) setIntelRefreshing(false);
    }
  }

  async function handleDismissRecommendation(recId: string) {
    setIntelligence(prev =>
      prev ? { ...prev, recommendations: prev.recommendations.filter(r => r.id !== recId) } : prev,
    );
    try {
      await api.dismissDashboardRecommendation(dashboard.dashboard_id, recId);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
    }
  }

  async function handleAskDashboard(question: string, widgetId?: string) {
    setAsking(true);
    try {
      const res = await api.askDashboard(dashboard.dashboard_id, {
        question,
        widget_id: widgetId,
        filters,
        conversation: askHistory,
      });
      setAskResponse(res);
      setAskHistory(prev => [
        ...prev.slice(-6),
        { role: 'user', content: question },
        { role: 'assistant', content: res.answer, result: { sql: res.sql, columns: res.columns } },
      ]);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'chat'));
    } finally {
      setAsking(false);
    }
  }

  function handleJumpToAsk(question: string, widgetId?: string) {
    const target = widgetId ? dashboard.widgets.find(w => w.id === widgetId) ?? null : null;
    setFocusedWidget(target);
    setAskDraft(question);
    setIntelCollapsed(false);
    setIntelTab('ask');
  }

  const anomaliesByWidget = new Map<string, DashboardAnomaly[]>();
  for (const a of intelligence?.anomalies ?? []) {
    const list = anomaliesByWidget.get(a.widget_id) ?? [];
    list.push(a);
    anomaliesByWidget.set(a.widget_id, list);
  }

  useEffect(
    () => () => {
      if (filterTimerRef.current !== null) window.clearTimeout(filterTimerRef.current);
      filterAbortRef.current?.abort();
    },
    [],
  );

  const canEdit = dashboard.role === 'owner' || dashboard.role === 'editor';
  const canDelete = dashboard.role === 'owner';

  async function handleConfirmDelete() {
    if (deletingDashboard) return;
    setDeletingDashboard(true);
    setDeleteError(null);
    try {
      await api.deleteDashboard(dashboard.dashboard_id);
      setShowDeleteModal(false);
      setShowActionsMenu(false);
      toast.success(`Deleted dashboard "${dashboard.title}".`);
      if (onDeleted) {
        onDeleted(dashboard.dashboard_id);
      } else {
        setDeletedSelf(true);
      }
    } catch (err) {
      const safe = sanitizeErrorMessage(err, 'dashboard');
      setDeleteError(safe);
      toast.error(safe);
    } finally {
      setDeletingDashboard(false);
    }
  }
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
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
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
      flashSaved('Saved');
    } catch (err) {
      setDashboard(prev);
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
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
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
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
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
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
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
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
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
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
    let savedResult: DashboardData | null = null;
    void widgetDelete
      .runDelete(
        widgetId,
        async () => {
          savedResult = await api.patchDashboard(dashboard.dashboard_id, {
            widgets: next.map(w => ({
              id: w.id,
              title: w.title,
              description: w.description,
              widget_type: w.widget_type,
              visualization: w.visualization,
              config: w.config,
              layout: w.layout,
            })),
            change_summary: `Removed widget ${widgetId}`,
          });
        },
        () => {
          if (savedResult) setDashboard(savedResult);
          flashSaved('Widget removed');
        },
      )
      .catch(err => {
        toast.error(sanitizeErrorMessage(err, 'dashboard'));
      });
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
      toast.error(sanitizeErrorMessage(err, 'dashboard'));
    } finally {
      setDrillLoading(false);
    }
  }

  useEffect(() => {
    if (!showActionsMenu) return;
    const onOutsideClick = (event: MouseEvent) => {
      if (!actionsMenuRef.current?.contains(event.target as Node)) {
        setShowActionsMenu(false);
      }
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setShowActionsMenu(false);
    };
    document.addEventListener('mousedown', onOutsideClick);
    document.addEventListener('keydown', onEscape);
    return () => {
      document.removeEventListener('mousedown', onOutsideClick);
      document.removeEventListener('keydown', onEscape);
    };
  }, [showActionsMenu]);

  const containerCls = fullscreen
    ? DASHBOARD_TOKENS.shellFullscreen
    : `mt-4 ${DASHBOARD_TOKENS.shell}`;
  const quality = dashboard.quality;
  const qualityStatus = quality?.overall_status ?? null;

  if (deletedSelf) {
    return (
      <section
        data-testid="dashboard-deleted-banner"
        className="mt-4 rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] px-4 py-3 text-xs text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#0E0F11] dark:text-[#C5C9D0]"
      >
        Dashboard &ldquo;{dashboard.title}&rdquo; has been permanently deleted.
      </section>
    );
  }

  return (
    <section className={containerCls} data-testid="atlas-bi-dashboard" aria-label={dashboard.title}>
      {/* Currency Conversion Warning Banner (when live rates are unavailable) */}
      {Boolean(activeRateMeta?.limitations?.length) && (
        <div
          role="status"
          data-testid="dashboard-currency-warning"
          className="mb-3 flex items-start gap-2 rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-3 py-2 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]"
        >
          <AlertTriangle size={14} className="mt-0.5 shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
          <span>{activeRateMeta?.limitations?.[0]}</span>
        </div>
      )}

      {/* Global Dashboard Actions */}
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded bg-[#14213D] text-[#FAF7F2] dark:bg-[#FAF7F2] dark:text-[#0E0F11]">
              <LayoutDashboard size={15} />
            </span>
            <h3 className="truncate font-display text-lg font-bold text-[#14213D] dark:text-[#FAF7F2]">
              {dashboard.title}
            </h3>
            <span className="rounded-sm border border-[#B6C6F2] bg-[#D9E2FF] px-2 py-0.5 font-mono text-[11px] font-semibold text-[#0D1B36] dark:border-[#454C59] dark:bg-[#262A32] dark:text-[#EDF0FF]">
              v{dashboard.version}
            </span>
            <span className="font-mono text-[11px] tabular-nums text-[#3E4A63] dark:text-[#C5C9D0]">
              {dashboard.widgets.length} widget{dashboard.widgets.length === 1 ? '' : 's'}
            </span>
            {quality && qualityStatus && (
              <span
                data-testid="dashboard-quality-badge"
                title={`Data integrity: ${quality.data_integrity_score}/100 · Design quality: ${quality.design_quality_score}/100 (${quality.dimensions_evaluated.length} checks)`}
                className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium ${DASHBOARD_TOKENS.qualityBadge[qualityStatus]}`}
              >
                {qualityStatus === 'verified' ? (
                  <CheckCircle2 size={11} aria-hidden="true" />
                ) : (
                  <ShieldAlert size={11} aria-hidden="true" />
                )}
                {qualityStatus === 'verified' ? 'Verified' : qualityStatus === 'needs_review' ? 'Review' : 'Unverified'}
              </span>
            )}
            {savedNotice && (
              <span
                role="status"
                data-testid="dashboard-saved-checkmark"
                className="inline-flex items-center gap-1 rounded-sm border border-[#B7DFC2] bg-[#E6F4EA] px-2 py-0.5 text-[11px] font-semibold text-[#166534] dark:border-[#1F5C44] dark:bg-[#102B22] dark:text-[#4ADE80]"
              >
                <AnimatedCheckmark size={13} />
                {savedNotice}
              </span>
            )}
          </div>
          {dashboard.description && (
            <p className="mt-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{dashboard.description}</p>
          )}
        </div>

        {/* Global Dashboard Actions */}
        <div className="flex flex-wrap items-center gap-1.5">
          {hasMonetaryWidgets && (
            <label className="inline-flex items-center gap-1.5 rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1 text-xs font-medium text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0]" title="Display currency (original database values remain unchanged)">
              <span className="text-[11px]">Currency</span>
              <select
                aria-label="Display currency"
                data-testid="dashboard-currency-select"
                value={activeCurrency}
                disabled={switchingCurrency}
                onChange={e => void handleCurrencyChange(e.target.value)}
                className="cursor-pointer bg-transparent text-xs font-semibold text-[#14213D] focus:outline-none disabled:opacity-50 dark:text-[#FAF7F2]"
              >
                {['INR', 'USD', 'EUR', 'GBP', 'AED', 'JPY', 'CAD', 'AUD'].map(code => (
                  <option key={code} value={code} className="bg-white text-[#14213D] dark:bg-[#1C1E22] dark:text-[#FAF7F2]">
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
              className="inline-flex items-center gap-1 rounded-lg border border-[#B6C6F2] bg-[#D9E2FF] px-2.5 py-1.5 text-xs font-medium text-[#14213D] transition-colors hover:bg-[#C7D4FA] dark:border-[#454C59] dark:bg-[#262A32] dark:text-[#EEC067] dark:hover:bg-[#262A32]/80"
            >
              <Plus size={13} strokeWidth={1.5} />
              Add widget
            </button>
          )}
          <button
            type="button"
            disabled={refreshingAll}
            onClick={() => void handleRefreshAll()}
            className="inline-flex items-center gap-1 rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1.5 text-xs font-medium text-[#14213D] transition-colors hover:bg-[#F6F2EA] disabled:opacity-50 dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:hover:bg-[#24272D]"
          >
            <RefreshCw size={12} strokeWidth={1.5} className={refreshingAll ? 'animate-spin' : ''} />
            {refreshingAll ? 'Refreshing...' : 'Refresh'}
          </button>
          <button
            type="button"
            onClick={() => setFullscreen(f => !f)}
            title={fullscreen ? 'Exit fullscreen' : 'Expand dashboard'}
            className="rounded-lg border border-[#D4CCBC] bg-white p-1.5 text-[#3E4A63] transition-colors hover:bg-[#F6F2EA] hover:text-[#14213D] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
          >
            {fullscreen ? <Minimize2 size={13} strokeWidth={1.5} /> : <Maximize2 size={13} strokeWidth={1.5} />}
          </button>
          <div className="relative" ref={actionsMenuRef}>
            <button
              type="button"
              aria-label="Dashboard actions"
              aria-haspopup="menu"
              aria-expanded={showActionsMenu}
              data-testid="dashboard-actions-menu-btn"
              onClick={() => setShowActionsMenu(m => !m)}
              className="rounded-lg border border-[#D4CCBC] bg-white p-1.5 text-[#3E4A63] transition-colors hover:bg-[#F6F2EA] hover:text-[#14213D] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
            >
              <MoreVertical size={13} strokeWidth={1.5} />
            </button>
            <div
              role="menu"
              data-open={showActionsMenu ? 'true' : 'false'}
              data-testid="dashboard-actions-menu"
              style={{ transformOrigin: 'top right' }}
              className="origin-menu absolute right-0 top-full z-40 mt-1 w-48 rounded-md border border-[#D4CCBC] bg-white p-1 shadow-float dark:border-[#2C3038] dark:bg-[#1C1E22]"
            >
              <a
                role="menuitem"
                data-testid="dashboard-export-csv-action"
                href={`/api/dashboards/${encodeURIComponent(dashboard.dashboard_id)}/export?converted=${isConverted ? 'true' : 'false'}&currency=${encodeURIComponent(activeCurrency)}`}
                target="_blank"
                rel="noopener noreferrer"
                onClick={() => setShowActionsMenu(false)}
                className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left text-xs font-medium text-[#14213D] transition-colors hover:bg-[#F6F2EA] dark:text-[#FAF7F2] dark:hover:bg-[#24272D]"
              >
                <FileSpreadsheet size={13} strokeWidth={1.6} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                Export as CSV
              </a>
              <button
                type="button"
                role="menuitem"
                data-testid="dashboard-email-action"
                onClick={() => {
                  setShowActionsMenu(false);
                  setShowEmailModal(true);
                }}
                className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left text-xs font-medium text-[#14213D] transition-colors hover:bg-[#F6F2EA] dark:text-[#FAF7F2] dark:hover:bg-[#24272D]"
              >
                <Mail size={13} strokeWidth={1.6} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                Email dashboard
              </button>
              {canDelete && (
                <>
                  <div className="my-1 border-t border-[#D4CCBC] dark:border-[#2C3038]" />
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="dashboard-delete-action"
                    onClick={() => {
                      setShowActionsMenu(false);
                      setDeleteError(null);
                      setShowDeleteModal(true);
                    }}
                    className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left text-xs font-semibold text-[#BA1A1A] transition-colors hover:bg-[#FFDAD6] dark:text-[#FFB4AB] dark:hover:bg-[#4A1519]"
                  >
                    <Trash2 size={13} strokeWidth={1.6} className="shrink-0" />
                    Delete dashboard
                  </button>
                </>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Partial Failure Banner */}
      {failedCount > 0 && (
        <div className="mb-3 flex items-center gap-2 rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-3 py-2 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]">
          <AlertTriangle size={14} className="shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
          <span>
            {failedCount} widget{failedCount === 1 ? '' : 's'} could not load. Remaining widgets are active — you can retry failed widgets individually.
          </span>
        </div>
      )}

      {/* Three-Layer BI Navigation (Tab Pill Glide: All | Overview | Analysis | Details) */}
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <SegmentedTabs
          ariaLabel="Dashboard view layer"
          testId="dashboard-layer-switcher"
          itemTestIdPrefix="dashboard-layer"
          value={activeLayer}
          onChange={setActiveLayer}
          items={[
            { id: 'all', label: 'All' },
            { id: 'overview', label: 'Overview' },
            { id: 'analysis', label: 'Analysis' },
            { id: 'details', label: 'Details' },
          ]}
        />
        {dashboard.purpose && dashboard.purpose !== dashboard.description && (
          <span className="truncate text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{dashboard.purpose}</span>
        )}
      </div>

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

      {/* Collapsible AI Dashboard Intelligence Panel (Layer 1: Overview) */}
      {(activeLayer === 'all' || activeLayer === 'overview') && (
        <DashboardIntelligencePanel
          intelligence={intelligence}
          loading={intelLoading}
          refreshing={intelRefreshing}
          error={intelError}
          activeFilters={filters}
          focusedWidget={focusedWidget}
          initialQuestion={askDraft}
          askResponse={askResponse}
          asking={asking}
          onRefresh={() => void handleRefreshIntelligence()}
          onDismissRecommendation={id => void handleDismissRecommendation(id)}
          onAsk={(q, wid) => void handleAskDashboard(q, wid)}
          onClearFocusedWidget={() => setFocusedWidget(null)}
          onJumpToAsk={handleJumpToAsk}
          activeTab={intelTab}
          onTabChange={setIntelTab}
          collapsed={intelCollapsed}
          onToggleCollapse={() => setIntelCollapsed(c => !c)}
        />
      )}

      {/* Three-Layer BI Hierarchy: Layer 1 Overview (KPIs) -> Layer 2 Analysis (Charts) -> Layer 3 Details (Tables) */}
      {(() => {
        const indexed = dashboard.widgets.map((widget, index) => ({
          widget,
          index,
          effectiveType: resolveEffectiveWidgetType(widget),
        }));
        const kpiItems = indexed.filter(item => item.effectiveType === 'kpi');
        const chartItems = indexed.filter(item => item.effectiveType === 'chart');
        const tableItems = indexed.filter(item => item.effectiveType === 'table');
        const showOverview = activeLayer === 'all' || activeLayer === 'overview';
        const showAnalysis = activeLayer === 'all' || activeLayer === 'analysis';
        const showDetails = activeLayer === 'all' || activeLayer === 'details';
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
            {showOverview && kpiItems.length > 0 && (
              <div className={`grid ${DASHBOARD_TOKENS.kpiStripGap} ${kpiCols}`} data-testid="dashboard-kpi-strip">
                {kpiItems.map(({ widget, index }, kpiIdx) => (
                  <WidgetCard
                    key={widget.id}
                    widget={widget}
                    collapsing={widgetDelete.isCollapsing(widget.id)}
                    inKpiStrip
                    highlighted={kpiIdx === 0 || widget.priority === 1}
                    anomalies={anomaliesByWidget.get(widget.id) ?? []}
                    onAskAboutWidget={(w, p) => handleJumpToAsk(p ?? `Explain ${w.title}`, w.id)}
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

            {showAnalysis && chartItems.length > 0 && (
              <div className={`grid grid-cols-12 ${DASHBOARD_TOKENS.gridGap}`} data-testid="dashboard-main-grid">
                {chartItems.map(({ widget, index }) => (
                  <WidgetCard
                    key={widget.id}
                    widget={widget}
                    collapsing={widgetDelete.isCollapsing(widget.id)}
                    anomalies={anomaliesByWidget.get(widget.id) ?? []}
                    onAskAboutWidget={(w, p) => handleJumpToAsk(p ?? `Explain ${w.title}`, w.id)}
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

            {showDetails && tableItems.length > 0 && (
              <div className="space-y-2" data-testid="dashboard-details-section">
                {activeLayer === 'all' && chartItems.length > 0 && (
                  <div className="flex items-center justify-between pt-1">
                    <span className={DASHBOARD_TOKENS.sectionLabel}>Detailed Records</span>
                    <span className="font-mono text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                      {tableItems.length} table{tableItems.length === 1 ? '' : 's'}
                    </span>
                  </div>
                )}
                <div className={`grid grid-cols-12 ${DASHBOARD_TOKENS.gridGap}`}>
                  {tableItems.map(({ widget, index }) => (
                    <WidgetCard
                      key={widget.id}
                      widget={widget}
                    collapsing={widgetDelete.isCollapsing(widget.id)}
                      anomalies={anomaliesByWidget.get(widget.id) ?? []}
                      onAskAboutWidget={(w, p) => handleJumpToAsk(p ?? `Explain ${w.title}`, w.id)}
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
              </div>
            )}
          </div>
        );
      })()}

      {/* Drill-down Modal */}
      {(drillLoading || drilldown) && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs">
          <div className="max-h-[80vh] w-full max-w-3xl overflow-hidden rounded-2xl border border-[#D4CCBC] bg-white shadow-xl dark:border-[#2C3038] dark:bg-[#1C1E22]">
            <div className="flex items-center justify-between border-b border-[#D4CCBC] px-4 py-3 dark:border-[#2C3038]">
              <div className="text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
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
                    className="inline-flex items-center gap-1 rounded border border-[#D4CCBC] px-2 py-1 text-[11px] font-medium text-[#3B4D48] hover:bg-[#FCF9F4] dark:border-[#2C3038] dark:text-[#C5C9D0]"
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
                  className="rounded p-1 text-[#3E4A63] hover:bg-[#F6F2EA] dark:hover:bg-[#24272D]"
                >
                  <X size={14} />
                </button>
              </div>
            </div>

            <div className="max-h-[65vh] overflow-auto p-4">
              {drillLoading ? (
                <div className="flex h-36 items-center justify-center gap-2 text-xs text-[#3E4A63]">
                  <LoaderCircle size={16} className="animate-spin text-[#14213D]" />
                  <span>Loading drill-down details...</span>
                </div>
              ) : drilldown?.status === 'error' ? (
                <div className="rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] p-3 text-xs text-[#943939]">
                  {drilldown.error || 'Could not load drill-down data.'}
                </div>
              ) : !drilldown?.rows.length ? (
                <div className="py-8 text-center text-xs text-[#3E4A63]">No matching drill-down rows found.</div>
              ) : (
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="bg-[#FCF9F4] text-[11px] font-semibold text-[#3E4A63] dark:bg-[#141619] dark:text-[#C5C9D0]">
                    <tr>
                      {drilldown.columns.map(col => (
                        <th key={col} className="whitespace-nowrap border-b border-[#D4CCBC] px-2.5 py-2 dark:border-[#2C3038]">
                          {human(col)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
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
                              className="whitespace-nowrap px-2.5 py-1.5 text-[#14213D] tabular-nums dark:text-[#C5C9D0]"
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

      {showEmailModal && (
        <DashboardEmailModal
          dashboardId={dashboard.dashboard_id}
          dashboardTitle={dashboard.title}
          displayCurrency={activeCurrency}
          isConverted={isConverted}
          filters={filters}
          onClose={() => setShowEmailModal(false)}
        />
      )}

      {showDeleteModal && (
        <DeleteDashboardModal
          dashboardTitle={dashboard.title}
          deleting={deletingDashboard}
          error={deleteError}
          onConfirm={() => void handleConfirmDelete()}
          onCancel={() => {
            if (!deletingDashboard) {
              setShowDeleteModal(false);
              setDeleteError(null);
            }
          }}
        />
      )}
    </section>
  );
}
