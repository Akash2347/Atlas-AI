import {
  Activity,
  BarChart3,
  Coins,
  Hash,
  Percent,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import type { ResultData } from '../lib/api';
import { formatExactValue, formatValue, inferSemantic, type SemanticType } from '../utils/format_number';

type Props = {
  result: NonNullable<ResultData>;
};

const ACRONYMS = new Set([
  'id',
  'sql',
  'kpi',
  'roi',
  'arpu',
  'arr',
  'mrr',
  'gmv',
  'ebitda',
  'cogs',
  'yoy',
  'mom',
  'qoq',
  'usd',
  'inr',
  'eur',
  'gbp',
  'avg',
]);

function humanizeColumn(col: string): string {
  const spaced = col
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  if (!spaced) return col;
  return spaced
    .split(' ')
    .map(word => {
      const lower = word.toLowerCase();
      if (ACRONYMS.has(lower)) return lower === 'avg' ? 'Avg.' : lower.toUpperCase();
      if (lower === 'of' || lower === 'per' || lower === 'in' || lower === 'by') return lower;
      return word.charAt(0).toUpperCase() + word.slice(1).toLowerCase();
    })
    .join(' ')
    .replace(/^[a-z]/, c => c.toUpperCase());
}

function toFiniteNumber(val: unknown): number | null {
  if (typeof val === 'number' && Number.isFinite(val)) return val;
  if (typeof val === 'string' && /^[-+]?\d+(?:\.\d+)?$/.test(val.trim())) {
    const parsed = Number(val);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function getMetricVisual(col: string, semType: SemanticType, numVal: number) {
  const lower = col.toLowerCase();
  if (semType === 'currency') {
    if (numVal < 0 || /\b(loss|losses|deficit)\b/.test(lower)) {
      return {
        Icon: TrendingDown,
        bg: 'bg-[#FEF2F2] dark:bg-[#F87171]/14',
        fg: 'text-[#DC2626] dark:text-[#F87171]',
        border: 'border-[#FECACA] dark:border-[#F87171]/35',
      };
    }
    if (/\b(profit|profits|gain|net_income|earnings)\b/.test(lower)) {
      return {
        Icon: TrendingUp,
        bg: 'bg-[#ECFDF5] dark:bg-[#34D399]/14',
        fg: 'text-[#059669] dark:text-[#34D399]',
        border: 'border-[#A7F3D0] dark:border-[#34D399]/35',
      };
    }
    return {
      Icon: Coins,
      bg: 'bg-[#EFF6FF] dark:bg-[#60A5FA]/15',
      fg: 'text-[#2563EB] dark:text-[#60A5FA]',
      border: 'border-[#BFDBFE] dark:border-[#60A5FA]/35',
    };
  }
  if (semType === 'percentage' || semType === 'percentage_fraction') {
    return {
      Icon: Percent,
      bg: 'bg-[#F0F9FF] dark:bg-[#38BDF8]/14',
      fg: 'text-[#0284C7] dark:text-[#38BDF8]',
      border: 'border-[#BAE6FD] dark:border-[#38BDF8]/35',
    };
  }
  if (semType === 'count') {
    return {
      Icon: Hash,
      bg: 'bg-[#EEF2FF] dark:bg-[#818CF8]/15',
      fg: 'text-[#4F46E5] dark:text-[#A5B4FC]',
      border: 'border-[#C7D2FE] dark:border-[#818CF8]/35',
    };
  }
  if (semType === 'ratio') {
    return {
      Icon: Activity,
      bg: 'bg-[#F5F3FF] dark:bg-[#A78BFA]/15',
      fg: 'text-[#7C3AED] dark:text-[#C4B5FD]',
      border: 'border-[#DDD6FE] dark:border-[#A78BFA]/35',
    };
  }
  return {
    Icon: BarChart3,
    bg: 'bg-[#F8FAFC] dark:bg-[#1E2D47]',
    fg: 'text-[#475569] dark:text-[#CBD5E1]',
    border: 'border-[#E2E8F0] dark:border-[#384B66]',
  };
}

/**
 * Dynamically renders Swiss Grid KPI summary cards when a query result represents
 * a single-row summary with 1–6 non-identifier numeric metrics.
 */
export default function KpiCards({ result }: Props) {
  if (result.metadata || result.clarification?.questions?.length) return null;
  const rows = result.display_rows ?? result.rows;
  if (!rows || rows.length !== 1) return null;

  const row = rows[0];
  if (!row) return null;

  const columns = result.columns?.length ? result.columns : Object.keys(row);
  const metrics: Array<{
    col: string;
    label: string;
    formatted: string;
    exactFormatted: string;
    semType: SemanticType;
    numVal: number;
  }> = [];
  const contextDimensions: Array<{ label: string; value: string }> = [];

  for (const col of columns) {
    const raw = row[col];
    if (raw === null || raw === undefined || raw === '') continue;
    const sem = inferSemantic(col, result.column_semantics?.[col]);

    if (
      sem.type === 'identifier' ||
      sem.type === 'date' ||
      sem.type === 'timestamp' ||
      sem.type === 'boolean'
    ) {
      continue;
    }

    const numVal = toFiniteNumber(raw);
    if (numVal !== null) {
      const useCompact = sem.type === 'currency' && Math.abs(numVal) >= 100_000;
      const formatted = formatValue(raw, sem, {
        surface: 'answer',
        compact: useCompact,
      });
      const exactFormatted = formatExactValue(raw, sem);
      metrics.push({
        col,
        label: humanizeColumn(col),
        formatted,
        exactFormatted,
        semType: sem.type,
        numVal,
      });
    } else if (typeof raw === 'string' && raw.trim().length > 0 && raw.trim().length <= 64) {
      contextDimensions.push({
        label: humanizeColumn(col),
        value: raw.trim(),
      });
    }
  }

  if (metrics.length === 0 || metrics.length > 6) return null;

  const gridClass =
    metrics.length === 1
      ? 'grid-cols-1 sm:max-w-xs'
      : metrics.length === 2
        ? 'grid-cols-1 sm:grid-cols-2'
        : 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3';

  const entitySubtitle =
    contextDimensions.length === 1 ? contextDimensions[0].value : undefined;

  return (
    <div className="mt-4" data-testid="kpi-cards">
      <div className={`grid gap-3 ${gridClass}`}>
        {metrics.map(metric => {
          const { Icon, bg, fg, border } = getMetricVisual(
            metric.col,
            metric.semType,
            metric.numVal,
          );
          return (
            <div
              key={metric.col}
              className="flex items-start justify-between gap-3 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC]/70 p-3.5 transition-colors hover:border-[#CBD5E1] hover:bg-white dark:border-[#29384F] dark:bg-[#111C31] dark:hover:border-[#384B66] dark:hover:bg-[#1E2D47]"
            >
              <div className="min-w-0 flex-1">
                <div className="truncate text-[11px] font-semibold uppercase tracking-[0.05em] text-[#64748B] dark:text-[#94A3B8]">
                  {metric.label}
                </div>
                <div
                  title={metric.exactFormatted !== metric.formatted ? `Exact value: ${metric.exactFormatted}` : metric.formatted}
                  className="mt-1.5 truncate font-display text-lg font-bold tracking-tight text-[#111827] tabular-nums dark:text-[#F1F5F9] sm:text-[19px]"
                >
                  {metric.formatted}
                </div>
                {entitySubtitle && (
                  <div className="mt-1 truncate text-[11px] font-medium text-[#64748B] dark:text-[#94A3B8]">
                    {entitySubtitle}
                  </div>
                )}
              </div>
              <div
                className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border ${border} ${bg} ${fg}`}
              >
                <Icon size={15} />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
