import { useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Search } from 'lucide-react';
import type { DashboardWidget } from '../../lib/api';
import { formatExactValue, formatMetricLabel, formatValue, inferSemantic } from '../../utils/format_number';

type Props = {
  widget: DashboardWidget;
  onDrilldown?: (column: string, value: unknown) => void;
};

export default function DashboardTableWidget({ widget, onDrilldown }: Props) {
  const rows = widget.display_rows ?? widget.rows ?? [];
  const columns = widget.columns?.length ? widget.columns : rows[0] ? Object.keys(rows[0]) : [];
  const isConverted = Boolean(
    widget.currency_conversion?.conversions &&
      Object.values(widget.currency_conversion.conversions).some(
        c => c.provider && c.provider !== 'identity',
      ),
  );
  const conversionUnavailable = Boolean(
    (widget.limitations ?? []).some(lim => /conversion|exchange rate/i.test(lim)),
  );
  const [sort, setSort] = useState<{ key: string; desc: boolean } | null>(null);
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const pageSize = 8;

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    let list = needle
      ? rows.filter(r => columns.some(c => String(r[c] ?? '').toLowerCase().includes(needle)))
      : [...rows];
    if (sort) {
      list.sort((a, b) => {
        const av = a[sort.key];
        const bv = b[sort.key];
        if (av === bv) return 0;
        if (av === null || av === undefined) return 1;
        if (bv === null || bv === undefined) return -1;
        if (typeof av === 'number' && typeof bv === 'number') {
          return sort.desc ? bv - av : av - bv;
        }
        return sort.desc ? String(bv).localeCompare(String(av)) : String(av).localeCompare(String(bv));
      });
    }
    return list;
  }, [rows, columns, query, sort]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  const pageRows = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const drillCol = widget.drilldown?.enabled ? widget.drilldown.dimension || columns[0] : null;

  function toggleSort(col: string) {
    setSort(prev => (prev?.key === col ? { key: col, desc: !prev.desc } : { key: col, desc: true }));
    setPage(1);
  }

  return (
    <div className="flex flex-col gap-2" data-testid={`table-widget-${widget.id}`}>
      {rows.length > 5 && (
        <div className="relative">
          <Search size={13} className="pointer-events-none absolute left-2.5 top-2 text-[#6E778C]" />
          <input
            type="text"
            value={query}
            onChange={e => {
              setQuery(e.target.value);
              setPage(1);
            }}
            placeholder="Filter table rows..."
            className="w-full rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] py-1 pl-8 pr-3 text-xs text-[#14213D] placeholder-[#6E778C] focus:border-[#14213D] focus:bg-white focus:outline-none dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#FAF7F2]"
          />
        </div>
      )}

      <div className="overflow-x-auto rounded-lg border border-[#D4CCBC] dark:border-[#2C3038]">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="bg-[#FCF9F4] text-[11px] font-semibold text-[#3E4A63] dark:bg-[#141619] dark:text-[#C5C9D0]">
            <tr>
              {columns.map(col => (
                <th key={col} className="whitespace-nowrap border-b border-[#D4CCBC] px-2.5 py-2 dark:border-[#2C3038]">
                  <button
                    type="button"
                    onClick={() => toggleSort(col)}
                    className="inline-flex items-center gap-1 hover:text-[#14213D] dark:hover:text-[#FAF7F2]"
                  >
                    <span>{formatMetricLabel(col, widget.column_semantics?.[col], isConverted)}</span>
                    {sort?.key === col ? (
                      sort.desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />
                    ) : (
                      <ArrowUpDown size={10} className="opacity-50" />
                    )}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
            {pageRows.map((row, rIdx) => (
              <tr
                key={rIdx}
                className="transition-colors hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]/60"
              >
                {columns.map(col => {
                  const raw = row[col];
                  const sem = inferSemantic(col, widget.column_semantics?.[col]);
                  const formatted = formatValue(raw, sem, { surface: 'dashboard_table' });
                  const exact = formatExactValue(raw, sem);
                  const exactHint = exact !== formatted ? `Exact value: ${exact}` : undefined;
                  const canDrill = Boolean(onDrilldown && drillCol === col && raw !== null && raw !== undefined && raw !== '');
                  return (
                    <td
                      key={col}
                      title={!canDrill ? exactHint : undefined}
                      className="whitespace-nowrap px-2.5 py-1.5 text-[#14213D] tabular-nums dark:text-[#C5C9D0]"
                    >
                      {canDrill ? (
                        <button
                          type="button"
                          onClick={() => onDrilldown?.(col, raw)}
                          className="font-medium text-[#14213D] underline-offset-2 hover:underline dark:text-[#EEC067]"
                          title={exactHint ? `${exactHint} — Click to drill down` : 'Click to drill down'}
                        >
                          {formatted}
                        </button>
                      ) : (
                        formatted
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {conversionUnavailable && (
        <div
          role="status"
          className="rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-2.5 py-1.5 text-[11px] text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]"
        >
          Exchange-rate conversion unavailable; original source currency values are displayed.
        </div>
      )}

      {totalPages > 1 && (
        <div className="flex items-center justify-between text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
          <span>
            Showing {(currentPage - 1) * pageSize + 1}–{Math.min(currentPage * pageSize, filtered.length)} of {filtered.length}
          </span>
          <div className="flex items-center gap-1">
            <button
              type="button"
              disabled={currentPage <= 1}
              onClick={() => setPage(p => Math.max(1, p - 1))}
              className="rounded border border-[#D4CCBC] p-1 hover:bg-[#FCF9F4] disabled:opacity-40 dark:border-[#2C3038] dark:hover:bg-[#24272D]"
            >
              <ChevronLeft size={12} />
            </button>
            <span className="px-1.5 font-medium">
              {currentPage}/{totalPages}
            </span>
            <button
              type="button"
              disabled={currentPage >= totalPages}
              onClick={() => setPage(p => Math.min(totalPages, p + 1))}
              className="rounded border border-[#D4CCBC] p-1 hover:bg-[#FCF9F4] disabled:opacity-40 dark:border-[#2C3038] dark:hover:bg-[#24272D]"
            >
              <ChevronRight size={12} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
