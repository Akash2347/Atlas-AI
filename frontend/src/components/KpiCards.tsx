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

function valueAccentClass(col: string, semType: SemanticType, numVal: number): string {
  const lower = col.toLowerCase();
  if (semType === 'currency' && (numVal < 0 || /\b(loss|losses|deficit)\b/.test(lower))) {
    return 'text-[#C45151] dark:text-[#D97777]';
  }
  return 'text-[#172421] dark:text-[#F1F3F2]';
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
        {metrics.map(metric => (
          <div
            key={metric.col}
            className="rounded-xl border border-[#D8E2DD] bg-[#F4F7F6] px-4 py-3.5 transition-colors duration-150 hover:border-[#BCCBC4] hover:bg-white dark:border-[#292F30] dark:bg-[#101213] dark:hover:border-[#363E40] dark:hover:bg-[#101213]"
          >
            <div className="truncate text-xs font-medium text-[#485A55] dark:text-[#9AA3A0]">
              {metric.label}
            </div>
            <div
              title={
                metric.exactFormatted !== metric.formatted
                  ? `Exact value: ${metric.exactFormatted}`
                  : metric.formatted
              }
              className={`mt-1.5 truncate font-display text-xl font-semibold tracking-[-0.02em] tabular-nums ${valueAccentClass(
                metric.col,
                metric.semType,
                metric.numVal,
              )}`}
            >
              {metric.formatted}
            </div>
            {entitySubtitle && (
              <div className="mt-1 truncate text-[11px] text-[#485A55] dark:text-[#9AA3A0]">
                {entitySubtitle}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
