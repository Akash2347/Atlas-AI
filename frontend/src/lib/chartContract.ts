export type ChartType =
  | 'bar' | 'horizontal_bar' | 'grouped_bar' | 'stacked_bar' | 'stacked_bar_100'
  | 'line' | 'multi_line' | 'area' | 'stacked_area' | 'pie' | 'doughnut'
  | 'scatter' | 'histogram';
export const CHART_REGISTRY: ReadonlyArray<{ type: ChartType; label: string; minNumbers: number; minCategories: number }> = [
  ['bar','Bar',1,1], ['horizontal_bar','Horizontal bar',1,1], ['grouped_bar','Grouped bar',2,1], ['stacked_bar','Stacked bar',2,1], ['stacked_bar_100','100% stacked bar',2,1],
  ['line','Line',1,1], ['multi_line','Multi-series line',2,1], ['area','Area',1,1], ['stacked_area','Stacked area',2,1], ['pie','Pie',1,1], ['doughnut','Doughnut',1,1],
  ['scatter','Scatter',2,0], ['histogram','Histogram',1,1],
].map(([type, label, minNumbers, minCategories]) => ({ type: type as ChartType, label: label as string, minNumbers: minNumbers as number, minCategories: minCategories as number }));
export function compatibleCharts(numbers: string[], categories: string[]) {
  return CHART_REGISTRY.filter(chart => numbers.length >= chart.minNumbers && categories.length >= chart.minCategories);
}
