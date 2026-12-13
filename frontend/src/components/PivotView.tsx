import { useMemo, useState } from 'react';
import { ArrowLeftRight, Download, Info } from 'lucide-react';
import type { ResultData } from '../lib/api';
import { buildPivot, getPivotFields, type PivotAggregation } from '../lib/pivot';
import { cn, downloadCsv, human } from '../lib/utils';
import { formatValue, inferSemantic } from '../utils/format_number';

type PivotViewProps = {
  result: NonNullable<ResultData>;
  fullscreen?: boolean;
};

export default function PivotView({ result, fullscreen = false }: PivotViewProps) {
  const rows = result.display_rows || result.rows || [];
  const fields = useMemo(() => getPivotFields(rows), [rows]);
  const [rowChoice, setRowChoice] = useState('');
  const [columnChoice, setColumnChoice] = useState('');
  const [measureChoice, setMeasureChoice] = useState('');
  const [aggregation, setAggregation] = useState<PivotAggregation>('sum');
  const [showRowTotals, setShowRowTotals] = useState(true);
  const [showColumnTotals, setShowColumnTotals] = useState(true);

  const rowField = fields.dimensions.includes(rowChoice) ? rowChoice : fields.dimensions[0] || '';
  const columnField =
    fields.dimensions.includes(columnChoice) && columnChoice !== rowField
      ? columnChoice
      : fields.dimensions.find(c => c !== rowField) || '';
  const measureField = fields.measures.includes(measureChoice)
    ? measureChoice
    : fields.measures[0] || '';

  const cellText = (v: number | null) =>
    v == null
      ? '—'
      : formatValue(v, inferSemantic(measureField, result.column_semantics?.[measureField]), {
          surface: 'table',
        });

  const pivot = useMemo(() => {
    if (!rowField || !columnField || !measureField || rowField === columnField) return null;
    return buildPivot(rows, rowField, columnField, measureField, aggregation);
  }, [rows, rowField, columnField, measureField, aggregation]);

  if (fields.dimensions.length < 2 || !fields.measures.length) {
    return (
      <div className="p-5 text-sm text-[#64748B] dark:text-[#94A3B8]">
        This result needs at least two categorical columns and one numeric measure to create a 2D
        pivot table. The original Table view is still available.
      </div>
    );
  }

  function swap() {
    setRowChoice(columnField);
    setColumnChoice(rowField);
  }

  function exportPivot() {
    if (!pivot) return;
    const headers = [rowField, ...pivot.columnLabels, ...(showRowTotals ? ['Total'] : [])];
    const output = pivot.rowLabels.map((label, i) => {
      const entry: Record<string, string | number | null> = { [rowField]: label };
      pivot.columnLabels.forEach((_, j) => {
        entry[headers[j + 1]] = pivot.values[i][j];
      });
      if (showRowTotals) entry.Total = pivot.rowTotals[i];
      return entry;
    });
    if (showColumnTotals) {
      const total: Record<string, string | number | null> = { [rowField]: 'Total' };
      pivot.columnLabels.forEach((_, j) => {
        total[headers[j + 1]] = pivot.columnTotals[j];
      });
      if (showRowTotals) total.Total = pivot.grandTotal;
      output.push(total);
    }
    downloadCsv({ rows: output, row_count: output.length, truncated: result.truncated }, 'atlas-pivot.csv');
  }

  const controlClass =
    'w-full min-w-0 rounded-lg border border-[#CBD5E1] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111827] outline-none transition-colors focus:border-[#2563EB] focus:ring-2 focus:ring-[#2563EB]/15 dark:border-[#384B66] dark:bg-[#172338] dark:text-[#F1F5F9] dark:focus:border-[#60A5FA] dark:focus:ring-[#60A5FA]/20';

  return (
    <div className="bg-white dark:bg-[#172338]">
      <div className="grid grid-cols-2 gap-3 border-b border-[#E2E8F0] bg-[#F8FAFC] px-4 py-3.5 dark:border-[#29384F] dark:bg-[#111C31] sm:px-5 md:grid-cols-[1fr_1fr_1fr_1fr_auto]">
        <label className="block text-[11px] font-semibold text-[#475569] dark:text-[#CBD5E1]">
          Rows
          <select
            aria-label="Pivot rows"
            className={`mt-1 ${controlClass}`}
            value={rowField}
            onChange={e => {
              const next = e.target.value;
              if (next === columnField) setColumnChoice(rowField);
              setRowChoice(next);
            }}
          >
            {fields.dimensions.map(name => (
              <option value={name} key={name}>
                {human(name)}
              </option>
            ))}
          </select>
        </label>

        <label className="block text-[11px] font-semibold text-[#475569] dark:text-[#CBD5E1]">
          Columns
          <select
            aria-label="Pivot columns"
            className={`mt-1 ${controlClass}`}
            value={columnField}
            onChange={e => {
              const next = e.target.value;
              if (next === rowField) setRowChoice(columnField);
              setColumnChoice(next);
            }}
          >
            {fields.dimensions
              .filter(name => name !== rowField)
              .map(name => (
                <option value={name} key={name}>
                  {human(name)}
                </option>
              ))}
          </select>
        </label>

        <label className="block text-[11px] font-semibold text-[#475569] dark:text-[#CBD5E1]">
          Measure
          <select
            aria-label="Pivot measure"
            className={`mt-1 ${controlClass}`}
            value={measureField}
            onChange={e => setMeasureChoice(e.target.value)}
          >
            {fields.measures.map(name => (
              <option value={name} key={name}>
                {human(name)}
              </option>
            ))}
          </select>
        </label>

        <label className="block text-[11px] font-semibold text-[#475569] dark:text-[#CBD5E1]">
          Aggregation
          <select
            aria-label="Pivot aggregation"
            className={`mt-1 ${controlClass}`}
            value={aggregation}
            onChange={e => setAggregation(e.target.value as PivotAggregation)}
          >
            <option value="sum">Sum</option>
            <option value="average">Average</option>
            <option value="count">Count (non-null)</option>
            <option value="min">Minimum</option>
            <option value="max">Maximum</option>
          </select>
        </label>

        <div className="col-span-2 flex items-end gap-1.5 md:col-span-1">
          <button
            type="button"
            title="Swap rows and columns"
            aria-label="Swap pivot axes"
            onClick={swap}
            className="icon-button border border-[#CBD5E1] bg-white dark:border-[#384B66] dark:bg-[#172338]"
          >
            <ArrowLeftRight size={15} />
          </button>
          <button
            type="button"
            title="Export pivot as CSV"
            aria-label="Export pivot CSV"
            onClick={exportPivot}
            className="icon-button border border-[#CBD5E1] bg-white dark:border-[#384B66] dark:bg-[#172338]"
          >
            <Download size={15} />
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-[#E2E8F0] bg-white px-4 py-2.5 text-xs text-[#475569] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1] sm:px-5">
        <label className="flex items-center gap-2 font-medium">
          <input
            type="checkbox"
            checked={showRowTotals}
            onChange={e => setShowRowTotals(e.target.checked)}
            className="accent-[#2563EB] dark:accent-[#60A5FA]"
          />
          Total column
        </label>
        <label className="flex items-center gap-2 font-medium">
          <input
            type="checkbox"
            checked={showColumnTotals}
            onChange={e => setShowColumnTotals(e.target.checked)}
            className="accent-[#2563EB] dark:accent-[#60A5FA]"
          />
          Total row
        </label>
        <span className="ml-auto tabular-nums text-[#64748B] dark:text-[#94A3B8]">
          {pivot?.rowLabels.length || 0} × {pivot?.columnLabels.length || 0} pivot cells
        </span>
      </div>

      {pivot && (
        <div className={cn('overflow-auto', fullscreen ? 'max-h-[calc(100vh-300px)]' : 'max-h-[420px]')}>
          <table className="w-full min-w-[420px] border-collapse text-right text-xs">
            <thead className="sticky top-0 z-10 bg-[#F8FAFC] dark:bg-[#111C31]">
              <tr>
                <th
                  scope="col"
                  className="sticky left-0 z-20 whitespace-nowrap border-b border-[#E2E8F0] bg-[#F8FAFC] px-4 py-2.5 text-left font-bold text-[#334155] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#F1F5F9]"
                >
                  {human(rowField)}
                </th>
                {pivot.columnLabels.map((label, j) => (
                  <th
                    key={j}
                    scope="col"
                    className="whitespace-nowrap border-b border-[#E2E8F0] px-4 py-2.5 font-semibold text-[#475569] dark:border-[#29384F] dark:text-[#CBD5E1]"
                  >
                    {label}
                  </th>
                ))}
                {showRowTotals && (
                  <th
                    scope="col"
                    className="whitespace-nowrap border-b border-[#BFDBFE] bg-[#EFF6FF] px-4 py-2.5 font-bold text-[#1D4ED8] dark:border-[#60A5FA]/35 dark:bg-[#1E2D47] dark:text-[#60A5FA]"
                  >
                    Total
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F5F9] dark:divide-[#29384F]/70">
              {pivot.rowLabels.map((label, i) => (
                <tr
                  key={i}
                  className="group transition-colors hover:bg-[#F8FAFC] dark:hover:bg-[#1E2D47]/70"
                >
                  <th
                    scope="row"
                    className="sticky left-0 whitespace-nowrap border-r border-[#F1F5F9] bg-white px-4 py-2.5 text-left font-semibold text-[#111827] group-hover:bg-[#F8FAFC] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#F1F5F9] dark:group-hover:bg-[#1E2D47]"
                  >
                    {label}
                  </th>
                  {pivot.values[i].map((v, j) => (
                    <td
                      key={j}
                      className="whitespace-nowrap px-4 py-2.5 tabular-nums text-[#334155] dark:text-[#E2E8F0]"
                    >
                      {cellText(v)}
                    </td>
                  ))}
                  {showRowTotals && (
                    <td className="whitespace-nowrap bg-[#EFF6FF]/60 px-4 py-2.5 font-semibold tabular-nums text-[#1E40AF] dark:bg-[#60A5FA]/12 dark:text-[#93C5FD]">
                      {cellText(pivot.rowTotals[i])}
                    </td>
                  )}
                </tr>
              ))}
              {showColumnTotals && (
                <tr className="border-t-2 border-[#CBD5E1] bg-[#EFF6FF]/70 font-bold dark:border-[#384B66] dark:bg-[#1E2D47]">
                  <th
                    scope="row"
                    className="sticky left-0 bg-[#EFF6FF] px-4 py-2.5 text-left text-[#1E3A8A] dark:bg-[#1E2D47] dark:text-[#93C5FD]"
                  >
                    Total
                  </th>
                  {pivot.columnTotals.map((v, j) => (
                    <td
                      key={j}
                      className="whitespace-nowrap px-4 py-2.5 tabular-nums text-[#1E3A8A] dark:text-[#93C5FD]"
                    >
                      {cellText(v)}
                    </td>
                  ))}
                  {showRowTotals && (
                    <td className="whitespace-nowrap bg-[#DBEAFE] px-4 py-2.5 tabular-nums text-[#1D4ED8] dark:bg-[#60A5FA]/25 dark:text-[#F1F5F9]">
                      {cellText(pivot.grandTotal)}
                    </td>
                  )}
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      <div className="space-y-1 border-t border-[#E2E8F0] bg-[#F8FAFC] px-4 py-3 text-[11px] text-[#64748B] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#94A3B8] sm:px-5">
        {result.truncated && (
          <div className="flex items-start gap-2 text-[#B45309] dark:text-[#FBBF24]">
            <Info size={14} className="mt-0.5 shrink-0" />
            Partial result: pivot totals include only the rows returned, not necessarily the entire
            database.
          </div>
        )}
        {pivot && pivot.duplicatePairs > 0 && (
          <div className="flex items-start gap-2">
            <Info size={14} className="mt-0.5 shrink-0 text-[#2563EB] dark:text-[#60A5FA]" />
            Some dimension pairs appear more than once. The selected aggregation combines those
            rows. Confirm that the measure is additive before using Sum.
          </div>
        )}
        {pivot && pivot.skippedValues > 0 && (
          <div>{pivot.skippedValues} rows with missing or non-numeric measure values were omitted.</div>
        )}
        {pivot && aggregation !== 'sum' && (
          <div>
            Totals use the selected {aggregation} aggregation across all contributing records, not
            the sum of displayed cells.
          </div>
        )}
        <div>
          — indicates a missing combination, not zero. Pivoting does not change the SQL query or
          original result.
        </div>
      </div>
    </div>
  );
}
