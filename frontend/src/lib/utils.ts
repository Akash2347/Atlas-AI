import { clsx } from 'clsx';
import type { ResultData } from './api';
export const cn = clsx;
export function initials(name: string) { return name.trim().split(/\s+/).slice(0, 2).map(part => part[0]?.toUpperCase()).join('') || 'U'; }
export function dateLabel(value: string) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}
const LABEL_ACRONYMS: Record<string, string> = {
  id: 'ID', sql: 'SQL', kpi: 'KPI', roi: 'ROI', arpu: 'ARPU', arr: 'ARR', mrr: 'MRR',
  gmv: 'GMV', ebitda: 'EBITDA', cogs: 'COGS', yoy: 'YoY', mom: 'MoM', qoq: 'QoQ',
  usd: 'USD', inr: 'INR', eur: 'EUR', gbp: 'GBP', avg: 'Avg', pct: '%',
};
export function human(name: string) {
  const spaced = String(name || '')
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  if (!spaced) return String(name || '');
  return spaced
    .split(' ')
    .map(w => {
      const lower = w.toLowerCase();
      if (LABEL_ACRONYMS[lower]) return LABEL_ACRONYMS[lower];
      return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
    })
    .join(' ');
}
export function prettyNumber(value: number) { return new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(value); }
export function downloadCsv(result: ResultData, filename = 'atlas-result.csv') {
  if (!result?.rows?.length) return;
  const columns = Array.from(new Set(result.rows.flatMap(row => Object.keys(row))));
  const quote = (value: unknown) => {
    let text = value == null ? '' : String(value);
    // Spreadsheet formula-injection protection applies to text only; real
    // numbers (including negatives) must stay numeric in the exported file.
    if (typeof value !== 'number' && /^[\s]*[=+@\-]/.test(text)) text = "'" + text;
    return `"${text.replace(/"/g, '""')}"`;
  };
  const contents = [columns.map(quote).join(','), ...result.rows.map(row => columns.map(col => quote(row[col])).join(','))].join('\r\n');
  const url = URL.createObjectURL(new Blob(['\uFEFF' + contents], { type: 'text/csv;charset=utf-8' }));
  const anchor = document.createElement('a'); anchor.href = url; anchor.download = filename; anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}
