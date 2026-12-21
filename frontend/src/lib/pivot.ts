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

type SemanticHint = { type?: string } | undefined;

const DIMENSION_NAME_RE =
  /(?:^|_)(?:year|yr|quarter|qtr|month|month_num|week|day|fy|fiscal_year|id|code|no|num|floor|tower|phase|tier|rank|status_code|zip|postal)(?:$|_)/i;

const keyOf = (v: unknown): string => JSON.stringify([typeof v, v ?? null]);
export const pivotLabel = (v: unknown): string => (v === null || v === undefined ? '(Blank)' : String(v));

/** Parse finite numbers from both JS numbers and numeric SQL strings (e.g. MSSQL DECIMAL). */
export function toPivotNumber(v: unknown): number | null {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v === 'string') {
    const trimmed = v.trim().replace(/,/g, '');
    if (!trimmed || !/^[-+]?\d+(?:\.\d+)?$/.test(trimmed)) return null;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export function getPivotFields(
  rows: SourceRow[],
  columnSemantics?: Record<string, SemanticHint>,
) {
  const columns = Array.from(new Set(rows.flatMap(row => Object.keys(row))));
  const numericCols = columns.filter(name => {
    const populated = rows.map(row => row[name]).filter(v => v !== null && v !== undefined && v !== '');
    return populated.length > 0 && populated.every(v => toPivotNumber(v) !== null);
  });

  // Separate genuine numeric measures from discrete numeric dimensions (year, quarter, IDs, codes)
  const numericDimensions = new Set<string>();
  for (const name of numericCols) {
    const semType = columnSemantics?.[name]?.type;
    if (semType === 'identifier' || semType === 'date') {
      numericDimensions.add(name);
      continue;
    }
    if (DIMENSION_NAME_RE.test(name) && numericCols.length > 1) {
      numericDimensions.add(name);
    }
  }

  const measures = numericCols.filter(name => !numericDimensions.has(name));
  // Fallback: if every numeric column was flagged as a dimension, keep the last numeric column as measure
  if (measures.length === 0 && numericCols.length > 0) {
    const fallbackMeasure = numericCols[numericCols.length - 1];
    numericDimensions.delete(fallbackMeasure);
    measures.push(fallbackMeasure);
  }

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

export function buildPivot(
  rows: SourceRow[],
  rowField: string,
  columnField: string,
  measureField: string,
  aggregation: PivotAggregation,
): PivotResult {
  if (!rowField || !measureField || (columnField && rowField === columnField)) {
    throw new Error('Choose a row dimension, optional distinct column dimension, and numeric measure.');
  }
  const isOneDimensional = !columnField;
  const rowMap = new Map<string, { label: string; group: Accumulator }>();
  const colMap = new Map<string, { label: string; group: Accumulator }>();
  const cells = new Map<string, Map<string, Accumulator>>();
  const grand = acc();
  let duplicatePairs = 0;
  let skippedValues = 0;

  for (const record of rows) {
    const num = toPivotNumber(record[measureField]);
    if (num === null) {
      skippedValues++;
      continue;
    }
    const rk = keyOf(record[rowField]);
    const ck = isOneDimensional ? '__summary__' : keyOf(record[columnField]);
    const colLabel = isOneDimensional ? 'Value' : pivotLabel(record[columnField]);

    if (!rowMap.has(rk)) rowMap.set(rk, { label: pivotLabel(record[rowField]), group: acc() });
    if (!colMap.has(ck)) colMap.set(ck, { label: colLabel, group: acc() });
    let colCells = cells.get(rk);
    if (!colCells) {
      colCells = new Map();
      cells.set(rk, colCells);
    }
    let cell = colCells.get(ck);
    if (cell) duplicatePairs++;
    else {
      cell = acc();
      colCells.set(ck, cell);
    }
    push(cell, num);
    push(rowMap.get(rk)!.group, num);
    push(colMap.get(ck)!.group, num);
    push(grand, num);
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
