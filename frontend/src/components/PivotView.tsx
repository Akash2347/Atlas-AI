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
      <div className="p-5 text-sm text-[#687873] dark:text-[#A3AAAD]">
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
    'w-full min-w-0 rounded-lg border border-[#CBD6D1] bg-white px-2.5 py-1.5 text-xs font-medium text-[#172421] outline-none transition-colors focus:border-[#0D9B78] focus:ring-2 focus:ring-[#0D9B78]/15 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#F1F3F2] dark:focus:border-[#55BFA3] dark:focus:ring-[#55BFA3]/20';

  return (
    <div className="bg-white dark:bg-[#151819]">
      <div className="grid grid-cols-2 gap-3 border-b border-[#E1E8E5] bg-[#F7F9F8] px-4 py-3.5 dark:border-[#292F30] dark:bg-[#101213] sm:px-5 md:grid-cols-[1fr_1fr_1fr_1fr_auto]">
        <label className="block text-[11px] font-semibold text-[#687873] dark:text-[#C8CFD1]">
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

        <label className="block text-[11px] font-semibold text-[#687873] dark:text-[#C8CFD1]">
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

        <label className="block text-[11px] font-semibold text-[#687873] dark:text-[#C8CFD1]">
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

        <label className="block text-[11px] font-semibold text-[#687873] dark:text-[#C8CFD1]">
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
            className="icon-button border border-[#CBD6D1] bg-white dark:border-[#363E40] dark:bg-[#151819]"
          >
            <ArrowLeftRight size={15} />
          </button>
          <button
            type="button"
            title="Export pivot as CSV"
            aria-label="Export pivot CSV"
            onClick={exportPivot}
            className="icon-button border border-[#CBD6D1] bg-white dark:border-[#363E40] dark:bg-[#151819]"
          >
            <Download size={15} />
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-[#E1E8E5] bg-white px-4 py-2.5 text-xs text-[#687873] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] sm:px-5">
        <label className="flex items-center gap-2 font-medium">
          <input
            type="checkbox"
            checked={showRowTotals}
            onChange={e => setShowRowTotals(e.target.checked)}
            className="accent-[#0D9B78] dark:accent-[#55BFA3]"
          />
          Total column
        </label>
        <label className="flex items-center gap-2 font-medium">
          <input
            type="checkbox"
            checked={showColumnTotals}
            onChange={e => setShowColumnTotals(e.target.checked)}
            className="accent-[#0D9B78] dark:accent-[#55BFA3]"
          />
          Total row
        </label>
        <span className="ml-auto tabular-nums text-[#687873] dark:text-[#A3AAAD]">
          {pivot?.rowLabels.length || 0} × {pivot?.columnLabels.length || 0} pivot cells
        </span>
      </div>

      {pivot && (
        <div className={cn('overflow-auto', fullscreen ? 'max-h-[calc(100vh-300px)]' : 'max-h-[420px]')}>
          <table className="w-full min-w-[420px] border-collapse text-right text-xs">
            <thead className="sticky top-0 z-10 bg-[#F7F9F8] dark:bg-[#101213]">
              <tr>
                <th
                  scope="col"
                  className="sticky left-0 z-20 whitespace-nowrap border-b border-[#E1E8E5] bg-[#F7F9F8] px-4 py-2.5 text-left font-bold text-[#3B4D48] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#F2F4F5]"
                >
                  {human(rowField)}
                </th>
                {pivot.columnLabels.map((label, j) => (
                  <th
                    key={j}
                    scope="col"
                    className="whitespace-nowrap border-b border-[#E1E8E5] px-4 py-2.5 font-semibold text-[#687873] dark:border-[#292F30] dark:text-[#C8CFD1]"
                  >
                    {label}
                  </th>
                ))}
                {showRowTotals && (
                  <th
                    scope="col"
                    className="whitespace-nowrap border-b border-[#B7E4D6] bg-[#E6F5F0] px-4 py-2.5 font-semibold text-[#0A8265] dark:border-[#28453E] dark:bg-[#192B27] dark:text-[#55BFA3]"
                  >
                    Total
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F5F3] dark:divide-[#292F30]/70">
              {pivot.rowLabels.map((label, i) => (
                <tr
                  key={i}
                  className="group transition-colors hover:bg-[#F7F9F8] dark:hover:bg-[#1B1F20]/70"
                >
                  <th
                    scope="row"
                    className="sticky left-0 whitespace-nowrap border-r border-[#F1F5F3] bg-white px-4 py-2.5 text-left font-semibold text-[#172421] group-hover:bg-[#F7F9F8] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#F2F4F5] dark:group-hover:bg-[#1B1F20]"
                  >
                    {label}
                  </th>
                  {pivot.values[i].map((v, j) => (
                    <td
                      key={j}
                      className="whitespace-nowrap px-4 py-2.5 tabular-nums text-[#3B4D48] dark:text-[#C8CFD1]"
                    >
                      {cellText(v)}
                    </td>
                  ))}
                  {showRowTotals && (
                    <td className="whitespace-nowrap bg-[#E6F5F0]/60 px-4 py-2.5 font-semibold tabular-nums text-[#0A8265] dark:bg-[#192B27]/70 dark:text-[#55BFA3]">
                      {cellText(pivot.rowTotals[i])}
                    </td>
                  )}
                </tr>
              ))}
              {showColumnTotals && (
                <tr className="border-t border-[#CBD6D1] bg-[#E6F5F0]/70 font-semibold dark:border-[#363E40] dark:bg-[#1B1F20]">
                  <th
                    scope="row"
                    className="sticky left-0 bg-[#E6F5F0] px-4 py-2.5 text-left text-[#0A8265] dark:bg-[#1B1F20] dark:text-[#55BFA3]"
                  >
                    Total
                  </th>
                  {pivot.columnTotals.map((v, j) => (
                    <td
                      key={j}
                      className="whitespace-nowrap px-4 py-2.5 tabular-nums text-[#0A8265] dark:text-[#55BFA3]"
                    >
                      {cellText(v)}
                    </td>
                  ))}
                  {showRowTotals && (
                    <td className="whitespace-nowrap bg-[#D1EFE5] px-4 py-2.5 tabular-nums text-[#0A8265] dark:bg-[#192B27] dark:text-[#F1F3F2]">
                      {cellText(pivot.grandTotal)}
                    </td>
                  )}
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      <div className="space-y-1 border-t border-[#E1E8E5] bg-[#F7F9F8] px-4 py-3 text-[11px] text-[#687873] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#A3AAAD] sm:px-5">
        {result.truncated && (
          <div className="flex items-start gap-2 text-[#A97928] dark:text-[#D6A85C]">
            <Info size={14} className="mt-0.5 shrink-0" />
            Partial result: pivot totals include only the rows returned, not necessarily the entire
            database.
          </div>
        )}
        {pivot && pivot.duplicatePairs > 0 && (
          <div className="flex items-start gap-2">
            <Info size={14} className="mt-0.5 shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />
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
