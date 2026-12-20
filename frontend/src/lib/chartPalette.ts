/**
 * Refined metallic and business-oriented color system for Atlas AI charts.
 *
 * Guarantees deterministic series/category-to-color mapping across all chart types
 * and readable contrast in both dark and light themes without dataset-specific hardcoding.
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

/**
 * Light-theme contrast adjustments for very light metallic tones (e.g. Platinum)
 * so bars/lines/slices remain clearly legible on white backgrounds while keeping
 * their refined metallic identity.
 */
const LIGHT_THEME_STROKE_MAP: Record<string, string> = {
  '#DCE1E8': '#94A3B8', // Crisp slate border for Platinum on white
  '#A7B0BB': '#7B8794', // Subtle border for Silver on white
};

const LIGHT_THEME_LINE_OVERRIDES: Record<string, string> = {
  '#DCE1E8': '#9AA6B8', // Platinum line darkened slightly on white canvas for legibility
};

/**
 * Deterministically maps each unique series or category key to a palette color.
 * Preserves first-seen order so switching chart types (e.g. bar -> pie -> line)
 * keeps the exact same color for each key without random reassignment.
 */
export function buildSeriesColorMap(keys: readonly string[]): Record<string, string> {
  const map: Record<string, string> = {};
  let idx = 0;
  for (const rawKey of keys) {
    const key = String(rawKey ?? '');
    if (!(key in map)) {
      map[key] = EXTENDED_CHART_PALETTE[idx % EXTENDED_CHART_PALETTE.length];
      idx += 1;
    }
  }
  return map;
}

export function getSeriesFillColor(
  key: string,
  colorMap: Record<string, string>,
  fallbackIndex = 0,
): string {
  return colorMap[key] ?? EXTENDED_CHART_PALETTE[fallbackIndex % EXTENDED_CHART_PALETTE.length];
}

export function getSeriesLineColor(
  key: string,
  colorMap: Record<string, string>,
  theme: 'light' | 'dark',
  fallbackIndex = 0,
): string {
  const base = getSeriesFillColor(key, colorMap, fallbackIndex);
  if (theme === 'light' && LIGHT_THEME_LINE_OVERRIDES[base]) {
    return LIGHT_THEME_LINE_OVERRIDES[base];
  }
  return base;
}

export function getSeriesStrokeColor(
  fillHex: string,
  theme: 'light' | 'dark',
): string | undefined {
  if (theme === 'light') {
    return LIGHT_THEME_STROKE_MAP[fillHex];
  }
  return '#151819';
}
