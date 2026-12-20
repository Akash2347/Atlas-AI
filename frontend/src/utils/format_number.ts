/** Presentation-only semantic formatting. Raw query values are never changed. */
export type SemanticType = 'currency' | 'percentage_fraction' | 'percentage' | 'count' | 'ratio' | 'decimal' | 'date' | 'timestamp' | 'duration' | 'boolean' | 'identifier' | 'unknown';
export type ColumnSemantic = { type: SemanticType; confidence?: 'explicit' | 'schema' | 'alias' | 'fallback'; currency?: string; currency_unknown?: boolean };
export type FormatOptions = { compact?: boolean; exact?: boolean; precision?: number; surface?: 'table' | 'dashboard_table' | 'axis' | 'tooltip' | 'answer'; currency?: string };

const MONETARY = /\b(?:revenue|revenues|profit|profits|loss|losses|cost|costs|expense|expenses|expenditure|expenditures|spend|spending|price|prices|pricing|amount|amounts|income|earnings|turnover|budget|budgets|salary|salaries|wage|wages|fee|fees|tax|taxes|payout|payment|payments|balance|debt|loan|capital|investment|dividend|valuation|arpu|arr|mrr|gmv|ebitda|cogs|capex|opex|collection|collections|bsp|dues|outstanding|refund|refunds|commission|royalty|brokerage)\b/i;
const QUALIFIED_VALUE = /\b(?:sale|sales|order|orders|booking|bookings|transaction|transactions|deal|deals|contract|contracts|project|projects|asset|assets|market|invoice|net|gross|total|estimated|average|avg|monetary|financial)\s+values?\b/i;
const MONETARY_SALES = /^(?:total\s+sales?|net\s+sales?|gross\s+sales?|average\s+sales?|avg\s+sales?|sales?\s+revenue|sales?\s+amount|sales?\s+value|sales)(?:\s+(?:inr|usd|eur|gbp|jpy|aed|aud|cad|sgd|chf))?$/i;
const PERCENT = /\b(?:percent|percentage|percentages|pct|margin|margins|yield|share|(?:growth|conversion|completion|churn|retention|bounce|discount|tax|interest|occupancy|utilization|win|success|error|failure|return|open|engagement|attrition|default)\s+rates?)\b/i;
const RATIO = /\b(?:ratio|ratios|multiple|multiples)\b/i;
const COUNT_HEAD = /\b(?:number\s+of|num\s+of|no\s+of|nbr\s+of|count\s+of|counts?|cnt|headcount|quantity|quantities|qty)\b/i;
const COUNT_NOUN = /\b(?:units?|items?|orders?|bookings?|transactions?|shipments?|deliveries|visits?|clicks?|impressions?|customers?|employees?|projects?|records?|rows?|tickets?|leads?|deals?|users?|members?|subscribers?)\b/i;
const MONETARY_HEAD = /\b(?:value|values|amount|amounts|revenue|revenues|price|prices|cost|costs|expense|expenses|expenditure|spend|profit|profits|loss|losses|salary|budget|income|earnings|turnover|fee|tax|payment|balance)\b/i;
const ID = /(?:^|\b)(?:id|ids|uuid|guid|code|codes|phone|mobile|postal|zip|zipcode|pin|pincode|ssn|pan|gstin|cin|isbn|sku|(?:account|invoice|order|serial|employee|customer|project|reference|registration|tracking|room|floor)\s+(?:number|no|num|id|code))(?:\b|$)/i;

const normalizeColumn = (col: string) => col.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim();

export function inferSemantic(column: string, supplied?: ColumnSemantic): ColumnSemantic {
  if (supplied?.type && supplied.type !== 'unknown') return supplied;
  const norm = normalizeColumn(column);
  if (!COUNT_HEAD.test(norm) && ID.test(norm)) return { type: 'identifier', confidence: 'alias' };
  const perMatch = norm.match(/^(.+?)\s+per\s+(.+)$/i);
  if (perMatch) {
    const numPart = perMatch[1].trim();
    if ((MONETARY.test(numPart) || QUALIFIED_VALUE.test(numPart) || MONETARY_SALES.test(numPart)) && !COUNT_HEAD.test(numPart)) {
      return { type: 'currency', confidence: 'alias' };
    }
    if (COUNT_HEAD.test(numPart) || COUNT_NOUN.test(numPart)) {
      return { type: 'count', confidence: 'alias' };
    }
  }
  if (RATIO.test(norm)) return { type: 'ratio', confidence: 'alias' };
  if (PERCENT.test(norm) && !/\b(?:amount|value)\b/i.test(norm)) return { type: 'percentage', confidence: 'alias' };
  if ((COUNT_HEAD.test(norm) || (COUNT_NOUN.test(norm) && !MONETARY_SALES.test(norm)) || /^(?:sales\s+volume|volume)$/i.test(norm)) && !MONETARY_HEAD.test(norm)) {
    return { type: 'count', confidence: 'alias' };
  }
  if (MONETARY.test(norm) || QUALIFIED_VALUE.test(norm) || MONETARY_SALES.test(norm)) return { type: 'currency', confidence: 'alias' };
  return { type: 'unknown', confidence: 'fallback' };
}

const indian = (value: number, maximumFractionDigits: number) => new Intl.NumberFormat('en-IN', {
  maximumFractionDigits, minimumFractionDigits: 0, useGrouping: true,
}).format(value);

const international = (value: number, maximumFractionDigits: number) => new Intl.NumberFormat('en-US', {
  maximumFractionDigits, minimumFractionDigits: 0, useGrouping: true,
}).format(value);

const CURRENCY_SYMBOLS: Record<string, string> = {
  INR: '₹', USD: '$', EUR: '€', GBP: '£', JPY: '¥', AUD: 'A$', CAD: 'CA$', SGD: 'S$', CHF: 'CHF ', AED: 'AED ',
};

function scaled(value: number, prefix: string, compact: boolean, precision: number, shortAxis = false, intl = false) {
  const fmt = intl ? international : indian;
  const abs = Math.abs(value);
  const sign = value < 0 ? '-' : '';
  if (abs === 0) return `${prefix}0`;
  if (intl) {
    // International currencies use billion/million (never lakh/crore); values < 1M keep standard commas unless axis >= 1K.
    if (!compact || (shortAxis ? abs < 1_000 : abs < 1_000_000)) {
      return `${sign}${prefix}${international(abs, precision)}`;
    }
    const [divisor, unit] = abs >= 1_000_000_000
      ? [1_000_000_000, shortAxis ? 'B' : ' billion']
      : abs >= 1_000_000
        ? [1_000_000, shortAxis ? 'M' : ' million']
        : [1_000, 'K'];
    return `${sign}${prefix}${international(abs / divisor, precision)}${unit}`;
  }
  // Indian financial rules: < 1,00,000 uses standard Indian commas; >= 1,00,000 uses lakh; >= 1,00,00,000 uses crore.
  if (!compact || abs < 100_000) return `${sign}${prefix}${fmt(abs, precision)}`;
  const lakhRounded = Math.round((abs / 100_000) * 100) / 100;
  const [divisor, unit] = abs >= 10_000_000 || lakhRounded >= 100
    ? [10_000_000, ' crore']
    : [100_000, ' lakh'];
  return `${sign}${prefix}${indian(abs / divisor, precision)}${unit}`;
}

export function formatExactValue(value: unknown, semantic: ColumnSemantic | SemanticType = 'unknown', options: FormatOptions = {}): string {
  return formatValue(value, semantic, { ...options, compact: false, exact: true, surface: 'tooltip' });
}

export function formatValue(value: unknown, semantic: ColumnSemantic | SemanticType = 'unknown', options: FormatOptions = {}): string {
  if (value === null || value === undefined || value === '' || (typeof value === 'number' && Number.isNaN(value))) return '—';
  if (typeof semantic === 'string') semantic = { type: semantic };
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (semantic.type === 'identifier') return String(value);
  if (typeof value === 'string' && !/^[-+]?\d+(?:\.\d+)?$/.test(value.trim())) return value;
  const number = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(number)) return '—';
  const isAxis = options.surface === 'axis';
  const isDashboardTable = options.surface === 'dashboard_table';
  const isTooltip = options.surface === 'tooltip';
  const compact = options.exact ? false : (options.compact ?? (isAxis || isTooltip || isDashboardTable || options.surface === 'answer'));
  const precision = options.precision ?? 2;
  if (semantic.type === 'currency') {
    if (options.surface === 'table') {
      return Number.isInteger(number)
        ? indian(number, 0)
        : indian(number, Math.abs(number) > 0 && Math.abs(number) < 0.01 ? Math.max(6, precision) : Math.max(precision, 4));
    }
    const currency = semantic.currency_unknown ? undefined : (options.currency || semantic.currency);
    const isIntl = Boolean(currency && currency.toUpperCase() !== 'INR');
    const prefix = currency ? (CURRENCY_SYMBOLS[currency.toUpperCase()] ?? `${currency.toUpperCase()} `) : '';
    const axisPrecision = isIntl && isAxis ? 1 : precision;
    return scaled(number, prefix, compact, axisPrecision, isAxis, isIntl);
  }
  if (semantic.type === 'percentage_fraction') return `${indian(number * 100, precision)}%`;
  if (semantic.type === 'percentage') return `${indian(number, precision)}%`;
  if (semantic.type === 'ratio') return `${indian(number, precision)}:1`;
  if (semantic.type === 'count') {
    // Counts must NEVER be converted into lakh or crore; preserve standard Indian comma grouping.
    return indian(number, Number.isInteger(number) ? 0 : precision);
  }
  if (Number.isInteger(number)) return indian(number, 0);
  return indian(number, Math.abs(number) > 0 && Math.abs(number) < 0.01 ? Math.max(6, precision) : Math.max(precision, 4));
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function formatAxisCategory(value: unknown, maxLen = 16): string {
  if (value === null || value === undefined || value === '') return '—';
  const raw = String(value).trim();
  // Format YYYY-MM or YYYY-MM-DD cleanly for charts & tooltips.
  const ym = raw.match(/^(\d{4})-(\d{2})$/);
  if (ym) {
    const mIdx = Number(ym[2]) - 1;
    if (mIdx >= 0 && mIdx < 12) return maxLen >= 30 ? `${MONTHS[mIdx]} ${ym[1]}` : `${MONTHS[mIdx]} '${ym[1].slice(2)}`;
  }
  const ymd = raw.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T\s].*)?$/);
  if (ymd) {
    const mIdx = Number(ymd[2]) - 1;
    if (mIdx >= 0 && mIdx < 12) return maxLen >= 30 ? `${MONTHS[mIdx]} ${Number(ymd[3])}, ${ymd[1]}` : `${MONTHS[mIdx]} ${Number(ymd[3])}`;
  }
  if (raw.length > maxLen) return raw.slice(0, Math.max(1, maxLen - 1)) + '…';
  return raw;
}

export function formatNumber(value: unknown): string { return formatValue(value); }

const STALE_CURRENCY_TAG_RE = /\s*\((?:INR|USD|EUR|GBP|AED|JPY|CAD|AUD|SGD|CHF)(?:\s*[/,&]\s*(?:INR|USD|EUR|GBP|AED|JPY|CAD|AUD|SGD|CHF))*\)\s*$/i;
const STALE_CURRENCY_WORD_RE = /\s+(?:INR|USD|EUR|GBP|AED|JPY|CAD|AUD|SGD|CHF)$/i;

/**
 * Humanize a metric column or widget title without leaving a contradictory source-currency
 * suffix (e.g. "Total Sale Value INR") when the metric is displayed in a converted target currency.
 */
export function formatMetricLabel(label: string, semantic?: ColumnSemantic, isConverted = false): string {
  const base = normalizeColumn(label)
    .split(' ')
    .filter(Boolean)
    .map(w => {
      const lower = w.toLowerCase();
      if (['id', 'kpi', 'roi', 'yoy', 'mom', 'qoq', 'inr', 'usd', 'eur', 'gbp', 'aed', 'jpy', 'cad', 'aud', 'bsp', 'psf', 'sql'].includes(lower)) {
        return lower.toUpperCase();
      }
      return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
    })
    .join(' ');
  const target = semantic?.type === 'currency' ? semantic.currency?.toUpperCase() : undefined;
  if (!target) return base;
  // Strip contradictory currency tags (e.g. "Total Sale Value INR" when displaying EUR, or multi-currency "(EUR / GBP)")
  let cleaned = base.replace(STALE_CURRENCY_TAG_RE, '').trim();
  const suffixMatch = cleaned.match(STALE_CURRENCY_WORD_RE);
  if (suffixMatch && (isConverted || suffixMatch[0].trim().toUpperCase() !== target)) {
    cleaned = cleaned.replace(STALE_CURRENCY_WORD_RE, '').trim();
  }
  return cleaned || base;
}
