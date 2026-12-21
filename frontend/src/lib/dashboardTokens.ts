/**
 * Centralized Enterprise BI Dashboard Design System Tokens (SQLBI Rules 2–15).
 *
 * All dashboard surfaces, typography, spacing, borders, and polarity-aware
 * semantic indicators consume these tokens so AI-generated and user-created
 * dashboards share one consistent visual standard across light and dark themes.
 */

export type DashboardLayer = 'all' | 'overview' | 'analysis' | 'details';

export type MetricPolarity = 'positive_good' | 'negative_good' | 'neutral';

/**
 * Dynamically infer whether a higher value is favorable or unfavorable from
 * metric semantics (SQLBI Rule 11). Zero dataset-specific hardcoding.
 */
const INVERSE_METRIC_RE =
  /\b(?:cost|costs|expense|expenses|spend|loss|losses|cancel|cancellation|cancellations|cancelled|refund|refunds|churn|defect|defects|error|errors|failure|failures|delay|delays|overdue|bounce|bounced|forfeiture|debt|attrition|complaint|complaints|latency|downtime|return_rate|dropout)\b/i;

const POSITIVE_METRIC_RE =
  /\b(?:revenue|sales|sale_value|profit|margin|income|collection|collections|receipt|receipts|growth|conversion|retention|bookings|orders|units_sold|occupancy|yield|roi|savings|satisfaction|nps)\b/i;

export function inferMetricPolarity(metricName?: string | null, title?: string | null): MetricPolarity {
  const hay = `${metricName ?? ''} ${title ?? ''}`.replace(/[_-]+/g, ' ');
  if (INVERSE_METRIC_RE.test(hay)) return 'negative_good';
  if (POSITIVE_METRIC_RE.test(hay)) return 'positive_good';
  return 'neutral';
}

export type SemanticTone = 'positive' | 'negative' | 'warning' | 'neutral';

export function resolveDeltaTone(delta: number, polarity: MetricPolarity): SemanticTone {
  if (!Number.isFinite(delta) || delta === 0) return 'neutral';
  if (polarity === 'negative_good') {
    return delta < 0 ? 'positive' : 'negative';
  }
  if (polarity === 'positive_good') {
    return delta > 0 ? 'positive' : 'negative';
  }
  return delta > 0 ? 'positive' : 'negative';
}

export const DASHBOARD_TOKENS = {
  // Surface & container hierarchy (Navy-and-Cream light / Midnight-Navy & Warm Gold dark)
  shell:
    'rounded-md border border-[#D4CCBC] bg-[#F6F2EA]/80 p-4 transition-colors dark:border-[#293961] dark:bg-[#0F1833]/90',
  shellFullscreen:
    'fixed inset-0 z-40 overflow-y-auto bg-[#FCF9F4] p-5 dark:bg-[#0B132B]',
  card:
    'relative min-w-0 flex flex-col rounded-md border border-[#D4CCBC] bg-white p-4 transition-colors duration-state-change hover:border-[#B8AF9D] dark:border-[#293961] dark:bg-[#18264A] dark:hover:border-[#3B4F82]',
  cardHighlighted:
    'relative min-w-0 flex flex-col rounded-md border border-[#14213D]/45 bg-white p-4 transition-colors duration-state-change hover:border-[#14213D]/70 dark:border-[#EEC067]/50 dark:bg-[#18264A] dark:hover:border-[#EEC067]/80',
  cardAttention:
    'relative min-w-0 flex flex-col rounded-md border border-[#BA1A1A]/45 bg-white p-4 transition-colors duration-state-change hover:border-[#BA1A1A]/75 dark:border-[#FFB4AB]/45 dark:bg-[#18264A]',
  elevatedSurface:
    'rounded border border-[#D4CCBC] bg-[#F6F2EA] dark:border-[#293961] dark:bg-[#131F40]',

  // Typography scale
  title: 'font-display text-lg font-bold tracking-[-0.015em] text-[#14213D] dark:text-[#FAF7F2]',
  sectionLabel: 'text-[11px] font-semibold uppercase tracking-[0.06em] text-[#3E4A63] dark:text-[#C7CEDE]',
  widgetTitle: 'truncate text-[13px] font-semibold text-[#14213D] dark:text-[#FAF7F2]',
  kpiTitle: 'truncate text-xs font-semibold text-[#3E4A63] dark:text-[#C7CEDE]',
  kpiValue: 'truncate font-display text-xl font-bold tracking-[-0.02em] text-[#14213D] tabular-nums dark:text-[#FAF7F2] sm:text-[22px]',
  kpiValueHero: 'truncate font-display text-[22px] font-bold tracking-[-0.02em] text-[#14213D] tabular-nums dark:text-[#FAF7F2] sm:text-2xl',
  muted: 'text-xs text-[#3E4A63] dark:text-[#C7CEDE]',

  // Semantic tone badges (always paired with text/icon — never color-only, Rule 11)
  toneBadge: {
    positive:
      'inline-flex items-center gap-1 rounded-sm bg-[#E6F4EA] px-2 py-0.5 font-semibold text-[#166534] dark:bg-[#102B22] dark:text-[#4ADE80]',
    negative:
      'inline-flex items-center gap-1 rounded-sm bg-[#FFDAD6] px-2 py-0.5 font-semibold text-[#BA1A1A] dark:bg-[#4A1519] dark:text-[#FFB4AB]',
    warning:
      'inline-flex items-center gap-1 rounded-sm bg-[#F7E6C4] px-2 py-0.5 font-semibold text-[#7B5902] dark:bg-[#3B2B08] dark:text-[#EEC067]',
    neutral:
      'inline-flex items-center gap-1 rounded-sm bg-[#EFE9DD] px-2 py-0.5 font-semibold text-[#3E4A63] dark:bg-[#20315C] dark:text-[#C7CEDE]',
  } as Record<SemanticTone, string>,

  // Quality badge tones (explicit solid dark surfaces for guaranteed WCAG contrast)
  qualityBadge: {
    verified:
      'border-[#B7DFC2] bg-[#E6F4EA] text-[#166534] dark:border-[#1F5C44] dark:bg-[#102B22] dark:text-[#4ADE80]',
    needs_review:
      'border-[#E5C98B] bg-[#F7E6C4] text-[#7B5902] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#EEC067]',
    unverified:
      'border-[#F0B4AE] bg-[#FFDAD6] text-[#BA1A1A] dark:border-[#7A272E] dark:bg-[#4A1519] dark:text-[#FFB4AB]',
  },

  // Grid & chart heights (Rule 4: predictable dimensions & alignment)
  gridGap: 'gap-3.5',
  kpiStripGap: 'gap-3',
  chartHeight: 'h-[270px]',
  chartHeightExpanded: 'h-[460px]',
} as const;
