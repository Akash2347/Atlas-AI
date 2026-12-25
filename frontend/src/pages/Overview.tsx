import { useEffect, useState } from 'react';
import {
  ArrowRight,
  Cpu,
  Database,
  FileSpreadsheet,
  LayoutDashboard,
  MessageSquareText,
  Plus,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { toast } from 'sonner';
import { api, type Chat, type DashboardData, type Overview as OverviewData } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import type { Page } from '../components/Layout';
import DashboardCanvas from '../components/dashboard/DashboardCanvas';
import MinimalPillSelect from '../components/MinimalPillSelect';
import DeleteDashboardModal from '../components/dashboard/DeleteDashboardModal';
import { Badge, Button, CollapsibleDeleteItem, DashboardSkeleton, Empty, LinkArrow, SectionHeading } from '../components/UI';
import { useDeleteCollapse } from '../lib/useDeleteCollapse';
import { dateLabel } from '../lib/utils';

type Props = {
  data: OverviewData | null;
  chats: Chat[];
  setPage: (p: Page) => void;
  newChat: () => void;
  openChat: (id: number) => void;
};

type SavedDashboardSummary = {
  dashboard_id: string;
  title: string;
  version: number;
  chat_id?: number | null;
  updated_at: string;
};

function providerDisplayName(provider?: string): string {
  if (provider === 'gemini') return 'Google Gemini';
  return 'AMD Token Lab';
}

export default function Overview({ data, chats, setPage, newChat, openChat }: Props) {
  const [dashboards, setDashboards] = useState<SavedDashboardSummary[]>([]);
  const [dashboardsLoaded, setDashboardsLoaded] = useState(false);
  const [selectedDashId, setSelectedDashId] = useState<string | null>(null);
  const [activeDashboard, setActiveDashboard] = useState<DashboardData | null>(null);
  const [loadingDash, setLoadingDash] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<SavedDashboardSummary | null>(null);
  const [deletingDash, setDeletingDash] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const dashDelete = useDeleteCollapse();

  useEffect(() => {
    let active = true;
    api
      .dashboards()
      .then(list => {
        if (!active) return;
        setDashboards(list);
        if (list.length > 0) {
          setSelectedDashId(prev => (prev && list.some(d => d.dashboard_id === prev) ? prev : list[0].dashboard_id));
        } else {
          setSelectedDashId(null);
          setActiveDashboard(null);
        }
      })
      .catch(() => {
        if (active) setDashboards([]);
      })
      .finally(() => {
        if (active) setDashboardsLoaded(true);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!selectedDashId) return;
    let active = true;
    setLoadingDash(true);
    api
      .dashboard(selectedDashId)
      .then(detail => {
        if (active) setActiveDashboard(detail);
      })
      .catch(() => {
        if (active) setActiveDashboard(null);
      })
      .finally(() => {
        if (active) setLoadingDash(false);
      });
    return () => {
      active = false;
    };
  }, [selectedDashId]);

  const selectedSummary = dashboards.find(d => d.dashboard_id === selectedDashId) ?? null;
  const activeProvider = data?.provider ?? 'amd';
  const totalSources = (data?.connected_databases ?? 0) + (data?.loaded_sheets ?? 0);

  function handleDashboardDeleted(deletedId: string) {
    setDashboards(prev => {
      const remaining = prev.filter(d => d.dashboard_id !== deletedId);
      setSelectedDashId(cur => {
        if (cur !== deletedId) return cur;
        return remaining.length > 0 ? remaining[0].dashboard_id : null;
      });
      if (remaining.length === 0) setActiveDashboard(null);
      return remaining;
    });
    if (activeDashboard?.dashboard_id === deletedId) {
      setActiveDashboard(null);
    }
  }

  async function handleConfirmOverviewDelete() {
    if (!deleteTarget || deletingDash) return;
    setDeletingDash(true);
    setDeleteErr(null);
    const removed = deleteTarget;
    try {
      await dashDelete.runDelete(
        removed.dashboard_id,
        async () => {
          await api.deleteDashboard(removed.dashboard_id);
          setDeleteTarget(null);
        },
        () => {
          handleDashboardDeleted(removed.dashboard_id);
          toast.success(`Deleted dashboard "${removed.title}".`);
        },
      );
    } catch (err) {
      const safe = sanitizeErrorMessage(err, 'dashboard');
      setDeleteErr(safe);
      toast.error(safe);
    } finally {
      setDeletingDash(false);
    }
  }

  return (
    <div className="space-y-6">
      <SectionHeading
        title="Dashboard"
        description="Monitor connected data sources, saved analytical dashboards, and recent query activity."
        action={
          <>
            <Button variant="ghost" onClick={() => setPage('sources')}>
              Data sources
            </Button>
            <Button onClick={newChat}>
              <Plus size={15} strokeWidth={2} />
              New analysis
            </Button>
          </>
        }
      />

      {/* Compact Swiss KPI Strip */}
      <section aria-label="Workspace summary" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {[
          {
            label: 'Connected databases',
            value: data?.connected_databases ?? '—',
            detail: `${data?.loaded_sheets ?? 0} spreadsheet ${(data?.loaded_sheets ?? 0) === 1 ? 'sheet' : 'sheets'} loaded`,
          },
          {
            label: 'Discovered tables',
            value: data?.table_count ?? '—',
            detail: 'Indexed relational schemas',
          },
          {
            label: 'Saved dashboards',
            value: dashboardsLoaded ? dashboards.length : '—',
            detail: dashboards.length > 0 ? 'Live interactive views' : 'Create from Chat',
          },
          {
            label: 'Conversations',
            value: data?.saved_chats ?? chats.length,
            detail: 'Saved analytical threads',
          },
        ].map(stat => (
          <article key={stat.label} className="card px-5 py-4">
            <div className="text-xs font-medium text-[#3E4A63] dark:text-[#C5C9D0]">
              {stat.label}
            </div>
            <div className="mt-2 font-display text-[26px] font-semibold leading-none tracking-[-0.02em] tabular-nums text-[#14213D] dark:text-[#FAF7F2]">
              {stat.value}
            </div>
            <div className="mt-2 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{stat.detail}</div>
          </article>
        ))}
      </section>

      {/* Live Saved Analytical Dashboards */}
      <section aria-label="Analytical dashboards" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="font-display text-base font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              Analytical dashboards
            </h2>
            <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
              Live dashboards built from your connected databases with currency, filter, and drill-down support
            </p>
          </div>
          {dashboards.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              {dashboards.length > 1 && (
                <MinimalPillSelect
                  ariaLabel="Select saved dashboard"
                  value={selectedDashId ?? ''}
                  onChange={setSelectedDashId}
                  placement="bottom-right"
                  size="sm"
                  className="max-w-[280px]"
                  options={dashboards.map(d => ({
                    value: d.dashboard_id,
                    label: `${d.title} (v${d.version})`,
                  }))}
                />
              )}
              {selectedSummary?.chat_id && (
                <Button
                  variant="ghost"
                  className="!py-1.5 !text-xs"
                  onClick={() => openChat(selectedSummary.chat_id!)}
                >
                  Open in chat
                  <ArrowRight size={13} strokeWidth={1.5} />
                </Button>
              )}
              {selectedSummary && (!activeDashboard || activeDashboard.role === 'owner') && (
                <button
                  type="button"
                  data-testid="overview-delete-dashboard-btn"
                  onClick={() => {
                    setDeleteErr(null);
                    setDeleteTarget(selectedSummary);
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[#F1C5C5] bg-white px-2.5 py-1.5 text-xs font-medium text-[#B43C3C] transition-colors hover:bg-[#FDEEEE] dark:border-[#5E2A2A] dark:bg-[#1C1E22] dark:text-[#F09A9A] dark:hover:bg-[#2A1617]"
                >
                  <Trash2 size={13} strokeWidth={1.5} />
                  Delete
                </button>
              )}
            </div>
          )}
        </div>

        {!dashboardsLoaded || loadingDash ? (
          <DashboardSkeleton />
        ) : activeDashboard ? (
          <CollapsibleDeleteItem
            collapsing={dashDelete.isCollapsing(activeDashboard.dashboard_id)}
            testId={`dashboard-collapse-${activeDashboard.dashboard_id}`}
          >
            <DashboardCanvas initialDashboard={activeDashboard} onDeleted={handleDashboardDeleted} />
          </CollapsibleDeleteItem>
        ) : (
          <div className="card flex flex-wrap items-center justify-between gap-4 p-6">
            <div className="flex items-start gap-3.5">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#D4CCBC] bg-[#F6F2EA] text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#24272D] dark:text-[#C5C9D0]">
                <LayoutDashboard size={18} strokeWidth={1.5} />
              </div>
              <div>
                <h3 className="text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  No dashboards saved yet
                </h3>
                <p className="mt-1 max-w-xl text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
                  Ask Atlas in Chat to build a dashboard from your connected sources. Saved
                  dashboards appear here with live KPIs, trend charts, filters, and exports.
                </p>
              </div>
            </div>
            <Button onClick={newChat}>
              Create in chat
              <ArrowRight size={14} strokeWidth={1.5} />
            </Button>
          </div>
        )}
      </section>

      {/* Operational Grid: Connected Sources & Recent Activity */}
      <section className="grid gap-5 xl:grid-cols-[1.25fr_1fr]">
        {/* Connected Data Sources */}
        <div className="card p-5">
          <div className="mb-4 flex items-center justify-between gap-3 border-b border-[#D4CCBC] pb-3.5 dark:border-[#2C3038]">
            <div>
              <h2 className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Data source status
              </h2>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                {totalSources > 0
                  ? `${totalSources} connected ${totalSources === 1 ? 'source' : 'sources'} available for verified queries`
                  : 'Connect a SQL database or upload a spreadsheet to begin'}
              </p>
            </div>
            <button type="button" onClick={() => setPage('sources')}>
              <LinkArrow>Manage</LinkArrow>
            </button>
          </div>

          {(data?.sources?.length ?? 0) > 0 ? (
            <div className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
              {data?.sources.slice(0, 6).map(source => {
                const isSheet = source.kind === 'excel' || source.kind === 'file';
                const schemaState = data?.schema_status?.[source.id];
                const hasErr = schemaState === 'inspection_error';
                return (
                  <div
                    key={source.id}
                    className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                        {isSheet ? (
                          <FileSpreadsheet size={16} strokeWidth={1.5} />
                        ) : (
                          <Database size={16} strokeWidth={1.5} />
                        )}
                      </div>
                      <div className="min-w-0">
                        <div className="truncate text-[13px] font-medium text-[#14213D] dark:text-[#FAF7F2]">
                          {source.label}
                        </div>
                        <div className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                          {source.kind === 'mssql'
                            ? 'Microsoft SQL Server'
                            : source.kind === 'mysql'
                              ? 'MySQL'
                              : source.kind === 'postgresql'
                                ? 'PostgreSQL'
                                : isSheet
                                  ? 'Spreadsheet'
                                  : source.kind.toUpperCase()}
                        </div>
                      </div>
                    </div>
                    <Badge tone={hasErr ? 'warn' : 'good'}>
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          hasErr
                            ? 'bg-[#A97928] dark:bg-[#D6A85C]'
                            : 'bg-[#168B61] dark:bg-[#55B88A]'
                        }`}
                      />
                      {hasErr ? 'Needs check' : 'Connected'}
                    </Badge>
                  </div>
                );
              })}
            </div>
          ) : (
            <Empty
              title="No sources connected"
              description="Connect a SQL database or upload an Excel or CSV workbook to run queries."
              icon={<Database size={18} strokeWidth={1.5} />}
              action={
                <Button onClick={() => setPage('sources')}>
                  <Plus size={14} strokeWidth={1.5} />
                  Add source
                </Button>
              }
            />
          )}
        </div>

        {/* Right Column: Recent Activity + Model Routing */}
        <div className="space-y-5">
          <div className="card p-5">
            <div className="mb-3.5 flex items-center justify-between gap-3 border-b border-[#D4CCBC] pb-3.5 dark:border-[#2C3038]">
              <div>
                <h2 className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Recent query activity
                </h2>
                <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  Resume a previous analytical conversation
                </p>
              </div>
              {chats.length > 0 && (
                <button type="button" onClick={() => setPage('history')}>
                  <LinkArrow>History</LinkArrow>
                </button>
              )}
            </div>

            {chats.length > 0 ? (
              <div className="space-y-1">
                {chats.slice(0, 5).map(chat => (
                  <button
                    type="button"
                    onClick={() => openChat(chat.id)}
                    key={chat.id}
                    className="flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left transition-colors duration-150 hover:bg-[#F6F2EA] dark:hover:bg-[#24272D]"
                  >
                    <MessageSquareText
                      size={15}
                      strokeWidth={1.5}
                      className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-xs font-medium text-[#14213D] dark:text-[#FAF7F2]">
                        {chat.title}
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] tabular-nums text-[#6E778C] dark:text-[#8B919E]">
                        {dateLabel(chat.updated_at)}
                      </div>
                    </div>
                    <ArrowRight size={14} strokeWidth={1.5} className="shrink-0 text-[#6E778C] dark:text-[#8B919E]" />
                  </button>
                ))}
              </div>
            ) : (
              <p className="py-6 text-center text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                No conversations yet. Start a new analysis to see recent activity here.
              </p>
            )}
          </div>

          {/* Active Model Routing Summary */}
          <div className="card p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Cpu size={15} strokeWidth={1.5} className="text-[#3E4A63] dark:text-[#C5C9D0]" />
                <h2 className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Active model routing
                </h2>
              </div>
              <button type="button" onClick={() => setPage('settings')}>
                <LinkArrow>Configure</LinkArrow>
              </button>
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2">
              <div className="rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] px-3 py-2.5 dark:border-[#2C3038] dark:bg-[#141619]">
                <div className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">SQL generation</div>
                <div className="mt-1 truncate text-xs font-medium text-[#14213D] dark:text-[#FAF7F2]">
                  {providerDisplayName(activeProvider)}
                </div>
                <div className="mt-0.5 truncate font-mono text-[11px] text-[#14213D] dark:text-[#EEC067]">
                  {data?.model ?? 'DeepSeek-V4.1-Flash'}
                </div>
              </div>
              <div className="rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] px-3 py-2.5 dark:border-[#2C3038] dark:bg-[#141619]">
                <div className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                  Result interpretation
                </div>
                <div className="mt-1 truncate text-xs font-medium text-[#14213D] dark:text-[#FAF7F2]">
                  Local verifier
                </div>
                <div className="mt-0.5 truncate font-mono text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                  {data?.models?.schema || 'Configured local model'}
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      <footer className="flex flex-wrap items-center gap-2 border-t border-[#D4CCBC] pt-4 text-xs text-[#3E4A63] dark:border-[#2C3038] dark:text-[#C5C9D0]">
        <ShieldCheck size={15} strokeWidth={1.5} className="text-[#168B61] dark:text-[#55B88A]" />
        <span>Queries, credentials, and results remain on your local application server</span>
      </footer>
      {deleteTarget && (
        <DeleteDashboardModal
          dashboardTitle={deleteTarget.title}
          deleting={deletingDash}
          error={deleteErr}
          onConfirm={() => void handleConfirmOverviewDelete()}
          onCancel={() => {
            if (!deletingDash) {
              setDeleteTarget(null);
              setDeleteErr(null);
            }
          }}
        />
      )}
    </div>
  );
}
