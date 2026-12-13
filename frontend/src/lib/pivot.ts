/** Dataset-agnostic cross-tabulation of already-returned query results. */
export type SourceRow = Record<string, string | number | boolean | null>;
export type PivotAggregation = 'sum' | 'average' | 'count' | 'min' | 'max';
export type PivotValue = number | null;

export type PivotResult = {
  rowLabels: string[];
  columnLabels: string[];
  values: PivotValue[][];
  rowTotals: PivotValue[];
  columnTotals: PivotValue[];
  grandTotal: PivotValue;
  duplicatePairs: number;
  skippedValues: number;
  observedCells: number;
};

const keyOf = (v: unknown): string => JSON.stringify([typeof v, v ?? null]);
export const pivotLabel = (v: unknown): string => v === null || v === undefined ? '(Blank)' : String(v);

export function getPivotFields(rows: SourceRow[]) {
  const columns = Array.from(new Set(rows.flatMap(row => Object.keys(row))));
  // Columns are measures only when all populated values are finite numbers.
  // This avoids incorrectly treating mixed-value identifiers as measures.
  const measures = columns.filter(name => {
    const populated = rows.map(row => row[name]).filter(v => v !== null && v !== undefined);
    return populated.length > 0 && populated.every(v => typeof v === 'number' && Number.isFinite(v));
  });
  const dimensions = columns.filter(name => !measures.includes(name));
  return { columns, measures, dimensions };
}

type Accumulator = { sum: number; count: number; min: number; max: number };
const acc = (): Accumulator => ({ sum: 0, count: 0, min: Infinity, max: -Infinity });
function push(group: Accumulator, value: number) {
  group.sum += value;
  group.count += 1;
  group.min = Math.min(group.min, value);
  group.max = Math.max(group.max, value);
}
function calc(group: Accumulator | undefined, aggregation: PivotAggregation): PivotValue {
  if (!group || group.count === 0) return null;
  if (aggregation === 'sum') return group.sum;
  if (aggregation === 'average') return group.sum / group.count;
  if (aggregation === 'min') return group.min;
  if (aggregation === 'max') return group.max;
  return group.count;
}

export function buildPivot(rows: SourceRow[], rowField: string, columnField: string, measureField: string, aggregation: PivotAggregation): PivotResult {
  if (!rowField || !columnField || rowField === columnField || !measureField) {
    throw new Error('Choose different row and column dimensions and a numeric measure.');
  }
  const rowMap = new Map<string, { label: string; group: Accumulator }>();
  const colMap = new Map<string, { label: string; group: Accumulator }>();
  const cells = new Map<string, Map<string, Accumulator>>();
  const grand = acc();
  let duplicatePairs = 0;
  let skippedValues = 0;
  for (const record of rows) {
    const raw = record[measureField];
    if (typeof raw !== 'number' || !Number.isFinite(raw)) {
      skippedValues++;
      continue;
    }
    const rk = keyOf(record[rowField]);
    const ck = keyOf(record[columnField]);
    if (!rowMap.has(rk)) rowMap.set(rk, { label: pivotLabel(record[rowField]), group: acc() });
    if (!colMap.has(ck)) colMap.set(ck, { label: pivotLabel(record[columnField]), group: acc() });
    let colCells = cells.get(rk);
    if (!colCells) { colCells = new Map(); cells.set(rk, colCells); }
    let cell = colCells.get(ck);
    if (cell) duplicatePairs++;
    else { cell = acc(); colCells.set(ck, cell); }
    push(cell, raw);
    push(rowMap.get(rk)!.group, raw);
    push(colMap.get(ck)!.group, raw);
    push(grand, raw);
  }
  const rEntries = [...rowMap.entries()];
  const cEntries = [...colMap.entries()];
  return {
    rowLabels: rEntries.map(([, value]) => value.label),
    columnLabels: cEntries.map(([, value]) => value.label),
    values: rEntries.map(([rk]) => cEntries.map(([ck]) => calc(cells.get(rk)?.get(ck), aggregation))),
    rowTotals: rEntries.map(([, value]) => calc(value.group, aggregation)),
    columnTotals: cEntries.map(([, value]) => calc(value.group, aggregation)),
    grandTotal: calc(grand, aggregation),
    duplicatePairs,
    skippedValues,
    observedCells: Array.from(cells.values()).reduce((sum, group) => sum + group.size, 0),
  };
}
