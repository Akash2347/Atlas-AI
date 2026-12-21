import { Component, Suspense, lazy, useEffect, useMemo, useState, type ReactNode } from 'react';
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  BarChart3,
  Check,
  CheckCircle2,
  Code2,
  Copy,
  Download,
  FileSpreadsheet,
  Grid3X3,
  LoaderCircle,
  Mail,
  Maximize2,
  Minimize2,
  Search,
  Table2,
} from 'lucide-react';
import { toast } from 'sonner';
import { api, type ResultData } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { compatibleCharts, type ChartType } from '../lib/chartContract';
import { prepareChartData } from '../lib/chartData';
import { getPivotFields } from '../lib/pivot';
import { cn, downloadCsv, human } from '../lib/utils';
import { formatValue, inferSemantic } from '../utils/format_number';
import PivotView from './PivotView';
import { Badge, SegmentedTabs } from './UI';

export { prepareChartData };

const LazyResponsiveChart = lazy(() => import('./ChartRenderer'));

const value = (x: unknown) => (typeof x === 'string' ? x : formatValue(x));

export class ChartErrorBoundary extends Component<{ children: ReactNode }, { error: boolean }> {
  state = { error: false };
  static getDerivedStateFromError() {
    return { error: true };
  }
  componentDidCatch(error: Error) {
    console.error(
      '[ATLAS][CHART][CHART_RENDER_FAILURE]',
      JSON.stringify({ error_type: error.name, reason: error.message }),
    );
  }
  render() {
    return this.state.error ? (
      <div className="chart-empty">
        <AlertCircle size={20} />
        <strong>Chart could not be rendered</strong>
        <span>Try another visualization type or return to the table.</span>
      </div>
    ) : (
      this.props.children
    );
  }
}

const PAGE_SIZE_OPTIONS = [25, 50, 100, 250];

export function formatDialectLabel(dialect?: string | null): string {
  const key = String(dialect || '').trim().toLowerCase();
  if (key === 'mssql' || key === 'tsql' || key === 'sqlserver') return 'SQL Server (T-SQL)';
  if (key === 'mysql') return 'MySQL';
  if (key === 'mariadb') return 'MariaDB';
  if (key === 'postgresql' || key === 'postgres') return 'PostgreSQL';
  if (key === 'sqlite') return 'SQLite';
  if (key === 'oracle') return 'Oracle';
  if (key === 'duckdb') return 'DuckDB';
  return key ? key.toUpperCase() : 'SQL';
}

export default function ResultView({
  result: initialResult,
  onEmail,
}: {
  result: NonNullable<ResultData>;
  onEmail?: () => void;
}) {
  const [result, setResult] = useState(initialResult);
  const [view, setView] = useState<'table' | 'pivot' | 'chart' | 'sql'>('table');
  const [sort, setSort] = useState<{ key: string; desc: boolean } | null>(null);
  const [chartType, setChartType] = useState<ChartType | null>(null);
  const [pageLoading, setPageLoading] = useState(false);
  const [pageError, setPageError] = useState('');
  const [fullscreen, setFullscreen] = useState(false);
  const [filterQuery, setFilterQuery] = useState('');
  const [clientPage, setClientPage] = useState(1);
  const [clientPageSize, setClientPageSize] = useState(50);
  const [copiedSql, setCopiedSql] = useState(false);

  useEffect(() => {
    setResult(initialResult);
    setChartType(null);
    setFilterQuery('');
    setClientPage(1);
    setView(initialResult.visualization?.recommended ? 'chart' : 'table');
  }, [initialResult]);

  useEffect(() => {
    if (!fullscreen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setFullscreen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [fullscreen]);

  const rows = result.display_rows || result.rows || [];
  const columns = useMemo(
    () =>
      rows.length ? Array.from(new Set(rows.flatMap(row => Object.keys(row)))) : result.columns || [],
    [rows, result.columns],
  );
  const semantics = useMemo(
    () =>
      Object.fromEntries(
        columns.map(column => [column, inferSemantic(column, result.column_semantics?.[column])]),
      ),
    [columns, result.column_semantics],
  );
  const numericColumnSet = useMemo(() => {
    const set = new Set<string>();
    for (const col of columns) {
      if (
        rows.some(
          row =>
            typeof row[col] === 'number' ||
            (typeof row[col] === 'string' && /^[-+]?\d+(?:\.\d+)?$/.test(String(row[col]).trim())),
        )
      ) {
        set.add(col);
      }
    }
    return set;
  }, [columns, rows]);

  const numbers = useMemo(
    () =>
      columns.filter(
        key => semantics[key]?.type !== 'identifier' && rows.some(row => typeof row[key] === 'number'),
      ),
    [columns, rows, semantics],
  );
  const categories = columns.filter(key => !numbers.includes(key));
  const options = compatibleCharts(numbers, categories);
  const recommendation = result.visualization?.recommended ? result.visualization : undefined;
  const recommended =
    options.find(x => x.type === recommendation?.chart_type)?.type || options[0]?.type || 'bar';
  const selected = chartType || recommended;
  const category =
    recommendation?.x_axis && categories.includes(recommendation.x_axis)
      ? recommendation.x_axis
      : categories[0] || '';
  const series = (recommendation?.series || [recommendation?.y_axis || numbers[0]]).filter(
    (x): x is string => !!x && numbers.includes(x),
  );
  const chartSeries = series.length ? series : numbers.slice(0, selected === 'scatter' ? 2 : 1);
  const pivotFields = useMemo(() => getPivotFields(rows, result.column_semantics), [rows, result.column_semantics]);
  const pivotable = rows.length >= 2 && pivotFields.dimensions.length >= 1 && pivotFields.measures.length >= 1;
  const isSpreadsheetResult = result.source_kind === 'spreadsheet';
  const rawSql = !isSpreadsheetResult && typeof result.sql === 'string' ? result.sql.trim() : '';
  const executableSql =
    !isSpreadsheetResult && typeof result.executable_sql === 'string'
      ? result.executable_sql.trim()
      : '';
  const displayedSql = executableSql || rawSql;
  const hasSql = Boolean(displayedSql);
  const dialectLabel = formatDialectLabel(result.dialect);
  const isParameterizedSql = Boolean(result.sql_is_parameterized);
  const isStandaloneExecutable =
    result.sql_standalone_executable !== undefined
      ? Boolean(result.sql_standalone_executable)
      : Boolean(executableSql || (rawSql && !isParameterizedSql));
  const sqlParameters = Array.isArray(result.sql_parameters) ? result.sql_parameters : [];
  const chartRows = useMemo(() => prepareChartData(rows, chartSeries), [rows, chartSeries]);
  const chartProblem = !rows.length
    ? 'empty_result'
    : !options.length || !chartSeries.length
      ? 'incompatible_columns'
      : !chartRows.length
        ? 'no_numeric_points'
        : null;

  useEffect(() => {
    if (view !== 'chart') return;
    console.info(
      '[ATLAS][CHART][CHART_TAB_ACTIVATED]',
      JSON.stringify({ request_id: result.performance?.request_id ?? null }),
    );
    console.info(
      '[ATLAS][CHART][CHART_RECOMMENDATION_RECEIVED]',
      JSON.stringify({
        request_id: result.performance?.request_id ?? null,
        recommended_chart_type: recommendation?.chart_type ?? null,
        recommended: Boolean(recommendation),
      }),
    );
    console.info(
      '[ATLAS][CHART][CHART_CONFIGURATION_RECEIVED]',
      JSON.stringify({
        request_id: result.performance?.request_id ?? null,
        selected_chart_type: selected,
        recommended_chart_type: recommendation?.chart_type ?? null,
      }),
    );
    console.info(
      '[ATLAS][CHART][CHART_REGISTRY_LOOKUP]',
      JSON.stringify({
        request_id: result.performance?.request_id ?? null,
        selected_chart_type: selected,
        available_chart_types: options.map(option => option.type),
        found: options.some(option => option.type === selected),
      }),
    );
    console.info(
      '[ATLAS][CHART][CHART_DATA_PREPARATION]',
      JSON.stringify({
        request_id: result.performance?.request_id ?? null,
        input_rows: rows.length,
        chart_data_points: chartRows.length,
        category_key: category || null,
        value_keys: chartSeries,
      }),
    );
    console.info(
      '[ATLAS][CHART][CHART_DATA_VALIDATION]',
      JSON.stringify({
        request_id: result.performance?.request_id ?? null,
        selected_chart_type: selected,
        recommended_chart_type: recommendation?.chart_type ?? null,
        result_rows: rows.length,
        available_column_count: columns.length,
        chart_data_points: chartRows.length,
        category_key: category || null,
        value_keys: chartSeries,
        status: chartProblem ? 'FAILED' : 'SUCCESS',
        reason: chartProblem,
      }),
    );
    if (!chartProblem) {
      console.info(
        '[ATLAS][CHART][CHART_RENDERER_SELECTED]',
        JSON.stringify({ request_id: result.performance?.request_id ?? null, chart_type: selected }),
      );
      console.info(
        '[ATLAS][CHART][CHART_RENDER_ATTEMPT]',
        JSON.stringify({
          request_id: result.performance?.request_id ?? null,
          chart_type: selected,
          data_points: chartRows.length,
        }),
      );
    }
  }, [
    view,
    result.performance?.request_id,
    selected,
    recommendation?.chart_type,
    rows.length,
    columns.length,
    chartRows.length,
    category,
    chartSeries,
    chartProblem,
  ]);

  async function loadServerPage(nextPage: number, nextPageSize?: number) {
    if (!result.result_id || !result.pagination) return;
    const size = nextPageSize ?? result.pagination.page_size;
    setPageLoading(true);
    setPageError('');
    try {
      const next = await api.resultPage(result.result_id, nextPage, size);
      const conversions = result.currency_conversion?.conversions;
      const display_rows = conversions
        ? next.rows.map(row =>
            Object.fromEntries(
              Object.entries(row).map(([column, val]) => [
                column,
                conversions[column] && typeof val === 'number'
                  ? val * Number(conversions[column].rate)
                  : val,
              ]),
            ),
          )
        : undefined;
      setResult({ ...result, ...next, display_rows });
    } catch (e) {
      setPageError(sanitizeErrorMessage(e, 'database'));
    } finally {
      setPageLoading(false);
    }
  }

  const filteredRows = useMemo(() => {
    const q = filterQuery.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter(row =>
      columns.some(col => String(row[col] ?? '').toLowerCase().includes(q)),
    );
  }, [rows, columns, filterQuery]);

  const sortedRows = useMemo(
    () =>
      sort
        ? [...filteredRows].sort(
            (a, b) =>
              (typeof a[sort.key] === 'number' && typeof b[sort.key] === 'number'
                ? (a[sort.key] as number) - (b[sort.key] as number)
                : String(a[sort.key] ?? '').localeCompare(String(b[sort.key] ?? ''))) *
              (sort.desc ? -1 : 1),
          )
        : filteredRows,
    [filteredRows, sort],
  );

  const useClientPagination = !result.pagination && sortedRows.length > clientPageSize;
  const totalClientPages = Math.max(1, Math.ceil(sortedRows.length / clientPageSize));
  const safeClientPage = Math.min(clientPage, totalClientPages);
  const visibleRows = useClientPagination
    ? sortedRows.slice((safeClientPage - 1) * clientPageSize, safeClientPage * clientPageSize)
    : sortedRows;

  const copySql = async () => {
    if (!displayedSql) return;
    try {
      await navigator.clipboard.writeText(displayedSql);
      setCopiedSql(true);
      toast.success(
        isStandaloneExecutable
          ? `Executable ${dialectLabel} query copied to clipboard`
          : 'Parameterized SQL query copied to clipboard',
      );
      window.setTimeout(() => setCopiedSql(false), 1800);
    } catch {
      toast.error('Unable to copy SQL');
    }
  };

  if (!rows.length && !result.result_id && !hasSql) return null;

  const totalRowCount = result.total_row_count ?? rows.length;

  const shellContent = (
    <div
      className={cn(
        'result-shell',
        fullscreen && 'fixed inset-3 z-50 m-0 flex flex-col rounded-2xl shadow-float',
      )}
    >
      {/* Result Header */}
      <div className="result-header">
        <div className="flex min-w-0 items-center gap-3">
          <span className="result-icon">
            <FileSpreadsheet size={16} />
          </span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
              <p className="truncate text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2] sm:text-[13px]">
                Query results
              </p>
              <span className="rounded-md border border-[#D4CCBC] bg-white px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums text-[#3E4A63] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE]">
                {totalRowCount.toLocaleString('en-IN')} {totalRowCount === 1 ? 'row' : 'rows'}
              </span>
              {columns.length > 0 && (
                <span className="hidden font-mono text-[11px] tabular-nums text-[#6E778C] dark:text-[#8C98B5] sm:inline">
                  · {columns.length} {columns.length === 1 ? 'column' : 'columns'}
                </span>
              )}
            </div>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {pageLoading ? (
            <Badge tone="accent">
              <LoaderCircle size={12} className="animate-spin" /> Loading
            </Badge>
          ) : (
            <Badge tone="good">
              <CheckCircle2 size={12} /> Ready
            </Badge>
          )}

          {result.result_id ? (
            <a
              title="Export CSV"
              aria-label="Export CSV"
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1.5 text-xs font-medium text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] hover:text-[#14213D] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]"
              href={`/api/results/${encodeURIComponent(result.result_id)}/export`}
            >
              <Download size={14} />
              <span className="hidden sm:inline">Export</span>
            </a>
          ) : (
            <button
              type="button"
              title="Export CSV"
              aria-label="Export CSV"
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1.5 text-xs font-medium text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] hover:text-[#14213D] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]"
              onClick={() => downloadCsv(result)}
            >
              <Download size={14} />
              <span className="hidden sm:inline">Export</span>
            </button>
          )}

          {onEmail && (
            <button
              type="button"
              title="Email results"
              aria-label="Email preview"
              className="icon-button border border-[#D4CCBC] bg-white dark:border-[#293961] dark:bg-[#18264A]"
              onClick={onEmail}
            >
              <Mail size={15} />
            </button>
          )}

          <button
            type="button"
            title={fullscreen ? 'Exit fullscreen' : 'Expand results'}
            aria-label={fullscreen ? 'Exit fullscreen' : 'Expand results'}
            className="icon-button border border-[#D4CCBC] bg-white dark:border-[#293961] dark:bg-[#18264A]"
            onClick={() => setFullscreen(v => !v)}
          >
            {fullscreen ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
          </button>
        </div>
      </div>

      {/* Tabs (Tab Pill Glide) + Optional Quick Row Filter */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D4CCBC] bg-[#F6F2EA]/70 px-3 py-1.5 dark:border-[#293961] dark:bg-[#131F40]">
        <SegmentedTabs
          ariaLabel="Result views"
          value={view}
          onChange={setView}
          items={[
            { id: 'table', label: 'Table', icon: <Table2 size={14} /> },
            { id: 'pivot', label: 'Pivot', icon: <Grid3X3 size={14} />, disabled: !pivotable },
            { id: 'chart', label: 'Chart', icon: <BarChart3 size={14} />, disabled: !numbers.length },
            { id: 'sql', label: 'SQL', icon: <Code2 size={14} /> },
          ]}
        />

        {view === 'table' && rows.length > 5 && (
          <div className="relative my-1.5 ml-3 sm:ml-0">
            <Search
              size={13}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#6E778C] dark:text-[#737B7E]"
            />
            <input
              type="search"
              value={filterQuery}
              onChange={e => {
                setFilterQuery(e.target.value);
                setClientPage(1);
              }}
              placeholder="Filter rows…"
              aria-label="Filter result rows"
              className="w-44 rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] py-1 pl-7 pr-2.5 text-xs text-[#14213D] placeholder:text-[#6E778C] focus:border-[#14213D] focus:bg-white focus:outline-none dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#FAF7F2] dark:placeholder:text-[#737B7E] dark:focus:border-[#EEC067] dark:focus:bg-[#0F1833] sm:w-52"
            />
          </div>
        )}
      </div>

      {/* View Content */}
      <div className={cn(fullscreen && 'min-h-0 flex-1 overflow-auto')}>
        {view === 'pivot' ? (
          <PivotView result={result} fullscreen={fullscreen} />
        ) : view === 'sql' ? (
          <div className="p-4 sm:p-5">
            {hasSql ? (
              <>
                <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                      Executed SQL statement
                    </span>
                    <Badge tone="accent">{dialectLabel}</Badge>
                    <Badge tone={isStandaloneExecutable ? 'good' : 'warn'}>
                      {isStandaloneExecutable
                        ? isParameterizedSql
                          ? 'Standalone executable (parameters inlined)'
                          : 'Standalone executable'
                        : 'Parameterized query'}
                    </Badge>
                    <Badge tone="neutral">Read-only</Badge>
                  </div>
                  <button
                    type="button"
                    onClick={() => void copySql()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1 text-xs font-semibold text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] hover:text-[#14213D] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]"
                  >
                    {copiedSql ? (
                      <>
                        <Check size={13} className="text-[#168B61] dark:text-[#55B88A]" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy size={13} />
                        Copy SQL
                      </>
                    )}
                  </button>
                </div>

                {!isStandaloneExecutable && result.sql_conversion_note && (
                  <div className="mb-3 rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-3 py-2 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]">
                    {result.sql_conversion_note}
                  </div>
                )}

                <pre className="max-h-[420px] select-all overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] p-4 font-mono text-xs leading-6 text-[#14213D] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE]">
                  <code>{displayedSql}</code>
                </pre>

                {isParameterizedSql && sqlParameters.length > 0 && (
                  <div className="mt-3 rounded-lg border border-[#D4CCBC] bg-white p-3 text-xs dark:border-[#293961] dark:bg-[#18264A]">
                    <div className="mb-1.5 font-semibold text-[#3E4A63] dark:text-[#C7CEDE]">
                      Bound Parameters ({sqlParameters.length})
                    </div>
                    <div className="flex flex-wrap gap-2 font-mono text-[11px]">
                      {sqlParameters.map((param, idx) => (
                        <span
                          key={idx}
                          className="rounded border border-[#D4CCBC] bg-[#FCF9F4] px-2 py-0.5 text-[#3B4D48] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE]"
                        >
                          :p{idx} = {JSON.stringify(param)}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </>
            ) : (
              <div className="chart-empty">
                <Code2 size={20} />
                <strong>
                  {isSpreadsheetResult
                    ? 'No SQL executed for spreadsheet analysis'
                    : 'No executed SQL available'}
                </strong>
                <span>
                  {isSpreadsheetResult
                    ? 'This result was computed directly from an Excel/CSV source without running a database SQL query.'
                    : 'Run a verified database query to view and copy the executed SQL statement.'}
                </span>
              </div>
            )}
          </div>
        ) : view === 'table' ? (
          <div className={cn('overflow-auto', fullscreen ? 'h-full' : 'max-h-[420px]')}>
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 z-10 border-b border-[#D4CCBC] bg-[#FCF9F4] dark:border-[#293961] dark:bg-[#0F1833]">
                <tr>
                  {columns.map(col => {
                    const isNumeric = numericColumnSet.has(col);
                    const isSorted = sort?.key === col;
                    return (
                      <th
                        key={col}
                        scope="col"
                        className={cn(
                          'whitespace-nowrap px-4 py-2.5 font-semibold text-[#3E4A63] dark:text-[#C7CEDE]',
                          isNumeric ? 'text-right' : 'text-left',
                        )}
                      >
                        <button
                          type="button"
                          onClick={() =>
                            setSort(s =>
                              s?.key === col ? { key: col, desc: !s.desc } : { key: col, desc: false },
                            )
                          }
                          className={cn(
                            'inline-flex items-center gap-1 transition-colors hover:text-[#14213D] dark:hover:text-[#FAF7F2]',
                            isSorted && 'text-[#14213D] dark:text-[#EEC067]',
                          )}
                        >
                          <span>{human(col)}</span>
                          {isSorted ? (
                            sort.desc ? (
                              <ArrowDown size={12} />
                            ) : (
                              <ArrowUp size={12} />
                            )
                          ) : (
                            <ArrowUpDown size={11} className="opacity-45" />
                          )}
                        </button>
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody className="divide-y divide-[#E4ECE8] bg-white dark:divide-[#293961]/70 dark:bg-[#18264A]">
                {visibleRows.length === 0 ? (
                  <tr>
                    <td
                      colSpan={Math.max(1, columns.length)}
                      className="px-4 py-8 text-center text-xs text-[#3E4A63] dark:text-[#C7CEDE]"
                    >
                      No rows match the current filter.
                    </td>
                  </tr>
                ) : (
                  visibleRows.map((row, i) => (
                    <tr
                      key={i}
                      className="transition-colors hover:bg-[#FCF9F4] dark:hover:bg-[#20315C]/70"
                    >
                      {columns.map(col => {
                        const isNumeric = numericColumnSet.has(col);
                        return (
                          <td
                            key={col}
                            className={cn(
                              'whitespace-nowrap px-4 py-2.5 text-[#14213D] dark:text-[#C7CEDE]',
                              isNumeric ? 'text-right font-medium tabular-nums' : 'text-left',
                            )}
                          >
                            {value(formatValue(row[col], semantics[col], { surface: 'table' }))}
                          </td>
                        );
                      })}
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="chart-workspace">
            <div className="chart-toolbar">
              <div>
                <p className="text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Visualization
                </p>
                <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                  {recommendation?.title || 'Interactive chart generated from query results'}
                  {selected === recommended && (
                    <span className="ml-2 font-medium text-[#14213D] dark:text-[#EEC067]">
                      • Recommended
                    </span>
                  )}
                </p>
              </div>
              {options.length > 0 && (
                <label className="chart-select">
                  <span>Chart type</span>
                  <select
                    aria-label="Chart type"
                    value={selected}
                    onChange={e => setChartType(e.target.value as ChartType)}
                  >
                    {options.map(option => (
                      <option key={option.type} value={option.type}>
                        {option.label}
                        {option.type === recommended ? ' (recommended)' : ''}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>

            {chartProblem === 'empty_result' ? (
              <div className="chart-empty">
                <BarChart3 size={20} />
                <strong>No data to visualize</strong>
                <span>
                  The query returned no rows. Try adjusting the filters or return to the table.
                </span>
              </div>
            ) : chartProblem === 'incompatible_columns' ? (
              <div className="chart-empty">
                <BarChart3 size={20} />
                <strong>No compatible chart available</strong>
                <span>
                  This result needs at least one numeric value and a category column to create a
                  chart.
                </span>
              </div>
            ) : chartProblem === 'no_numeric_points' ? (
              <div className="chart-empty">
                <BarChart3 size={20} />
                <strong>No plottable values</strong>
                <span>
                  The selected measure contains no finite numeric values in the returned rows.
                </span>
              </div>
            ) : (
              <>
                <div className={cn('chart-canvas', fullscreen && '!h-[calc(100vh-260px)]')}>
                  <ChartErrorBoundary key={selected}>
                    <Suspense
                      fallback={
                        <div className="flex h-full w-full items-center justify-center gap-2 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                          <LoaderCircle size={16} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
                          <span>Loading chart…</span>
                        </div>
                      }
                    >
                      <LazyResponsiveChart
                        type={selected}
                        rows={chartRows}
                        category={category}
                        series={chartSeries}
                        semantics={semantics}
                        requestId={result.performance?.request_id}
                        onResize={(width, height) => {
                          if (width > 0 && height > 0) {
                            console.info(
                              '[ATLAS][CHART][CHART_RENDER_SUCCESS]',
                              JSON.stringify({
                                request_id: result.performance?.request_id ?? null,
                                chart_type: selected,
                                width,
                                height,
                                data_points: chartRows.length,
                              }),
                            );
                          }
                        }}
                      />
                    </Suspense>
                  </ChartErrorBoundary>
                </div>
                {rows.length > 2000 && (
                  <p className="mt-2 text-center text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                    Chart renders a 2,000-row preview; CSV export contains all rows.
                  </p>
                )}
              </>
            )}
          </div>
        )}
      </div>

      {/* Pagination Footer (Server-side or Client-side) */}
      {view === 'table' && result.pagination && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#D4CCBC] bg-[#FCF9F4] px-4 py-2.5 text-xs text-[#3E4A63] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE]">
          <div className="flex items-center gap-3">
            <span className="font-medium tabular-nums">
              Page {result.pagination.page} of {result.pagination.total_pages}
            </span>
            <label className="inline-flex items-center gap-1.5 text-[#3E4A63] dark:text-[#C7CEDE]">
              <span>Rows:</span>
              <select
                aria-label="Rows per page"
                value={result.pagination.page_size}
                disabled={pageLoading}
                onChange={e => void loadServerPage(1, Number(e.target.value))}
                className="rounded border border-[#B8AF9D] bg-white px-1.5 py-0.5 text-xs font-medium text-[#14213D] dark:border-[#3B4F82] dark:bg-[#18264A] dark:text-[#FAF7F2]"
              >
                {Array.from(new Set([...PAGE_SIZE_OPTIONS, result.pagination.page_size]))
                  .sort((a, b) => a - b)
                  .map(sz => (
                    <option key={sz} value={sz}>
                      {sz}
                    </option>
                  ))}
              </select>
            </label>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={pageLoading || result.pagination.page <= 1}
              onClick={() => void loadServerPage(result.pagination!.page - 1)}
              className="rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] disabled:opacity-45 dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:bg-[#20315C]"
            >
              Previous
            </button>
            <button
              type="button"
              disabled={pageLoading || !result.pagination.has_next}
              onClick={() => void loadServerPage(result.pagination!.page + 1)}
              className="rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] disabled:opacity-45 dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:bg-[#20315C]"
            >
              Next
            </button>
          </div>
        </div>
      )}

      {view === 'table' && !result.pagination && sortedRows.length > 25 && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#D4CCBC] bg-[#FCF9F4] px-4 py-2.5 text-xs text-[#3E4A63] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE]">
          <div className="flex items-center gap-3">
            <span className="tabular-nums">
              Showing{' '}
              {useClientPagination
                ? `${(safeClientPage - 1) * clientPageSize + 1}–${Math.min(
                    safeClientPage * clientPageSize,
                    sortedRows.length,
                  )}`
                : `1–${sortedRows.length}`}{' '}
              of {sortedRows.length.toLocaleString('en-IN')} rows
            </span>
            <label className="inline-flex items-center gap-1.5 text-[#3E4A63] dark:text-[#C7CEDE]">
              <span>Rows:</span>
              <select
                aria-label="Rows per page"
                value={clientPageSize}
                onChange={e => {
                  setClientPageSize(Number(e.target.value));
                  setClientPage(1);
                }}
                className="rounded border border-[#B8AF9D] bg-white px-1.5 py-0.5 text-xs font-medium text-[#14213D] dark:border-[#3B4F82] dark:bg-[#18264A] dark:text-[#FAF7F2]"
              >
                {PAGE_SIZE_OPTIONS.map(sz => (
                  <option key={sz} value={sz}>
                    {sz}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {useClientPagination && (
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={safeClientPage <= 1}
                onClick={() => setClientPage(p => Math.max(1, p - 1))}
                className="rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] disabled:opacity-45 dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:bg-[#20315C]"
              >
                Previous
              </button>
              <span className="px-1 font-medium tabular-nums">
                {safeClientPage} / {totalClientPages}
              </span>
              <button
                type="button"
                disabled={safeClientPage >= totalClientPages}
                onClick={() => setClientPage(p => Math.min(totalClientPages, p + 1))}
                className="rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F6F2EA] disabled:opacity-45 dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:bg-[#20315C]"
              >
                Next
              </button>
            </div>
          )}
        </div>
      )}

      {pageError && (
        <p
          role="alert"
          className="border-t border-[#F1C5C5] bg-[#FDEEEE] px-4 py-2.5 text-xs text-[#A84141] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777]"
        >
          {pageError}
        </p>
      )}
    </div>
  );

  if (fullscreen) {
    return (
      <>
        <button
          type="button"
          aria-label="Exit fullscreen backdrop"
          onClick={() => setFullscreen(false)}
          className="fixed inset-0 z-40 bg-black/55 backdrop-blur-[1px]"
        />
        {shellContent}
      </>
    );
  }

  return shellContent;
}
