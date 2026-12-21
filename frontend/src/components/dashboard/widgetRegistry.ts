/**
 * Controlled React Widget Component Registry (Phase 5.2).
 *
 * Ensures AI-generated and user-created dashboards render ONLY through
 * approved, validated components — never arbitrary generated markup.
 */
import type { DashboardWidget } from '../../lib/api';
import { CHART_REGISTRY, type ChartType } from '../../lib/chartContract';

export type ApprovedWidgetKind = 'kpi' | 'chart' | 'table';

const APPROVED_KINDS = new Set<ApprovedWidgetKind>(['kpi', 'chart', 'table']);
const APPROVED_CHARTS = new Set<ChartType>(CHART_REGISTRY.map(c => c.type));

export type WidgetSpecValidation = {
  valid: boolean;
  kind: ApprovedWidgetKind;
  issues: string[];
};

export function validateWidgetSpec(widget: DashboardWidget): WidgetSpecValidation {
  const issues: string[] = [];
  if (!widget || typeof widget !== 'object') {
    return { valid: false, kind: 'table', issues: ['Missing widget specification.'] };
  }
  const rawKind = String(widget.widget_type || 'table') as ApprovedWidgetKind;
  const kind: ApprovedWidgetKind = APPROVED_KINDS.has(rawKind) ? rawKind : 'table';
  if (!APPROVED_KINDS.has(rawKind)) {
    issues.push(`Unsupported widget_type '${String(widget.widget_type)}'; defaulting to table.`);
  }
  if (!widget.id || !String(widget.id).trim()) {
    issues.push('Widget is missing an identifier.');
  }
  if (!widget.title || !String(widget.title).trim()) {
    issues.push('Widget is missing a title.');
  }
  const ct = widget.visualization?.chart_type;
  if (kind === 'chart' && ct && !APPROVED_CHARTS.has(ct)) {
    issues.push(`Unsupported chart_type '${String(ct)}' not present in controlled CHART_REGISTRY.`);
  }
  return { valid: issues.length === 0, kind, issues };
}
