import { Component, useEffect, useMemo, useState, type ReactNode } from 'react';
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
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { toast } from 'sonner';
import { api, type ResultData } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { compatibleCharts, type ChartType } from '../lib/chartContract';
import {
  buildSeriesColorMap,
  getSeriesFillColor,
  getSeriesLineColor,
  getSeriesStrokeColor,
} from '../lib/chartPalette';
import { getPivotFields } from '../lib/pivot';
import { useTheme } from '../lib/theme';
import { cn, downloadCsv, human } from '../lib/utils';
import { formatAxisCategory, formatExactValue, formatMetricLabel, formatValue, inferSemantic, type ColumnSemantic } from '../utils/format_number';
import PivotView from './PivotView';
import { Badge } from './UI';

const LIGHT_TOOLTIP_STYLE = {
  backgroundColor: '#FFFFFF',
  borderColor: '#D8E2DD',
  borderRadius: '8px',
  color: '#111D1A',
  boxShadow: '0 8px 24px rgba(15, 28, 24, 0.08)',
  fontSize: '12px',
};

const DARK_TOOLTIP_STYLE = {
  backgroundColor: '#151819',
  borderColor: '#292F30',
  borderRadius: '8px',
  color: '#F1F3F2',
  boxShadow: '0 8px 24px rgba(0, 0, 0, 0.45)',
  fontSize: '12px',
};

export function prepareChartData(rows: Record<string, any>[], series: string[]) {
  return rows
    .slice(0, 2000)
    .filter(row => series.some(name => typeof row[name] === 'number' && Number.isFinite(row[name])));
}

const formatTooltipDisplay = (x: unknown, sem: ColumnSemantic) => {
  const formatted = formatValue(x, sem, { surface: 'tooltip' });
  const exact = formatExactValue(x, sem);
  return exact !== formatted ? `${formatted} (${exact})` : formatted;
};

const tooltip = (semantics: Record<string, ColumnSemantic>) => (x: unknown, name: string, item?: { dataKey?: unknown }) => {
  const rawKey = typeof item?.dataKey === 'string' && item.dataKey ? item.dataKey : name;
  const sem = inferSemantic(rawKey, semantics[rawKey] ?? semantics[name]);
  return [formatTooltipDisplay(x, sem), formatMetricLabel(rawKey, sem)];
};

const value = (x: unknown) => (typeof x === 'string' ? x : formatValue(x));

export function ChartRenderer({
  type,
  rows,
  category,
  series,
  semantics = {},
  width,
  height,
  requestId,
}: {
  type: ChartType;
  rows: Record<string, any>[];
  category: string;
  series: string[];
  semantics?: Record<string, ColumnSemantic>;
  width?: number;
  height?: number;
  requestId?: string | null;
}) {
  const { theme } = useTheme();
  const isDark = theme === 'dark';
  const themeMode: 'light' | 'dark' = isDark ? 'dark' : 'light';
  const tooltipStyle = isDark ? DARK_TOOLTIP_STYLE : LIGHT_TOOLTIP_STYLE;
  const tooltipTextStyle = { color: isDark ? '#F1F3F2' : '#111D1A' };
  const tickStyle = { fill: isDark ? '#9AA3A0' : '#334155', fontSize: 11 };
  const gridStroke = isDark ? '#292F30' : '#D8E2DD';
  const axisStroke = isDark ? '#363E40' : '#94A3B8';
  const legendStyle = { fontSize: '12px', color: isDark ? '#9AA3A0' : '#1E293B', paddingTop: '8px' };
  const hoverCursorStyle = { fill: isDark ? 'rgba(255, 255, 255, 0.05)' : 'rgba(13, 148, 136, 0.08)' };

  const data = rows.slice(0, 2000);
  const metric = series[0];
  const seriesColorMap = useMemo(() => buildSeriesColorMap(series, themeMode), [series, themeMode]);
  const categoryKeys = useMemo(
    () => data.map(r => formatAxisCategory(r?.[category], 80)),
    [data, category],
  );
  const categoryColorMap = useMemo(
    () => buildSeriesColorMap(categoryKeys, themeMode),
    [categoryKeys, themeMode],
  );
  const maxCatLen = data.reduce((m, r) => Math.max(m, formatAxisCategory(r?.[category], 40).length), 0);
  const needsAngle = type !== 'horizontal_bar' && (data.length > 7 || maxCatLen > 12);
  const common = {
    margin: {
      top: 12,
      right: 20,
      left: type === 'horizontal_bar' ? 8 : 12,
      bottom: needsAngle ? 44 : 20,
    },
  };
  const dimensions = { width, height };

  useEffect(() => {
    console.info(
      '[ATLAS][CHART][CHART_COMPONENT_MOUNTED]',
      JSON.stringify({
        request_id: requestId ?? null,
        chart_type: type,
        rows: data.length,
        width: width ?? null,
        height: height ?? null,
      }),
    );
  }, [requestId, type, data.length, width, height]);

  const axis = (v: unknown) =>
    formatValue(v, inferSemantic(metric, semantics[metric]), { surface: 'axis' });
  const catTick = (v: unknown) => formatAxisCategory(v, needsAngle ? 14 : 18);
  const fullLabel = (v: unknown) => formatAxisCategory(v, 80);
  const legendFormatter = (val: string) => {
    const sem = semantics[val] ?? Object.entries(semantics).find(([k]) => formatMetricLabel(k, semantics[k]) === val || human(k) === val)?.[1];
    return formatMetricLabel(String(val), sem);
  };
  const xCatProps = {
    dataKey: category,
    tick: tickStyle,
    stroke: axisStroke,
    tickFormatter: catTick,
    interval: 'preserveStartEnd' as const,
    ...(needsAngle ? { angle: -25, textAnchor: 'end' as const, height: 54 } : {}),
  };

  if (type === 'pie' || type === 'doughnut') {
    return (
      <PieChart {...dimensions}>
        <Pie
          data={data}
          dataKey={metric}
          nameKey={category}
          innerRadius={type === 'doughnut' ? '52%' : 0}
          outerRadius="78%"
          stroke={isDark ? '#101213' : '#FFFFFF'}
          strokeWidth={2}
        >
          {data.map((entry, i) => {
            const catKey = formatAxisCategory(entry?.[category], 80);
            const fill = getSeriesFillColor(catKey, categoryColorMap, i, themeMode);
            return (
              <Cell
                key={`${catKey}-${i}`}
                fill={fill}
                stroke={getSeriesStrokeColor(fill, themeMode) ?? (isDark ? '#101213' : '#FFFFFF')}
                strokeWidth={1.5}
              />
            );
          })}
        </Pie>
        <Tooltip
          contentStyle={tooltipStyle}
          itemStyle={tooltipTextStyle}
          labelStyle={tooltipTextStyle}
          labelFormatter={fullLabel}
          formatter={(val: unknown, name: string) => [
            formatTooltipDisplay(val, inferSemantic(metric, semantics[metric])),
            fullLabel(name),
          ]}
        />
        <Legend wrapperStyle={legendStyle} formatter={val => formatAxisCategory(val, 22)} />
      </PieChart>
    );
  }

  if (type === 'scatter') {
    return (
      <ScatterChart {...dimensions} {...common}>
        <CartesianGrid stroke={gridStroke} strokeDasharray="3 3" />
        <XAxis
          dataKey={series[0]}
          name={human(series[0])}
          type="number"
          tick={tickStyle}
          stroke={axisStroke}
          tickFormatter={v => formatValue(v, inferSemantic(series[0], semantics[series[0]]), { surface: 'axis' })}
        />
        <YAxis
          dataKey={series[1]}
          name={human(series[1])}
          type="number"
          width={96}
          tick={tickStyle}
          stroke={axisStroke}
          tickFormatter={v => formatValue(v, inferSemantic(series[1], semantics[series[1]]), { surface: 'axis' })}
        />
        <Tooltip
          contentStyle={tooltipStyle}
          itemStyle={tooltipTextStyle}
          labelStyle={tooltipTextStyle}
          formatter={tooltip(semantics)}
        />
        <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />
        <Scatter
          name={`${human(series[0])} vs ${human(series[1])}`}
          data={data}
          fill={getSeriesLineColor(series[0], seriesColorMap, themeMode, 0)}
        />
      </ScatterChart>
    );
  }

  if (type === 'area' || type === 'stacked_area') {
    return (
      <AreaChart {...dimensions} data={data} {...common}>
        <CartesianGrid stroke={gridStroke} strokeDasharray="3 3" />
        <XAxis {...xCatProps} />
        <YAxis width={96} tick={tickStyle} stroke={axisStroke} tickFormatter={axis} />
        <Tooltip
          contentStyle={tooltipStyle}
          itemStyle={tooltipTextStyle}
          labelStyle={tooltipTextStyle}
          labelFormatter={fullLabel}
          formatter={tooltip(semantics)}
        />
        <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />
        {series.map((name, i) => {
          const stroke = getSeriesLineColor(name, seriesColorMap, themeMode, i);
          const fill = getSeriesFillColor(name, seriesColorMap, i, themeMode);
          return (
            <Area
              key={name}
              name={human(name)}
              type="monotone"
              dataKey={name}
              stackId={type === 'stacked_area' ? 'a' : undefined}
              stroke={stroke}
              strokeWidth={isDark ? 2.2 : 2.5}
              fill={fill}
              fillOpacity={isDark ? 0.3 : 0.26}
              activeDot={{ r: 5, strokeWidth: 2, stroke: isDark ? '#101213' : '#FFFFFF' }}
            />
          );
        })}
      </AreaChart>
    );
  }

  if (type === 'line' || type === 'multi_line') {
    return (
      <LineChart {...dimensions} data={data} {...common}>
        <CartesianGrid stroke={gridStroke} strokeDasharray="3 3" />
        <XAxis {...xCatProps} />
        <YAxis width={96} tick={tickStyle} stroke={axisStroke} tickFormatter={axis} />
        <Tooltip
          contentStyle={tooltipStyle}
          itemStyle={tooltipTextStyle}
          labelStyle={tooltipTextStyle}
          labelFormatter={fullLabel}
          formatter={tooltip(semantics)}
        />
        <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />
        {series.map((name, i) => {
          const stroke = getSeriesLineColor(name, seriesColorMap, themeMode, i);
          return (
            <Line
              key={name}
              name={human(name)}
              type="monotone"
              dataKey={name}
              stroke={stroke}
              strokeWidth={isDark ? 2.4 : 2.6}
              dot={data.length <= 24 ? { r: 3.5, fill: stroke, stroke: isDark ? '#101213' : '#FFFFFF', strokeWidth: 1 } : false}
              activeDot={{ r: 5.5, strokeWidth: 2, stroke: isDark ? '#101213' : '#FFFFFF' }}
            />
          );
        })}
      </LineChart>
    );
  }

  return (
    <BarChart
      {...dimensions}
      data={data}
      layout={type === 'horizontal_bar' ? 'vertical' : 'horizontal'}
      {...common}
    >
      <CartesianGrid stroke={gridStroke} strokeDasharray="3 3" />
      <XAxis
        dataKey={type === 'horizontal_bar' ? metric : category}
        type={type === 'horizontal_bar' ? 'number' : 'category'}
        tick={tickStyle}
        stroke={axisStroke}
        tickFormatter={type === 'horizontal_bar' ? axis : catTick}
        interval={type === 'horizontal_bar' ? undefined : 'preserveStartEnd'}
        {...(type !== 'horizontal_bar' && needsAngle ? { angle: -25, textAnchor: 'end' as const, height: 54 } : {})}
      />
      <YAxis
        dataKey={type === 'horizontal_bar' ? category : undefined}
        type={type === 'horizontal_bar' ? 'category' : 'number'}
        width={type === 'horizontal_bar' ? 124 : 96}
        tick={tickStyle}
        stroke={axisStroke}
        tickFormatter={type === 'horizontal_bar' ? v => formatAxisCategory(v, 18) : axis}
      />
      <Tooltip
        cursor={hoverCursorStyle}
        contentStyle={tooltipStyle}
        itemStyle={tooltipTextStyle}
        labelStyle={tooltipTextStyle}
        labelFormatter={fullLabel}
        formatter={tooltip(semantics)}
      />
      <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />
      {series.map((name, i) => {
        const seriesFill = getSeriesFillColor(name, seriesColorMap, i, themeMode);
        const seriesStroke = getSeriesStrokeColor(seriesFill, themeMode);
        const usePerCategoryColors = series.length === 1 && type !== 'stacked_bar';
        return (
          <Bar
            key={name}
            name={human(name)}
            dataKey={name}
            stackId={type === 'stacked_bar' ? 'a' : undefined}
            fill={seriesFill}
            stroke={usePerCategoryColors ? undefined : seriesStroke}
            strokeWidth={usePerCategoryColors ? 0 : seriesStroke ? 1 : 0}
            radius={type === 'stacked_bar' ? [0, 0, 0, 0] : type === 'horizontal_bar' ? [0, 4, 4, 0] : [4, 4, 0, 0]}
            maxBarSize={48}
          >
            {usePerCategoryColors &&
              data.map((entry, idx) => {
                const catKey = formatAxisCategory(entry?.[category], 80);
                const cellFill = getSeriesFillColor(catKey, categoryColorMap, idx, themeMode);
                const cellStroke = getSeriesStrokeColor(cellFill, themeMode);
                return (
                  <Cell
                    key={`${catKey}-${idx}`}
                    fill={cellFill}
                    stroke={cellStroke}
                    strokeWidth={cellStroke ? 1 : 0}
                  />
                );
              })}
          </Bar>
        );
      })}
    </BarChart>
  );
}

class ChartErrorBoundary extends Component<{ children: ReactNode }, { error: boolean }> {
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
  const pivotable = getPivotFields(rows).dimensions.length >= 2;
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
              <p className="truncate text-xs font-semibold text-[#172421] dark:text-[#F1F3F2] sm:text-[13px]">
                Query results
              </p>
              <span className="rounded-md border border-[#E1E8E5] bg-white px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums text-[#687873] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#9AA3A0]">
                {totalRowCount.toLocaleString('en-IN')} {totalRowCount === 1 ? 'row' : 'rows'}
              </span>
              {columns.length > 0 && (
                <span className="hidden font-mono text-[11px] tabular-nums text-[#899791] dark:text-[#6E7875] sm:inline">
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
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1.5 text-xs font-medium text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] hover:text-[#172421] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20] dark:hover:text-[#F2F4F5]"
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
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1.5 text-xs font-medium text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] hover:text-[#172421] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20] dark:hover:text-[#F2F4F5]"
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
              className="icon-button border border-[#E1E8E5] bg-white dark:border-[#292F30] dark:bg-[#151819]"
              onClick={onEmail}
            >
              <Mail size={15} />
            </button>
          )}

          <button
            type="button"
            title={fullscreen ? 'Exit fullscreen' : 'Expand results'}
            aria-label={fullscreen ? 'Exit fullscreen' : 'Expand results'}
            className="icon-button border border-[#E1E8E5] bg-white dark:border-[#292F30] dark:bg-[#151819]"
            onClick={() => setFullscreen(v => !v)}
          >
            {fullscreen ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
          </button>
        </div>
      </div>

      {/* Tabs + Optional Quick Row Filter */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E1E8E5] bg-white pr-3 dark:border-[#292F30] dark:bg-[#151819]">
        <div role="tablist" aria-label="Result views" className="result-tabs !border-b-0">
          <button
            type="button"
            role="tab"
            aria-selected={view === 'table'}
            className={view === 'table' ? 'result-tab active' : 'result-tab'}
            onClick={() => setView('table')}
          >
            <Table2 size={14} /> Table
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === 'pivot'}
            disabled={!pivotable}
            className={view === 'pivot' ? 'result-tab active' : 'result-tab'}
            onClick={() => setView('pivot')}
          >
            <Grid3X3 size={14} /> Pivot
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === 'chart'}
            disabled={!numbers.length}
            className={view === 'chart' ? 'result-tab active' : 'result-tab'}
            onClick={() => setView('chart')}
          >
            <BarChart3 size={14} /> Chart
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === 'sql'}
            className={view === 'sql' ? 'result-tab active' : 'result-tab'}
            onClick={() => setView('sql')}
          >
            <Code2 size={14} /> SQL
          </button>
        </div>

        {view === 'table' && rows.length > 5 && (
          <div className="relative my-1.5 ml-3 sm:ml-0">
            <Search
              size={13}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#899791] dark:text-[#737B7E]"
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
              className="w-44 rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] py-1 pl-7 pr-2.5 text-xs text-[#172421] placeholder:text-[#899791] focus:border-[#0D9B78] focus:bg-white focus:outline-none dark:border-[#292F30] dark:bg-[#101213] dark:text-[#F2F4F5] dark:placeholder:text-[#737B7E] dark:focus:border-[#55BFA3] dark:focus:bg-[#101213] sm:w-52"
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
                    <span className="text-xs font-semibold text-[#172421] dark:text-[#F1F3F2]">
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
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1 text-xs font-semibold text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] hover:text-[#172421] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20] dark:hover:text-[#F2F4F5]"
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

                <pre className="max-h-[420px] select-all overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[#D8E2DD] bg-[#F4F7F6] p-4 font-mono text-xs leading-6 text-[#111D1A] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]">
                  <code>{displayedSql}</code>
                </pre>

                {isParameterizedSql && sqlParameters.length > 0 && (
                  <div className="mt-3 rounded-lg border border-[#E1E8E5] bg-white p-3 text-xs dark:border-[#292F30] dark:bg-[#151819]">
                    <div className="mb-1.5 font-semibold text-[#687873] dark:text-[#C8CFD1]">
                      Bound Parameters ({sqlParameters.length})
                    </div>
                    <div className="flex flex-wrap gap-2 font-mono text-[11px]">
                      {sqlParameters.map((param, idx) => (
                        <span
                          key={idx}
                          className="rounded border border-[#E1E8E5] bg-[#F7F9F8] px-2 py-0.5 text-[#3B4D48] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]"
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
              <thead className="sticky top-0 z-10 border-b border-[#D8E2DD] bg-[#F4F7F6] dark:border-[#292F30] dark:bg-[#101213]">
                <tr>
                  {columns.map(col => {
                    const isNumeric = numericColumnSet.has(col);
                    const isSorted = sort?.key === col;
                    return (
                      <th
                        key={col}
                        scope="col"
                        className={cn(
                          'whitespace-nowrap px-4 py-2.5 font-semibold text-[#485A55] dark:text-[#C8CFD1]',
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
                            'inline-flex items-center gap-1 transition-colors hover:text-[#172421] dark:hover:text-[#F2F4F5]',
                            isSorted && 'text-[#0D9B78] dark:text-[#55BFA3]',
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
              <tbody className="divide-y divide-[#E4ECE8] bg-white dark:divide-[#292F30]/70 dark:bg-[#151819]">
                {visibleRows.length === 0 ? (
                  <tr>
                    <td
                      colSpan={Math.max(1, columns.length)}
                      className="px-4 py-8 text-center text-xs text-[#485A55] dark:text-[#A3AAAD]"
                    >
                      No rows match the current filter.
                    </td>
                  </tr>
                ) : (
                  visibleRows.map((row, i) => (
                    <tr
                      key={i}
                      className="transition-colors hover:bg-[#F4F7F6] dark:hover:bg-[#1B1F20]/70"
                    >
                      {columns.map(col => {
                        const isNumeric = numericColumnSet.has(col);
                        return (
                          <td
                            key={col}
                            className={cn(
                              'whitespace-nowrap px-4 py-2.5 text-[#111D1A] dark:text-[#C8CFD1]',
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
                <p className="text-sm font-semibold text-[#172421] dark:text-[#F2F4F5]">
                  Visualization
                </p>
                <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
                  {recommendation?.title || 'Interactive chart generated from query results'}
                  {selected === recommended && (
                    <span className="ml-2 font-medium text-[#0D9B78] dark:text-[#55BFA3]">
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
                    <ResponsiveContainer
                      width="100%"
                      height="100%"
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
                    >
                      <ChartRenderer
                        type={selected}
                        rows={chartRows}
                        category={category}
                        series={chartSeries}
                        semantics={semantics}
                        requestId={result.performance?.request_id}
                      />
                    </ResponsiveContainer>
                  </ChartErrorBoundary>
                </div>
                {rows.length > 2000 && (
                  <p className="mt-2 text-center text-xs text-[#687873] dark:text-[#A3AAAD]">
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
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#E1E8E5] bg-[#F7F9F8] px-4 py-2.5 text-xs text-[#687873] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]">
          <div className="flex items-center gap-3">
            <span className="font-medium tabular-nums">
              Page {result.pagination.page} of {result.pagination.total_pages}
            </span>
            <label className="inline-flex items-center gap-1.5 text-[#687873] dark:text-[#A3AAAD]">
              <span>Rows:</span>
              <select
                aria-label="Rows per page"
                value={result.pagination.page_size}
                disabled={pageLoading}
                onChange={e => void loadServerPage(1, Number(e.target.value))}
                className="rounded border border-[#CBD6D1] bg-white px-1.5 py-0.5 text-xs font-medium text-[#172421] dark:border-[#363E40] dark:bg-[#151819] dark:text-[#F2F4F5]"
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
              className="rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] disabled:opacity-45 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
            >
              Previous
            </button>
            <button
              type="button"
              disabled={pageLoading || !result.pagination.has_next}
              onClick={() => void loadServerPage(result.pagination!.page + 1)}
              className="rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] disabled:opacity-45 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
            >
              Next
            </button>
          </div>
        </div>
      )}

      {view === 'table' && !result.pagination && sortedRows.length > 25 && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#E1E8E5] bg-[#F7F9F8] px-4 py-2.5 text-xs text-[#687873] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]">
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
            <label className="inline-flex items-center gap-1.5 text-[#687873] dark:text-[#A3AAAD]">
              <span>Rows:</span>
              <select
                aria-label="Rows per page"
                value={clientPageSize}
                onChange={e => {
                  setClientPageSize(Number(e.target.value));
                  setClientPage(1);
                }}
                className="rounded border border-[#CBD6D1] bg-white px-1.5 py-0.5 text-xs font-medium text-[#172421] dark:border-[#363E40] dark:bg-[#151819] dark:text-[#F2F4F5]"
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
                className="rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] disabled:opacity-45 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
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
                className="rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1 font-medium text-[#3B4D48] transition-colors hover:bg-[#F1F5F3] disabled:opacity-45 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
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
