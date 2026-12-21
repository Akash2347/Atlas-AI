export function prepareChartData(rows: Record<string, any>[], series: string[]) {
  return rows
    .slice(0, 2000)
    .filter(row => series.some(name => typeof row[name] === 'number' && Number.isFinite(row[name])));
}
