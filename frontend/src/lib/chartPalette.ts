/**
 * Theme-aware chart color system for Atlas AI.
 *
 * - Dark mode uses the refined metallic & business palette (Platinum, Silver, Gold,
 *   Bronze, Teal, Blue, Slate) engineered for deep charcoal surfaces (#101213 / #151819).
 * - Light mode uses a high-contrast, saturated business palette (Teal, Blue, Gold,
 *   Bronze, Green, Red, Indigo, Slate) engineered for crisp legibility on white/off-white
 *   surfaces without washed-out pale grey or white series.
 *
 * Guarantees deterministic series/category-to-color mapping across all chart types
 * without dataset-specific hardcoding.
 */

export const METALLIC_BUSINESS_PALETTE = [
  '#DCE1E8', // Platinum
  '#A7B0BB', // Silver
  '#D4AF37', // Gold
  '#B8794B', // Bronze
  '#42BFA3', // Teal
  '#548ED8', // Blue
  '#78879A', // Slate
] as const;

export const EXTENDED_CHART_PALETTE = [
  ...METALLIC_BUSINESS_PALETTE,
  '#9B8EC7', // Muted Violet
  '#D87A68', // Warm Terracotta
  '#6CA965', // Sage Green
  '#C9975B', // Amber Brass
  '#62A8C9', // Steel Cyan
  '#A87CA0', // Plum Mauve
  '#8FA86B', // Olive Moss
  '#5C6F82', // Deep Pewter
  '#E0A458', // Burnished Ochre
] as const;

export const LIGHT_MODE_CHART_PALETTE = [
  '#0D9488', // Teal
  '#3478C7', // Blue
  '#C28A16', // Gold
  '#A9673F', // Bronze
  '#38865B', // Green
  '#C45151', // Red
  '#6558B5', // Indigo
  '#475569', // Deep Slate
] as const;

export const EXTENDED_LIGHT_CHART_PALETTE = [
  ...LIGHT_MODE_CHART_PALETTE,
  '#0E7490', // Deep Cyan
  '#B45309', // Rich Amber
  '#7C3AED', // Deep Violet
  '#BE185D', // Crimson Berry
  '#4D7C0F', // Forest Olive
  '#0369A1', // Ocean Blue
  '#9A3412', // Burnt Sienna
  '#334155', // Charcoal Slate
] as const;

export function getChartPaletteForTheme(theme: 'light' | 'dark'): readonly string[] {
  return theme === 'light' ? EXTENDED_LIGHT_CHART_PALETTE : EXTENDED_CHART_PALETTE;
}

/**
 * Deterministically maps each unique series or category key to a palette color
 * for the active theme. Preserves first-seen order so switching chart types
 * (e.g. bar -> pie -> line) keeps the exact same color for each key.
 */
export function buildSeriesColorMap(
  keys: readonly string[],
  theme: 'light' | 'dark' = 'dark',
): Record<string, string> {
  const palette = getChartPaletteForTheme(theme);
  const map: Record<string, string> = {};
  let idx = 0;
  for (const rawKey of keys) {
    const key = String(rawKey ?? '');
    if (!(key in map)) {
      map[key] = palette[idx % palette.length];
      idx += 1;
    }
  }
  return map;
}

export function getSeriesFillColor(
  key: string,
  colorMap: Record<string, string>,
  fallbackIndex = 0,
  theme: 'light' | 'dark' = 'dark',
): string {
  const palette = getChartPaletteForTheme(theme);
  return colorMap[key] ?? palette[fallbackIndex % palette.length];
}

export function getSeriesLineColor(
  key: string,
  colorMap: Record<string, string>,
  theme: 'light' | 'dark',
  fallbackIndex = 0,
): string {
  return getSeriesFillColor(key, colorMap, fallbackIndex, theme);
}

export function getSeriesStrokeColor(
  _fillHex: string,
  theme: 'light' | 'dark',
): string | undefined {
  if (theme === 'light') {
    return '#FFFFFF';
  }
  return '#151819';
}
