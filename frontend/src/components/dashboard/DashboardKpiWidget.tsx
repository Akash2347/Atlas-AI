import { Activity, Coins, Hash, Percent, TrendingDown, TrendingUp } from 'lucide-react';
import type { DashboardWidget } from '../../lib/api';
import { DASHBOARD_TOKENS, inferMetricPolarity, resolveDeltaTone } from '../../lib/dashboardTokens';
import { human } from '../../lib/utils';
import { formatExactValue, formatMetricLabel, formatValue, inferSemantic, type SemanticType } from '../../utils/format_number';

function toFiniteNumber(val: unknown): number | null {
  if (typeof val === 'number' && Number.isFinite(val)) return val;
  if (typeof val === 'string' && /^[-+]?\d+(?:\.\d+)?$/.test(val.trim())) {
    const parsed = Number(val);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function iconFor(semType: SemanticType, value: number) {
  if (semType === 'currency') {
    return value < 0
      ? { Icon: TrendingDown, accent: 'bg-[#C45151] dark:bg-[#D97777]', cls: 'border-[#F1C5C5] bg-[#FDEEEE] text-[#C45151] dark:border-[#D97777]/35 dark:bg-[#D97777]/15 dark:text-[#D97777]' }
      : { Icon: Coins, accent: 'bg-[#14213D] dark:bg-[#EEC067]', cls: 'border-[#B6C6F2] bg-[#D9E2FF] text-[#14213D] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067]' };
  }
  if (semType === 'percentage' || semType === 'percentage_fraction') {
    return { Icon: Percent, accent: 'bg-[#14213D] dark:bg-[#EEC067]', cls: 'border-[#B6C6F2] bg-[#D9E2FF] text-[#14213D] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067]' };
  }
  if (semType === 'count') {
    return { Icon: Hash, accent: 'bg-[#14213D] dark:bg-[#EEC067]', cls: 'border-[#B6C6F2] bg-[#D9E2FF] text-[#14213D] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067]' };
  }
  return { Icon: Activity, accent: 'bg-[#14213D] dark:bg-[#EEC067]', cls: 'border-[#D4CCBC] bg-[#FCF9F4] text-[#3E4A63] dark:border-[#3B4F82] dark:bg-[#20315C] dark:text-[#C7CEDE]' };
}

const DELTA_COL_RE = /(?:^|[\s_-])(?:pct_change|percent_change|change_pct|growth_pct|growth_rate|growth|delta|variance_pct|mom|yoy|qoq)(?:$|[\s_-])/i;
const PRIOR_COL_RE = /(?:^|[\s_-])(?:prev|previous|prior|last_period|baseline)(?:$|[\s_-])/i;

export default function DashboardKpiWidget({
  widget,
  highlighted = false,
}: {
  widget: DashboardWidget;
  highlighted?: boolean;
}) {
  const rows = widget.display_rows ?? widget.rows ?? [];
  const row = rows[0];
  if (!row) {
    return <p className="text-xs text-[#3E4A63] dark:text-[#C7CEDE]">No metric value returned.</p>;
  }

  const cols = widget.columns?.length ? widget.columns : Object.keys(row);
  const numericEntries: Array<{
    col: string;
    label: string;
    value: number;
    formatted: string;
    exactFormatted: string;
    semType: SemanticType;
  }> = [];
  let deltaBadge: { label: string; value: number; formatted: string } | null = null;
  let priorComparison: { label: string; value: number; formatted: string } | null = null;
  let contextLabel: string | null = null;

  for (const col of cols) {
    const raw = row[col];
    if (raw === null || raw === undefined || raw === '') continue;
    const sem = inferSemantic(col, widget.column_semantics?.[col]);
    if (sem.type === 'identifier' && cols.length > 1) continue;

    const num = toFiniteNumber(raw);
    if (num !== null) {
      if (DELTA_COL_RE.test(col) && numericEntries.length > 0) {
        const deltaSem = sem.type === 'unknown' ? { type: 'percentage' as const } : sem;
        deltaBadge = {
          label: human(col),
          value: num,
          formatted: `${num > 0 ? '+' : ''}${formatValue(num, deltaSem, { surface: 'answer', compact: false })}`,
        };
        continue;
      }
      if (PRIOR_COL_RE.test(col) && numericEntries.length > 0) {
        priorComparison = {
          label: human(col),
          value: num,
          formatted: formatValue(num, sem, { surface: 'answer', compact: Math.abs(num) >= 100_000 }),
        };
        continue;
      }
      const useCompact = sem.type === 'currency' && Math.abs(num) >= 100_000;
      const formatted = formatValue(raw, sem, {
        surface: 'answer',
        compact: useCompact,
      });
      const exactFormatted = formatExactValue(raw, sem);
      numericEntries.push({
        col,
        label: formatMetricLabel(col, sem),
        value: num,
        formatted,
        exactFormatted,
        semType: sem.type,
      });
    } else if (typeof raw === 'string' && !contextLabel && raw.trim().length <= 64) {
      contextLabel = raw.trim();
    }
  }

  // Derive valid % change ONLY when both current primary and a real prior-period value exist in the query result.
  const primary = numericEntries[0];
  if (primary && !deltaBadge && priorComparison && priorComparison.value !== 0) {
    const pct = ((primary.value - priorComparison.value) / Math.abs(priorComparison.value)) * 100;
    if (Number.isFinite(pct)) {
      deltaBadge = {
        label: `vs ${priorComparison.label} (${priorComparison.formatted})`,
        value: pct,
        formatted: `${pct > 0 ? '+' : ''}${formatValue(pct, 'percentage', { precision: 1 })}`,
      };
    }
  }

  if (!primary) {
    const firstKey = cols[0];
    return (
      <div className="py-1" data-testid={`kpi-widget-${widget.id}`}>
        <div className="font-display text-xl font-bold text-[#14213D] dark:text-[#FAF7F2]">
          {row[firstKey] == null ? '—' : String(row[firstKey])}
        </div>
      </div>
    );
  }

  const { Icon, cls } = iconFor(primary.semType, primary.value);
  const secondary = numericEntries.slice(1, 3);
  const showExactHint = primary.exactFormatted !== primary.formatted;

  const rawRow = widget.rows?.[0];
  const convInfo = primary ? widget.currency_conversion?.conversions?.[primary.col] : undefined;
  const origRaw = primary && rawRow && convInfo && convInfo.provider !== 'identity' ? rawRow[primary.col] : undefined;
  const origFormatted =
    primary && origRaw !== undefined && origRaw !== null && convInfo?.source_currency
      ? formatValue(origRaw, { type: 'currency', currency: convInfo.source_currency }, { surface: 'answer', compact: true })
      : null;
  const hoverTitle = primary
    ? [
        showExactHint ? `Exact value: ${primary.exactFormatted}` : primary.formatted,
        origFormatted ? `Original (${convInfo?.source_currency}): ${origFormatted}` : null,
      ]
        .filter(Boolean)
        .join(' · ')
    : '';

  const polarity = inferMetricPolarity(primary.col, widget.title);
  const deltaTone = deltaBadge ? resolveDeltaTone(deltaBadge.value, polarity) : 'neutral';

  return (
    <div className="flex flex-col justify-between gap-2" data-testid={`kpi-widget-${widget.id}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div
            title={hoverTitle}
            className={highlighted ? DASHBOARD_TOKENS.kpiValueHero : DASHBOARD_TOKENS.kpiValue}
          >
            {primary.formatted}
          </div>
          {contextLabel && (
            <div className="mt-0.5 truncate text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
              {contextLabel}
            </div>
          )}
        </div>
        <div className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border ${cls}`}>
          <Icon size={15} strokeWidth={1.5} />
        </div>
      </div>

      {deltaBadge && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span
            data-delta-tone={deltaTone}
            aria-label={`${deltaBadge.formatted} (${deltaTone === 'positive' ? 'favorable' : deltaTone === 'negative' ? 'unfavorable' : 'neutral'} change)`}
            className={DASHBOARD_TOKENS.toneBadge[deltaTone]}
          >
            {deltaBadge.value >= 0 ? <TrendingUp size={11} aria-hidden="true" /> : <TrendingDown size={11} aria-hidden="true" />}
            {deltaBadge.formatted}
          </span>
          <span className="truncate text-[11px] text-[#3E4A63] dark:text-[#C7CEDE]">{deltaBadge.label}</span>
        </div>
      )}

      {secondary.length > 0 && (
        <div className="flex flex-wrap gap-x-3 gap-y-1 border-t border-[#D4CCBC] pt-2 dark:border-[#293961]">
          {secondary.map(item => (
            <div key={item.col} className="text-[11px]" title={item.exactFormatted}>
              <span className="text-[#3E4A63] dark:text-[#C7CEDE]">{item.label}: </span>
              <span className="font-semibold text-[#14213D] tabular-nums dark:text-[#FAF7F2]">{item.formatted}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
