import {
  ArrowRight,
  BarChart3,
  BookOpenText,
  BrainCircuit,
  Database,
  FileSpreadsheet,
  MessageSquareText,
  Plus,
  ShieldCheck,
  Sparkles,
  Zap,
} from 'lucide-react';
import type { Chat, Overview as OverviewData } from '../lib/api';
import type { Page } from '../components/Layout';
import { Badge, Button, Empty, LinkArrow, SectionHeading } from '../components/UI';
import { dateLabel } from '../lib/utils';

type Props = {
  data: OverviewData | null;
  chats: Chat[];
  setPage: (p: Page) => void;
  newChat: () => void;
  openChat: (id: number) => void;
};

export default function Overview({ data, chats, setPage, newChat, openChat }: Props) {
  return (
    <div className="space-y-7">
      <SectionHeading
        eyebrow="EXECUTIVE SUMMARY"
        title="Workspace Overview"
        description="Monitor connected data sources, active AI models, and recent analytical conversations."
        action={
          <Badge tone="good">
            <span className="h-1.5 w-1.5 rounded-full bg-[#10B981] dark:bg-[#34D399]" />
            Workspace Ready
          </Badge>
        }
      />

      {/* Swiss Grid Hero Card */}
      <section className="card relative overflow-hidden p-6 sm:p-8">
        <div className="grid items-center gap-8 xl:grid-cols-[1.35fr_0.65fr]">
          <div>
            <span className="inline-flex items-center gap-1.5 rounded-full border border-[#BFDBFE] bg-[#EFF6FF] px-3 py-1 text-[11px] font-semibold text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
              <Sparkles size={12} />
              Atlas AI Enterprise Analytics
            </span>
            <h2 className="mt-4 font-display text-2xl font-bold leading-tight tracking-tight text-[#111827] dark:text-[#F1F5F9] sm:text-3xl">
              Turn raw databases & spreadsheets into verified answers.
            </h2>
            <p className="mt-2.5 max-w-xl text-sm leading-6 text-[#64748B] dark:text-[#94A3B8]">
              Connect SQL databases or upload Excel and CSV files, ask questions in plain English,
              and inspect grounded results across tables, pivots, charts, and verified SQL.
            </p>
            <div className="mt-6 flex flex-wrap gap-2.5">
              <Button onClick={newChat}>
                Start New Analysis <ArrowRight size={15} />
              </Button>
              <Button variant="ghost" onClick={() => setPage('sources')}>
                Manage Data Sources
              </Button>
            </div>
          </div>

          {/* Clean Swiss Grid Mini Bar Chart Preview */}
          <div className="hidden rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] p-5 dark:border-[#29384F] dark:bg-[#111C31] xl:block">
            <div className="flex items-center justify-between text-xs">
              <span className="font-bold text-[#111827] dark:text-[#F1F5F9]">
                Live Query Pipeline
              </span>
              <span className="rounded-full bg-[#ECFDF5] px-2 py-0.5 text-[10px] font-semibold text-[#059669] dark:bg-[#34D399]/14 dark:text-[#34D399]">
                Read-Only Verified
              </span>
            </div>
            <div className="mt-5 flex h-28 items-end justify-between gap-2.5 px-1">
              {[42, 74, 56, 88, 65, 96, 78, 90].map((height, i) => (
                <div
                  key={i}
                  className="flex-1 rounded-t-md bg-[#2563EB]/85 transition-all dark:bg-[#60A5FA]/85"
                  style={{ height: `${height}%`, opacity: i % 2 === 0 ? 0.65 : 1 }}
                />
              ))}
            </div>
            <div className="mt-3 flex items-center justify-between border-t border-[#E2E8F0] pt-2.5 text-[11px] text-[#64748B] dark:border-[#29384F] dark:text-[#94A3B8]">
              <span>Schema → SQL → Grounded Answer</span>
              <span className="font-semibold text-[#2563EB] dark:text-[#60A5FA]">Active</span>
            </div>
          </div>
        </div>
      </section>

      {/* KPI Metrics Grid */}
      <section className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {[
          {
            title: 'Connected Databases',
            value: data?.connected_databases ?? '—',
            detail: 'Active SQL connections',
            Icon: Database,
            tint: 'border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]',
          },
          {
            title: 'Discovered Tables',
            value: data?.table_count ?? '—',
            detail: 'Indexed relational schemas',
            Icon: BarChart3,
            tint: 'border-[#BAE6FD] bg-[#F0F9FF] text-[#0284C7] dark:border-[#38BDF8]/35 dark:bg-[#38BDF8]/14 dark:text-[#38BDF8]',
          },
          {
            title: 'Spreadsheet Sheets',
            value: data?.loaded_sheets ?? '—',
            detail: 'Loaded Excel & CSV tabs',
            Icon: FileSpreadsheet,
            tint: 'border-[#A7F3D0] bg-[#ECFDF5] text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]',
          },
          {
            title: 'Conversations',
            value: data?.saved_chats ?? '—',
            detail: 'Saved analytical threads',
            Icon: MessageSquareText,
            tint: 'border-[#DDD6FE] bg-[#F5F3FF] text-[#7C3AED] dark:border-[#A78BFA]/35 dark:bg-[#A78BFA]/15 dark:text-[#C4B5FD]',
          },
        ].map(stat => (
          <article key={stat.title} className="card p-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="text-xs font-semibold uppercase tracking-[0.05em] text-[#64748B] dark:text-[#94A3B8]">
                  {stat.title}
                </div>
                <div className="mt-2 font-display text-3xl font-bold tracking-tight tabular-nums text-[#111827] dark:text-[#F1F5F9]">
                  {stat.value}
                </div>
              </div>
              <div
                className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border ${stat.tint}`}
              >
                <stat.Icon size={18} />
              </div>
            </div>
            <div className="mt-2 text-xs text-[#64748B] dark:text-[#94A3B8]">{stat.detail}</div>
          </article>
        ))}
      </section>

      {/* AI Model Routing */}
      <section className="card p-5">
        <div className="mb-3.5 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="font-display text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">
              AI Model Routing
            </h3>
            <p className="text-xs text-[#64748B] dark:text-[#94A3B8]">
              Configured SQL generation and local schema/result verification engines
            </p>
          </div>
          <Badge tone="accent">
            <Zap size={12} /> {(data?.provider ?? 'nvidia').toUpperCase()} SQL Generation
          </Badge>
        </div>
        <div className="grid gap-3 md:grid-cols-2">
          {Object.entries(data?.models ?? {}).map(([stage, model]) => (
            <div
              key={stage}
              className="rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] px-4 py-3 dark:border-[#29384F] dark:bg-[#111C31]"
            >
              <div className="text-[10px] font-bold uppercase tracking-[0.08em] text-[#64748B] dark:text-[#94A3B8]">
                {stage === 'sql' ? 'SQL Query Generation' : 'Schema & Result Interpretation'}
              </div>
              <div className="mt-1 break-all font-mono text-xs font-semibold text-[#111827] dark:text-[#F1F5F9]">
                {typeof model === 'string' ? model : `${model.provider} · ${model.model}`}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Connected Sources & Recent Activity */}
      <section className="grid gap-5 xl:grid-cols-[1.25fr_1fr]">
        <div className="card p-6">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h3 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
                Connected Data Sources
              </h3>
              <p className="mt-0.5 text-xs text-[#64748B] dark:text-[#94A3B8]">
                Sources currently accessible to Atlas AI
              </p>
            </div>
            <button
              type="button"
              onClick={() => setPage('sources')}
              className="text-xs font-semibold"
            >
              <LinkArrow>Manage</LinkArrow>
            </button>
          </div>

          {(data?.sources?.length ?? 0) > 0 ? (
            <div className="space-y-2.5">
              {data?.sources.slice(0, 6).map(source => {
                const isSheet = source.kind === 'excel' || source.kind === 'file';
                return (
                  <div
                    key={source.id}
                    className="flex items-center gap-3 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] p-3 dark:border-[#29384F] dark:bg-[#111C31]"
                  >
                    <div
                      className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border ${
                        isSheet
                          ? 'border-[#A7F3D0] bg-[#ECFDF5] text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]'
                          : 'border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]'
                      }`}
                    >
                      {isSheet ? <FileSpreadsheet size={17} /> : <Database size={17} />}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-xs font-bold text-[#111827] dark:text-[#F1F5F9]">
                        {source.label}
                      </div>
                      <div className="mt-0.5 text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                        {source.kind === 'mssql'
                          ? 'Microsoft SQL Server'
                          : source.kind === 'mysql'
                            ? 'MySQL'
                            : source.kind === 'postgresql'
                              ? 'PostgreSQL'
                              : isSheet
                                ? 'Spreadsheet Sheet'
                                : source.kind.toUpperCase()}
                      </div>
                    </div>
                    <Badge tone="good">Ready</Badge>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="rounded-xl border border-dashed border-[#CBD5E1] bg-[#F8FAFC] p-6 text-center dark:border-[#384B66] dark:bg-[#111C31]">
              <Database size={22} className="mx-auto text-[#2563EB] dark:text-[#60A5FA]" />
              <h4 className="mt-2.5 text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">
                No sources connected
              </h4>
              <p className="mt-1 text-xs text-[#64748B] dark:text-[#94A3B8]">
                Connect a SQL database or upload an Excel/CSV workbook to begin.
              </p>
              <Button className="mt-4" onClick={() => setPage('sources')}>
                <Plus size={14} /> Add Source
              </Button>
            </div>
          )}
        </div>

        <div className="card p-6">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h3 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
                Recent Activity
              </h3>
              <p className="mt-0.5 text-xs text-[#64748B] dark:text-[#94A3B8]">
                Resume a previous analytical thread
              </p>
            </div>
            {chats.length > 0 && (
              <button
                type="button"
                onClick={() => setPage('history')}
                className="text-xs font-semibold"
              >
                <LinkArrow>History</LinkArrow>
              </button>
            )}
          </div>

          {chats.length ? (
            <div className="space-y-1.5">
              {chats.slice(0, 6).map(chat => (
                <button
                  type="button"
                  onClick={() => openChat(chat.id)}
                  key={chat.id}
                  className="flex w-full items-center gap-3 rounded-xl border border-transparent px-3 py-2.5 text-left transition-colors hover:border-[#E2E8F0] hover:bg-[#F8FAFC] dark:hover:border-[#29384F] dark:hover:bg-[#111C31]"
                >
                  <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#2563EB] dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
                    <MessageSquareText size={15} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-xs font-semibold text-[#111827] dark:text-[#F1F5F9]">
                      {chat.title}
                    </div>
                    <div className="mt-0.5 text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                      {dateLabel(chat.updated_at)}
                    </div>
                  </div>
                  <ArrowRight size={14} className="shrink-0 text-[#94A3B8] dark:text-[#7C8FA6]" />
                </button>
              ))}
            </div>
          ) : (
            <Empty
              title="No conversations yet"
              description="Ask your first question to start a new analytical session."
              action={<Button onClick={newChat}>Ask a Question</Button>}
            />
          )}
        </div>
      </section>

      {/* Workflow Cards */}
      <section className="space-y-3.5">
        <div className="flex items-center justify-between">
          <h3 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
            Core Capabilities
          </h3>
          <Badge tone="neutral">Enterprise Ready</Badge>
        </div>
        <div className="grid gap-4 md:grid-cols-3">
          {[
            {
              title: 'Ask in Plain English',
              desc: 'Natural-language questions compile into verified, read-only database and spreadsheet queries.',
              Icon: BrainCircuit,
              to: 'chat' as Page,
            },
            {
              title: 'Explore Schema & Lineage',
              desc: 'Inspect columns, primary/foreign keys, relationships, and interactive ER diagrams.',
              Icon: BookOpenText,
              to: 'schema' as Page,
            },
            {
              title: 'Share Verified Reports',
              desc: 'Export CSVs or email formatted tables and Excel attachments directly to stakeholders.',
              Icon: Zap,
              to: 'settings' as Page,
            },
          ].map(card => (
            <button
              key={card.title}
              type="button"
              onClick={() => setPage(card.to)}
              className="card group p-5 text-left transition-all hover:border-[#93C5FD] dark:hover:border-[#60A5FA]/50"
            >
              <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
                <card.Icon size={18} />
              </div>
              <div className="mt-3.5 flex items-center justify-between text-sm font-bold text-[#111827] group-hover:text-[#2563EB] dark:text-[#F1F5F9] dark:group-hover:text-[#60A5FA]">
                {card.title}
                <ArrowRight
                  size={15}
                  className="text-[#94A3B8] transition-transform group-hover:translate-x-0.5 group-hover:text-[#2563EB] dark:group-hover:text-[#60A5FA]"
                />
              </div>
              <p className="mt-1.5 text-xs leading-5 text-[#64748B] dark:text-[#94A3B8]">
                {card.desc}
              </p>
            </button>
          ))}
        </div>
      </section>

      <div className="flex flex-wrap items-center gap-2 border-t border-[#E2E8F0] pt-4 text-xs text-[#64748B] dark:border-[#29384F] dark:text-[#94A3B8]">
        <ShieldCheck size={15} className="text-[#10B981] dark:text-[#34D399]" />
        Queries, credentials, and results remain on your local application server.
      </div>
    </div>
  );
}
