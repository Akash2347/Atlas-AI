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
  const fields = useMemo(
    () => getPivotFields(rows, result.column_semantics),
    [rows, result.column_semantics],
  );
  const [rowChoice, setRowChoice] = useState('');
  const [columnChoice, setColumnChoice] = useState<string | null>(null);
  const [measureChoice, setMeasureChoice] = useState('');
  const [aggregation, setAggregation] = useState<PivotAggregation>('sum');
  const [showRowTotals, setShowRowTotals] = useState(true);
  const [showColumnTotals, setShowColumnTotals] = useState(true);

  const rowField = fields.dimensions.includes(rowChoice) ? rowChoice : fields.dimensions[0] || '';
  const defaultColumnField = fields.dimensions.find(c => c !== rowField) || '';
  const columnField =
    columnChoice === ''
      ? ''
      : columnChoice && fields.dimensions.includes(columnChoice) && columnChoice !== rowField
        ? columnChoice
        : defaultColumnField;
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
    if (!rowField || !measureField || (columnField && rowField === columnField)) return null;
    return buildPivot(rows, rowField, columnField, measureField, aggregation);
  }, [rows, rowField, columnField, measureField, aggregation]);

  if (fields.dimensions.length < 1 || !fields.measures.length) {
    return (
      <div className="p-5 text-sm text-[#3E4A63] dark:text-[#C7CEDE]">
        This result needs at least one categorical/grouping column and one numeric measure to create a
        pivot table. The original Table view is still available.
      </div>
    );
  }

  function swap() {
    if (!columnField) return;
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
    'w-full min-w-0 rounded-lg border border-[#B8AF9D] bg-white px-2.5 py-1.5 text-xs font-medium text-[#14213D] outline-none transition-colors focus:border-[#14213D] focus:ring-2 focus:ring-[#14213D]/15 dark:border-[#293961] dark:bg-[#18264A] dark:text-[#FAF7F2] dark:focus:border-[#EEC067] dark:focus:ring-[#EEC067]/20';

  return (
    <div className="bg-white dark:bg-[#18264A]">
      <div className="grid grid-cols-2 gap-3 border-b border-[#D4CCBC] bg-[#FCF9F4] px-4 py-3.5 dark:border-[#293961] dark:bg-[#0F1833] sm:px-5 md:grid-cols-[1fr_1fr_1fr_1fr_auto]">
        <label className="block text-[11px] font-semibold text-[#3E4A63] dark:text-[#C7CEDE]">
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

        <label className="block text-[11px] font-semibold text-[#3E4A63] dark:text-[#C7CEDE]">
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
            <option value="">None (1D summary)</option>
          </select>
        </label>

        <label className="block text-[11px] font-semibold text-[#3E4A63] dark:text-[#C7CEDE]">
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

        <label className="block text-[11px] font-semibold text-[#3E4A63] dark:text-[#C7CEDE]">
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
            className="icon-button border border-[#B8AF9D] bg-white dark:border-[#3B4F82] dark:bg-[#18264A]"
          >
            <ArrowLeftRight size={15} />
          </button>
          <button
            type="button"
            title="Export pivot as CSV"
            aria-label="Export pivot CSV"
            onClick={exportPivot}
            className="icon-button border border-[#B8AF9D] bg-white dark:border-[#3B4F82] dark:bg-[#18264A]"
          >
            <Download size={15} />
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-[#D4CCBC] bg-white px-4 py-2.5 text-xs text-[#3E4A63] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] sm:px-5">
        <label className="flex items-center gap-2 font-medium">
          <input
            type="checkbox"
            checked={showRowTotals}
            onChange={e => setShowRowTotals(e.target.checked)}
            className="accent-[#14213D] dark:accent-[#EEC067]"
          />
          Total column
        </label>
        <label className="flex items-center gap-2 font-medium">
          <input
            type="checkbox"
            checked={showColumnTotals}
            onChange={e => setShowColumnTotals(e.target.checked)}
            className="accent-[#14213D] dark:accent-[#EEC067]"
          />
          Total row
        </label>
        <span className="ml-auto tabular-nums text-[#3E4A63] dark:text-[#C7CEDE]">
          {pivot?.rowLabels.length || 0} × {pivot?.columnLabels.length || 0} pivot cells
        </span>
      </div>

      {pivot && (
        <div className={cn('overflow-auto', fullscreen ? 'max-h-[calc(100vh-300px)]' : 'max-h-[420px]')}>
          <table className="w-full min-w-[420px] border-collapse text-right text-xs">
            <thead className="sticky top-0 z-10 bg-[#FCF9F4] dark:bg-[#0F1833]">
              <tr>
                <th
                  scope="col"
                  className="sticky left-0 z-20 whitespace-nowrap border-b border-[#D4CCBC] bg-[#FCF9F4] px-4 py-2.5 text-left font-bold text-[#3B4D48] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#FAF7F2]"
                >
                  {human(rowField)}
                </th>
                {pivot.columnLabels.map((label, j) => (
                  <th
                    key={j}
                    scope="col"
                    className="whitespace-nowrap border-b border-[#D4CCBC] px-4 py-2.5 font-semibold text-[#3E4A63] dark:border-[#293961] dark:text-[#C7CEDE]"
                  >
                    {label}
                  </th>
                ))}
                {showRowTotals && (
                  <th
                    scope="col"
                    className="whitespace-nowrap border-b border-[#B6C6F2] bg-[#D9E2FF] px-4 py-2.5 font-semibold text-[#1E3159] dark:border-[#2E457D] dark:bg-[#1E2F5A] dark:text-[#EEC067]"
                  >
                    Total
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F6F2EA] dark:divide-[#293961]/70">
              {pivot.rowLabels.map((label, i) => (
                <tr
                  key={i}
                  className="group transition-colors hover:bg-[#FCF9F4] dark:hover:bg-[#20315C]/70"
                >
                  <th
                    scope="row"
                    className="sticky left-0 whitespace-nowrap border-r border-[#F6F2EA] bg-white px-4 py-2.5 text-left font-semibold text-[#14213D] group-hover:bg-[#FCF9F4] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#FAF7F2] dark:group-hover:bg-[#20315C]"
                  >
                    {label}
                  </th>
                  {pivot.values[i].map((v, j) => (
                    <td
                      key={j}
                      className="whitespace-nowrap px-4 py-2.5 tabular-nums text-[#3B4D48] dark:text-[#C7CEDE]"
                    >
                      {cellText(v)}
                    </td>
                  ))}
                  {showRowTotals && (
                    <td className="whitespace-nowrap bg-[#D9E2FF]/60 px-4 py-2.5 font-semibold tabular-nums text-[#1E3159] dark:bg-[#1E2F5A]/70 dark:text-[#EEC067]">
                      {cellText(pivot.rowTotals[i])}
                    </td>
                  )}
                </tr>
              ))}
              {showColumnTotals && (
                <tr className="border-t border-[#B8AF9D] bg-[#D9E2FF]/70 font-semibold dark:border-[#3B4F82] dark:bg-[#20315C]">
                  <th
                    scope="row"
                    className="sticky left-0 bg-[#D9E2FF] px-4 py-2.5 text-left text-[#1E3159] dark:bg-[#20315C] dark:text-[#EEC067]"
                  >
                    Total
                  </th>
                  {pivot.columnTotals.map((v, j) => (
                    <td
                      key={j}
                      className="whitespace-nowrap px-4 py-2.5 tabular-nums text-[#1E3159] dark:text-[#EEC067]"
                    >
                      {cellText(v)}
                    </td>
                  ))}
                  {showRowTotals && (
                    <td className="whitespace-nowrap bg-[#C7D4FA] px-4 py-2.5 tabular-nums text-[#1E3159] dark:bg-[#1E2F5A] dark:text-[#FAF7F2]">
                      {cellText(pivot.grandTotal)}
                    </td>
                  )}
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      <div className="space-y-1 border-t border-[#D4CCBC] bg-[#FCF9F4] px-4 py-3 text-[11px] text-[#3E4A63] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE] sm:px-5">
        {result.truncated && (
          <div className="flex items-start gap-2 text-[#A97928] dark:text-[#D6A85C]">
            <Info size={14} className="mt-0.5 shrink-0" />
            Partial result: pivot totals include only the rows returned, not necessarily the entire
            database.
          </div>
        )}
        {pivot && pivot.duplicatePairs > 0 && (
          <div className="flex items-start gap-2">
            <Info size={14} className="mt-0.5 shrink-0 text-[#14213D] dark:text-[#EEC067]" />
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
