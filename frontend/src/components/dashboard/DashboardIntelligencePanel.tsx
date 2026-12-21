import { useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  GitCompareArrows,
  Lightbulb,
  LoaderCircle,
  MessageSquare,
  RefreshCw,
  Send,
  Sparkles,
  TrendingUp,
  X,
} from 'lucide-react';
import type {
  DashboardAnomaly,
  DashboardAskResponse,
  DashboardFilter,
  DashboardIntelligence,
  DashboardWidget,
} from '../../lib/api';

type TabId = 'insights' | 'anomalies' | 'cross_widget' | 'recommendations' | 'ask';

type Props = {
  intelligence: DashboardIntelligence | null;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  activeFilters: DashboardFilter[];
  focusedWidget: DashboardWidget | null;
  initialQuestion: string;
  askResponse: DashboardAskResponse | null;
  asking: boolean;
  onRefresh: () => void;
  onDismissRecommendation: (id: string) => void;
  onAsk: (question: string, widgetId?: string) => void;
  onClearFocusedWidget: () => void;
  onJumpToAsk: (question: string, widgetId?: string) => void;
  activeTab: TabId;
  onTabChange: (tab: TabId) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
};

function formatUpdated(iso?: string | null): string {
  if (!iso) return 'Just now';
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return 'Just now';
    return dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch {
    return 'Just now';
  }
}

export default function DashboardIntelligencePanel({
  intelligence,
  loading,
  refreshing,
  error,
  focusedWidget,
  initialQuestion,
  askResponse,
  asking,
  onRefresh,
  onDismissRecommendation,
  onAsk,
  onClearFocusedWidget,
  onJumpToAsk,
  activeTab,
  onTabChange,
  collapsed,
  onToggleCollapse,
}: Props) {
  const [questionInput, setQuestionInput] = useState(initialQuestion);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  // Sync draft when user clicks "Ask Atlas" or "Investigate" on a widget/anomaly
  const [lastSyncedInit, setLastSyncedInit] = useState(initialQuestion);
  if (initialQuestion !== lastSyncedInit) {
    setLastSyncedInit(initialQuestion);
    if (initialQuestion) setQuestionInput(initialQuestion);
  }

  const insights = intelligence?.insights ?? [];
  const anomalies = intelligence?.anomalies ?? [];
  const crossWidget = intelligence?.cross_widget ?? [];
  const skippedComparisons = intelligence?.skipped_comparisons ?? [];
  const recommendations = intelligence?.recommendations ?? [];

  const statusLabel = refreshing || intelligence?.refreshing
    ? 'Updating'
    : intelligence?.stale
      ? 'Stale'
      : intelligence?.from_cache
        ? 'Cached'
        : 'Live';

  const statusBadgeCls = intelligence?.stale
    ? 'border-[#EAD5A7] bg-[#FDF6E7] text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]'
    : 'border-[#B6C6F2] bg-[#D9E2FF] text-[#14213D] dark:border-[#2E457D] dark:bg-[#1E2F5A] dark:text-[#EEC067]';

  function handleSubmitAsk(e: React.FormEvent) {
    e.preventDefault();
    const q = questionInput.trim();
    if (!q || asking) return;
    onAsk(q, focusedWidget?.id);
  }

  const tabs: Array<{ id: TabId; label: string; count?: number; Icon: typeof TrendingUp }> = [
    { id: 'insights', label: 'Insights', count: insights.length, Icon: TrendingUp },
    { id: 'anomalies', label: 'Anomalies', count: anomalies.length, Icon: AlertTriangle },
    { id: 'cross_widget', label: 'Cross-Widget', count: crossWidget.length, Icon: GitCompareArrows },
    { id: 'recommendations', label: 'Recommendations', count: recommendations.length, Icon: Lightbulb },
    { id: 'ask', label: 'Ask Atlas', Icon: MessageSquare },
  ];

  return (
    <div
      data-testid="dashboard-intelligence-panel"
      className="mb-3 rounded-xl border border-[#D4CCBC] bg-white dark:border-[#293961] dark:bg-[#18264A]"
    >
      {/* Compact Intelligence Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-[#D9E2FF] text-[#14213D] dark:bg-[#1E2F5A] dark:text-[#EEC067]">
            <Sparkles size={13} strokeWidth={1.7} />
          </span>
          <span className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
            Dashboard Intelligence
          </span>
          <span
            data-testid="dashboard-intelligence-status"
            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${statusBadgeCls}`}
          >
            {statusLabel}
          </span>
          {intelligence?.generated_at && (
            <span className="font-mono text-[10px] text-[#3E4A63] dark:text-[#C7CEDE]">
              Updated {formatUpdated(intelligence.generated_at)}
            </span>
          )}
          {anomalies.length > 0 && (
            <span className="rounded border border-[#EAD5A7] bg-[#FDF6E7] px-1.5 py-0.5 font-mono text-[10px] font-medium text-[#8E6420] dark:border-[#5C4924] dark:bg-[#292113] dark:text-[#F2C97D]">
              {anomalies.length} anomal{anomalies.length === 1 ? 'y' : 'ies'}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={refreshing || loading}
            onClick={onRefresh}
            data-testid="dashboard-intelligence-refresh"
            className="inline-flex items-center gap-1 rounded-md border border-[#D4CCBC] bg-[#FCF9F4] px-2 py-1 text-[11px] font-medium text-[#14213D] transition-colors hover:bg-[#EDF2F0] disabled:opacity-50 dark:border-[#293961] dark:bg-[#20315C] dark:text-[#FAF7F2] dark:hover:bg-[#232829]"
          >
            <RefreshCw size={11} className={refreshing ? 'animate-spin' : ''} />
            {refreshing ? 'Analyzing...' : 'Refresh AI'}
          </button>
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label={collapsed ? 'Expand intelligence panel' : 'Collapse intelligence panel'}
            data-testid="dashboard-intelligence-toggle"
            className="rounded-md border border-[#D4CCBC] p-1 text-[#3E4A63] transition-colors hover:bg-[#FCF9F4] hover:text-[#14213D] dark:border-[#293961] dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]"
          >
            {collapsed ? <ChevronDown size={13} /> : <ChevronUp size={13} />}
          </button>
        </div>
      </div>

      {/* Collapsible Body */}
      {!collapsed && (
        <div className="border-t border-[#D4CCBC] px-3.5 pb-3.5 pt-2.5 dark:border-[#293961]">
          {loading && !intelligence ? (
            <div className="flex items-center gap-2 py-3 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
              <LoaderCircle size={13} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
              <span>Analyzing dashboard widgets...</span>
            </div>
          ) : error && !intelligence ? (
            <div className="rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] px-3 py-2 text-xs text-[#943939] dark:border-[#D97777]/30 dark:bg-[#D97777]/10 dark:text-[#E5A3A3]">
              {error}
            </div>
          ) : (
            <>
              {/* Executive Summary */}
              {intelligence?.summary && (
                <p
                  data-testid="dashboard-intelligence-summary"
                  className="mb-2.5 rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] px-3 py-2 text-xs leading-relaxed text-[#14213D] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#DCE1E0]"
                >
                  {intelligence.summary}
                </p>
              )}

              {/* Tabs */}
              <div className="mb-2.5 flex flex-wrap items-center gap-1 border-b border-[#D4CCBC] pb-2 dark:border-[#293961]">
                {tabs.map(({ id, label, count, Icon }) => {
                  const active = activeTab === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      onClick={() => onTabChange(id)}
                      className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                        active
                          ? 'bg-[#1E2F5A] text-[#EEC067] dark:bg-[#1E2F5A] dark:text-[#EEC067]'
                          : 'text-[#3E4A63] hover:bg-[#F6F2EA] hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]'
                      }`}
                    >
                      <Icon size={12} />
                      <span>{label}</span>
                      {typeof count === 'number' && (
                        <span className="font-mono text-[10px] opacity-80">{count}</span>
                      )}
                    </button>
                  );
                })}
              </div>

              {/* Tab Content: Insights */}
              {activeTab === 'insights' && (
                <div className="space-y-1.5">
                  {insights.length === 0 ? (
                    <p className="py-2 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                      No notable statistical shifts detected in the current filter scope.
                    </p>
                  ) : (
                    insights.map(ins => {
                      const isOpen = expandedId === ins.id;
                      return (
                        <div
                          key={ins.id}
                          className="rounded-lg border border-[#D4CCBC] bg-[#FAFCFB] px-3 py-2 text-xs dark:border-[#293961] dark:bg-[#20315C]/60"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-medium text-[#14213D] dark:text-[#FAF7F2]">{ins.title}</span>
                                <span className="rounded bg-[#D9E2FF] px-1.5 py-0.5 font-mono text-[10px] text-[#14213D] dark:bg-[#1E2F5A] dark:text-[#EEC067]">
                                  {ins.confidence}
                                </span>
                                {ins.completeness === 'partial_sample' && (
                                  <span className="rounded bg-[#FDF6E7] px-1.5 py-0.5 font-mono text-[10px] text-[#8E6420] dark:bg-[#D6A85C]/15 dark:text-[#EAD5A7]">
                                    sample {ins.sampled_rows}/{ins.total_rows}
                                  </span>
                                )}
                              </div>
                              <p className="mt-0.5 text-[11.5px] text-[#4C5C57] dark:text-[#B6BFBC]">{ins.summary}</p>
                            </div>
                            <div className="flex shrink-0 items-center gap-1">
                              <button
                                type="button"
                                onClick={() =>
                                  onJumpToAsk(
                                    `Explain the evidence behind "${ins.title}" in ${ins.widget_title}`,
                                    ins.widget_id,
                                  )
                                }
                                className="rounded border border-[#D4CCBC] px-2 py-0.5 text-[10px] font-medium text-[#14213D] hover:bg-[#D9E2FF] dark:border-[#293961] dark:text-[#EEC067] dark:hover:bg-[#1E2F5A]"
                              >
                                Explain
                              </button>
                              <button
                                type="button"
                                onClick={() => setExpandedId(isOpen ? null : ins.id)}
                                className="rounded p-0.5 text-[#3E4A63] hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:text-[#FAF7F2]"
                              >
                                {isOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                              </button>
                            </div>
                          </div>
                          {isOpen && (
                            <div className="mt-2 flex flex-wrap gap-2 border-t border-[#D4CCBC] pt-1.5 font-mono text-[10px] text-[#3E4A63] dark:border-[#293961] dark:text-[#C7CEDE]">
                              <span>Widget: {ins.widget_title}</span>
                              <span>Metric: {ins.metric}</span>
                              {ins.period && <span>Period: {ins.period}</span>}
                              {ins.evidence.map((ev, i) => (
                                <span key={i}>
                                  {ev.label}: {String(ev.value)}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              )}

              {/* Tab Content: Anomalies */}
              {activeTab === 'anomalies' && (
                <div className="space-y-1.5">
                  {anomalies.length === 0 ? (
                    <p className="py-2 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                      No statistically significant anomalies detected (minimum 4 observations required per series).
                    </p>
                  ) : (
                    anomalies.map((a: DashboardAnomaly) => (
                      <div
                        key={a.id}
                        className="flex items-start justify-between gap-2 rounded-lg border border-[#EAD5A7] bg-[#FDF6E7]/60 px-3 py-2 text-xs dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/10"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-medium text-[#14213D] dark:text-[#FAF7F2]">
                              {a.widget_title} · {a.dimension_label}
                            </span>
                            <span className="rounded bg-[#C45151]/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase text-[#A43B3B] dark:text-[#E59898]">
                              {a.severity}
                            </span>
                            <span className="font-mono text-[10px] text-[#3E4A63] dark:text-[#C7CEDE]">
                              {a.method} (n={a.sample_size})
                            </span>
                          </div>
                          <p className="mt-0.5 text-[11.5px] text-[#4C5C57] dark:text-[#D1D7D5]">{a.summary}</p>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            onJumpToAsk(
                              `Investigate the anomaly for ${a.dimension_label} on ${a.metric} in ${a.widget_title} and show supporting breakdown.`,
                              a.widget_id,
                            )
                          }
                          className="shrink-0 rounded border border-[#D6A85C]/50 px-2 py-0.5 text-[10px] font-medium text-[#8E6420] hover:bg-[#FDF6E7] dark:text-[#EAD5A7] dark:hover:bg-[#D6A85C]/20"
                        >
                          Investigate
                        </button>
                      </div>
                    ))
                  )}
                </div>
              )}

              {/* Tab Content: Cross-Widget */}
              {activeTab === 'cross_widget' && (
                <div className="space-y-1.5">
                  {crossWidget.length === 0 && skippedComparisons.length === 0 ? (
                    <p className="py-2 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                      No compatible cross-widget relationships found for the current widgets.
                    </p>
                  ) : (
                    <>
                      {crossWidget.map(cw => (
                        <div
                          key={cw.id}
                          className="rounded-lg border border-[#D4CCBC] bg-[#FAFCFB] px-3 py-2 text-xs dark:border-[#293961] dark:bg-[#20315C]/60"
                        >
                          <div className="font-medium text-[#14213D] dark:text-[#FAF7F2]">
                            {cw.widget_titles.join(' vs. ')}
                          </div>
                          <p className="mt-0.5 text-[11.5px] text-[#4C5C57] dark:text-[#B6BFBC]">{cw.summary}</p>
                          <p className="mt-1 text-[10px] text-[#3E4A63] dark:text-[#C7CEDE]">{cw.caveat}</p>
                        </div>
                      ))}
                      {skippedComparisons.length > 0 && (
                        <div className="rounded-lg border border-dashed border-[#D4CCBC] px-3 py-1.5 text-[11px] text-[#3E4A63] dark:border-[#293961] dark:text-[#C7CEDE]">
                          Skipped incompatible comparisons:{' '}
                          {skippedComparisons.map(s => `${s.widget_titles.join(' vs. ')} (${s.reason})`).join('; ')}
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}

              {/* Tab Content: Recommendations */}
              {activeTab === 'recommendations' && (
                <div className="space-y-1.5">
                  {recommendations.length === 0 ? (
                    <p className="py-2 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                      No pending recommendations for this dashboard.
                    </p>
                  ) : (
                    recommendations.map(rec => (
                      <div
                        key={rec.id}
                        className="rounded-lg border border-[#D4CCBC] bg-[#FAFCFB] px-3 py-2 text-xs dark:border-[#293961] dark:bg-[#20315C]/60"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <div className="font-medium text-[#14213D] dark:text-[#FAF7F2]">{rec.title}</div>
                            <p className="mt-0.5 text-[11px] text-[#4C5C57] dark:text-[#B6BFBC]">
                              <span className="font-semibold">Observation:</span> {rec.observation}
                            </p>
                            <p className="mt-0.5 text-[11px] text-[#14213D] dark:text-[#DCE1E0]">
                              <span className="font-semibold text-[#14213D] dark:text-[#EEC067]">Suggestion:</span>{' '}
                              {rec.recommendation}
                            </p>
                            <p className="mt-0.5 text-[10px] text-[#3E4A63] dark:text-[#C7CEDE]">{rec.limitations}</p>
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            {rec.suggested_question && (
                              <button
                                type="button"
                                onClick={() => onJumpToAsk(rec.suggested_question!, rec.widget_id ?? undefined)}
                                className="rounded border border-[#B6C6F2] bg-[#D9E2FF] px-2 py-0.5 text-[10px] font-medium text-[#14213D] hover:bg-[#C7D4FA] dark:border-[#2E457D] dark:bg-[#1E2F5A] dark:text-[#EEC067]"
                              >
                                Investigate
                              </button>
                            )}
                            <button
                              type="button"
                              title="Dismiss recommendation"
                              onClick={() => onDismissRecommendation(rec.id)}
                              className="rounded p-1 text-[#3E4A63] hover:bg-[#EDF2F0] hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:bg-[#232829] dark:hover:text-[#FAF7F2]"
                            >
                              <X size={12} />
                            </button>
                          </div>
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}

              {/* Tab Content: Ask Atlas (Dashboard-Aware Conversational Analysis) */}
              {activeTab === 'ask' && (
                <div className="space-y-2.5">
                  {focusedWidget && (
                    <div className="flex items-center justify-between rounded-md border border-[#B6C6F2] bg-[#D9E2FF] px-2.5 py-1 text-[11px] text-[#14213D] dark:border-[#2E457D] dark:bg-[#1E2F5A] dark:text-[#EEC067]">
                      <span>Scoped to widget: <strong>{focusedWidget.title}</strong></span>
                      <button type="button" onClick={onClearFocusedWidget} className="hover:opacity-75">
                        <X size={12} />
                      </button>
                    </div>
                  )}
                  <form onSubmit={handleSubmitAsk} className="flex items-center gap-2">
                    <input
                      type="text"
                      value={questionInput}
                      onChange={e => setQuestionInput(e.target.value)}
                      placeholder="Ask Atlas about this dashboard, a widget, or an anomaly..."
                      data-testid="dashboard-ask-input"
                      className="min-w-0 flex-1 rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] px-3 py-1.5 text-xs text-[#14213D] placeholder:text-[#3E4A63] focus:border-[#14213D] focus:outline-none dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#FAF7F2] dark:placeholder:text-[#C7CEDE] dark:focus:border-[#EEC067]"
                    />
                    <button
                      type="submit"
                      disabled={asking || !questionInput.trim()}
                      data-testid="dashboard-ask-submit"
                      className="inline-flex items-center gap-1 rounded-lg bg-[#14213D] px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#0B8567] disabled:opacity-50 dark:bg-[#EEC067] dark:text-[#0B132B] dark:hover:bg-[#49AD92]"
                    >
                      {asking ? <LoaderCircle size={12} className="animate-spin" /> : <Send size={12} />}
                      Ask
                    </button>
                  </form>

                  {askResponse && (
                    <div
                      data-testid="dashboard-ask-response"
                      className="rounded-lg border border-[#D4CCBC] bg-[#FAFCFB] p-3 text-xs dark:border-[#293961] dark:bg-[#0F1833]"
                    >
                      <p className="leading-relaxed text-[#14213D] dark:text-[#FAF7F2]">{askResponse.answer}</p>
                      {askResponse.description && (
                        <p className="mt-1 text-[11px] text-[#3E4A63] dark:text-[#C7CEDE]">{askResponse.description}</p>
                      )}
                      {askResponse.limitations?.length > 0 && (
                        <p className="mt-1.5 text-[10.5px] text-[#8E6420] dark:text-[#EAD5A7]">
                          {askResponse.limitations[0]}
                        </p>
                      )}
                      {askResponse.follow_up_suggestions?.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {askResponse.follow_up_suggestions.slice(0, 3).map((s, idx) => (
                            <button
                              key={idx}
                              type="button"
                              onClick={() => {
                                setQuestionInput(s);
                                onAsk(s, focusedWidget?.id);
                              }}
                              className="rounded-full border border-[#D4CCBC] bg-white px-2.5 py-0.5 text-[10.5px] text-[#14213D] hover:border-[#14213D] hover:text-[#14213D] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE] dark:hover:border-[#EEC067] dark:hover:text-[#EEC067]"
                            >
                              {s}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
