import { useEffect, useMemo } from 'react';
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
import type { ChartType } from '../lib/chartContract';
import {
  buildSeriesColorMap,
  getSeriesFillColor,
  getSeriesLineColor,
  getSeriesStrokeColor,
} from '../lib/chartPalette';
import { useTheme } from '../lib/theme';
import { human } from '../lib/utils';
import {
  formatAxisCategory,
  formatExactValue,
  formatMetricLabel,
  formatValue,
  inferSemantic,
  type ColumnSemantic,
} from '../utils/format_number';

const LIGHT_TOOLTIP_STYLE = {
  backgroundColor: '#FFFFFF',
  borderColor: '#D4CCBC',
  borderRadius: '10px',
  color: '#14213D',
  boxShadow: '0 8px 24px rgba(20, 33, 61, 0.10)',
  fontSize: '12px',
};

const DARK_TOOLTIP_STYLE = {
  backgroundColor: '#18264A',
  borderColor: '#293961',
  borderRadius: '10px',
  color: '#FAF7F2',
  boxShadow: '0 8px 24px rgba(8, 14, 33, 0.55)',
  fontSize: '12px',
};

const formatTooltipDisplay = (x: unknown, sem: ColumnSemantic) => {
  const formatted = formatValue(x, sem, { surface: 'tooltip' });
  const exact = formatExactValue(x, sem);
  return exact !== formatted ? `${formatted} (${exact})` : formatted;
};

const tooltip =
  (semantics: Record<string, ColumnSemantic>) =>
  (x: unknown, name: string, item?: { dataKey?: unknown }) => {
    const rawKey = typeof item?.dataKey === 'string' && item.dataKey ? item.dataKey : name;
    const sem = inferSemantic(rawKey, semantics[rawKey] ?? semantics[name]);
    return [formatTooltipDisplay(x, sem), formatMetricLabel(rawKey, sem)];
  };

export type ChartRendererProps = {
  type: ChartType;
  rows: Record<string, any>[];
  category: string;
  series: string[];
  semantics?: Record<string, ColumnSemantic>;
  width?: number;
  height?: number;
  requestId?: string | null;
};

export function ChartRenderer({
  type,
  rows,
  category,
  series,
  semantics = {},
  width,
  height,
  requestId,
}: ChartRendererProps) {
  const { theme } = useTheme();
  const isDark = theme === 'dark';
  const themeMode: 'light' | 'dark' = isDark ? 'dark' : 'light';
  const tooltipStyle = isDark ? DARK_TOOLTIP_STYLE : LIGHT_TOOLTIP_STYLE;
  const tooltipTextStyle = { color: isDark ? '#FAF7F2' : '#14213D' };
  const tickStyle = { fill: isDark ? '#C7CEDE' : '#3E4A63', fontSize: 11 };
  const gridStroke = isDark ? '#293961' : '#D4CCBC';
  const axisStroke = isDark ? '#3B4F82' : '#B8AF9D';
  const legendStyle = { fontSize: '12px', color: isDark ? '#C7CEDE' : '#14213D', paddingTop: '8px' };
  const hoverCursorStyle = { fill: isDark ? 'rgba(238, 192, 103, 0.08)' : 'rgba(20, 33, 61, 0.06)' };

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
    const sem =
      semantics[val] ??
      Object.entries(semantics).find(([k]) => formatMetricLabel(k, semantics[k]) === val || human(k) === val)?.[1];
    return formatMetricLabel(String(val), sem);
  };
  const xCatProps = {
    dataKey: category,
    tick: tickStyle,
    stroke: axisStroke,
    axisLine: false,
    tickLine: false,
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
        <CartesianGrid vertical={false} stroke={gridStroke} strokeOpacity={0.55} strokeDasharray="3 3" />
        <XAxis {...xCatProps} />
        <YAxis width={96} tick={tickStyle} stroke={axisStroke} axisLine={false} tickLine={false} tickFormatter={axis} />
        <Tooltip
          contentStyle={tooltipStyle}
          itemStyle={tooltipTextStyle}
          labelStyle={tooltipTextStyle}
          labelFormatter={fullLabel}
          formatter={tooltip(semantics)}
        />
        {series.length > 1 && <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />}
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
        <CartesianGrid vertical={false} stroke={gridStroke} strokeOpacity={0.55} strokeDasharray="3 3" />
        <XAxis {...xCatProps} />
        <YAxis width={96} tick={tickStyle} stroke={axisStroke} axisLine={false} tickLine={false} tickFormatter={axis} />
        <Tooltip
          contentStyle={tooltipStyle}
          itemStyle={tooltipTextStyle}
          labelStyle={tooltipTextStyle}
          labelFormatter={fullLabel}
          formatter={tooltip(semantics)}
        />
        {series.length > 1 && <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />}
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

  const isHorizontal = type === 'horizontal_bar';
  const isStacked = type === 'stacked_bar' || type === 'stacked_bar_100';
  const isStacked100 = type === 'stacked_bar_100';
  const isHistogram = type === 'histogram';
  const hasNegativeValues = data.some(r => series.some(s => typeof r?.[s] === 'number' && r[s] < 0));
  const valueDomain: [number | 'auto', number | 'auto'] = isStacked100
    ? [0, 1]
    : hasNegativeValues
      ? ['auto', 'auto']
      : [0, 'auto'];
  const pctAxis = (v: unknown) => `${Math.round(Number(v ?? 0) * 100)}%`;

  return (
    <BarChart
      {...dimensions}
      data={data}
      layout={isHorizontal ? 'vertical' : 'horizontal'}
      stackOffset={isStacked100 ? 'expand' : undefined}
      barCategoryGap={isHistogram ? '4%' : undefined}
      {...common}
    >
      <CartesianGrid
        horizontal={!isHorizontal}
        vertical={isHorizontal}
        stroke={gridStroke}
        strokeOpacity={0.55}
        strokeDasharray="3 3"
      />
      <XAxis
        dataKey={isHorizontal ? metric : category}
        type={isHorizontal ? 'number' : 'category'}
        domain={isHorizontal ? valueDomain : undefined}
        tick={tickStyle}
        stroke={axisStroke}
        axisLine={false}
        tickLine={false}
        tickFormatter={isHorizontal ? (isStacked100 ? pctAxis : axis) : catTick}
        interval={isHorizontal ? undefined : 'preserveStartEnd'}
        {...(!isHorizontal && needsAngle ? { angle: -25, textAnchor: 'end' as const, height: 54 } : {})}
      />
      <YAxis
        dataKey={isHorizontal ? category : undefined}
        type={isHorizontal ? 'category' : 'number'}
        domain={isHorizontal ? undefined : valueDomain}
        width={isHorizontal ? 124 : 96}
        tick={tickStyle}
        stroke={axisStroke}
        axisLine={false}
        tickLine={false}
        tickFormatter={isHorizontal ? v => formatAxisCategory(v, 18) : isStacked100 ? pctAxis : axis}
      />
      <Tooltip
        cursor={hoverCursorStyle}
        contentStyle={tooltipStyle}
        itemStyle={tooltipTextStyle}
        labelStyle={tooltipTextStyle}
        labelFormatter={fullLabel}
        formatter={tooltip(semantics)}
      />
      {series.length > 1 && <Legend wrapperStyle={legendStyle} formatter={legendFormatter} />}
      {series.map((name, i) => {
        const seriesFill = getSeriesFillColor(name, seriesColorMap, i, themeMode);
        const seriesStroke = getSeriesStrokeColor(seriesFill, themeMode);
        const usePerCategoryColors = series.length === 1 && !isStacked && !isHistogram;
        return (
          <Bar
            key={name}
            name={human(name)}
            dataKey={name}
            stackId={isStacked ? 'a' : undefined}
            fill={seriesFill}
            stroke={usePerCategoryColors ? undefined : seriesStroke}
            strokeWidth={usePerCategoryColors ? 0 : seriesStroke ? 1 : 0}
            radius={isStacked || isHistogram ? [0, 0, 0, 0] : isHorizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]}
            maxBarSize={isHistogram ? 72 : 48}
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

export type ResponsiveChartProps = ChartRendererProps & {
  onResize?: (width: number, height: number) => void;
};

export default function ResponsiveChart({ onResize, ...props }: ResponsiveChartProps) {
  return (
    <ResponsiveContainer width="100%" height="100%" onResize={onResize}>
      <ChartRenderer {...props} />
    </ResponsiveContainer>
  );
}
