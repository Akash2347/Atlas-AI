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
            <span className="h-1.5 w-1.5 rounded-full bg-[#168B61] dark:bg-[#55B88A]" />
            Workspace Ready
          </Badge>
        }
      />

      {/* Swiss Grid Hero Card */}
      <section className="card relative overflow-hidden p-6 sm:p-8">
        <div className="grid items-center gap-8 xl:grid-cols-[1.35fr_0.65fr]">
          <div>
            <span className="inline-flex items-center gap-1.5 rounded-full border border-[#B7E4D6] bg-[#E2F5EF] px-3 py-1 text-[11px] font-semibold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
              <Sparkles size={12} />
              Atlas AI Enterprise Analytics
            </span>
            <h2 className="mt-4 font-display text-2xl font-bold leading-tight tracking-tight text-[#172421] dark:text-[#F2F4F5] sm:text-3xl">
              Turn raw databases & spreadsheets into verified answers.
            </h2>
            <p className="mt-2.5 max-w-xl text-sm leading-6 text-[#687873] dark:text-[#A3AAAD]">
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
          <div className="hidden rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] p-5 dark:border-[#292F30] dark:bg-[#101213] xl:block">
            <div className="flex items-center justify-between text-xs">
              <span className="font-bold text-[#172421] dark:text-[#F2F4F5]">
                Live Query Pipeline
              </span>
              <span className="rounded-full bg-[#E6F6EF] px-2 py-0.5 text-[10px] font-semibold text-[#168B61] dark:bg-[#55B88A]/14 dark:text-[#55B88A]">
                Read-Only Verified
              </span>
            </div>
            <div className="mt-5 flex h-28 items-end justify-between gap-2.5 px-1">
              {[42, 74, 56, 88, 65, 96, 78, 90].map((height, i) => (
                <div
                  key={i}
                  className="flex-1 rounded-t-md bg-[#0D9B78]/85 transition-all dark:bg-[#55BFA3]/85"
                  style={{ height: `${height}%`, opacity: i % 2 === 0 ? 0.65 : 1 }}
                />
              ))}
            </div>
            <div className="mt-3 flex items-center justify-between border-t border-[#E1E8E5] pt-2.5 text-[11px] text-[#687873] dark:border-[#292F30] dark:text-[#A3AAAD]">
              <span>Schema → SQL → Grounded Answer</span>
              <span className="font-semibold text-[#0D9B78] dark:text-[#55BFA3]">Active</span>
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
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]',
          },
          {
            title: 'Discovered Tables',
            value: data?.table_count ?? '—',
            detail: 'Indexed relational schemas',
            Icon: BarChart3,
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/14 dark:text-[#55BFA3]',
          },
          {
            title: 'Spreadsheet Sheets',
            value: data?.loaded_sheets ?? '—',
            detail: 'Loaded Excel & CSV tabs',
            Icon: FileSpreadsheet,
            tint: 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]',
          },
          {
            title: 'Conversations',
            value: data?.saved_chats ?? '—',
            detail: 'Saved analytical threads',
            Icon: MessageSquareText,
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]',
          },
        ].map(stat => (
          <article key={stat.title} className="card p-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="text-xs font-semibold uppercase tracking-[0.05em] text-[#687873] dark:text-[#A3AAAD]">
                  {stat.title}
                </div>
                <div className="mt-2 font-display text-3xl font-bold tracking-tight tabular-nums text-[#172421] dark:text-[#F2F4F5]">
                  {stat.value}
                </div>
              </div>
              <div
                className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border ${stat.tint}`}
              >
                <stat.Icon size={18} />
              </div>
            </div>
            <div className="mt-2 text-xs text-[#687873] dark:text-[#A3AAAD]">{stat.detail}</div>
          </article>
        ))}
      </section>

      {/* AI Model Routing */}
      <section className="card p-5">
        <div className="mb-3.5 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="font-display text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
              AI Model Routing
            </h3>
            <p className="text-xs text-[#687873] dark:text-[#A3AAAD]">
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
              className="rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] px-4 py-3 dark:border-[#292F30] dark:bg-[#101213]"
            >
              <div className="text-[10px] font-bold uppercase tracking-[0.08em] text-[#687873] dark:text-[#A3AAAD]">
                {stage === 'sql' ? 'SQL Query Generation' : 'Schema & Result Interpretation'}
              </div>
              <div className="mt-1 break-all font-mono text-xs font-semibold text-[#172421] dark:text-[#F2F4F5]">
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
              <h3 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
                Connected Data Sources
              </h3>
              <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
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
                    className="flex items-center gap-3 rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] p-3 dark:border-[#292F30] dark:bg-[#101213]"
                  >
                    <div
                      className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border ${
                        isSheet
                          ? 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]'
                          : 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
                      }`}
                    >
                      {isSheet ? <FileSpreadsheet size={17} /> : <Database size={17} />}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">
                        {source.label}
                      </div>
                      <div className="mt-0.5 text-[11px] text-[#687873] dark:text-[#A3AAAD]">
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
            <div className="rounded-xl border border-dashed border-[#CBD6D1] bg-[#F7F9F8] p-6 text-center dark:border-[#363E40] dark:bg-[#101213]">
              <Database size={22} className="mx-auto text-[#0D9B78] dark:text-[#55BFA3]" />
              <h4 className="mt-2.5 text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
                No sources connected
              </h4>
              <p className="mt-1 text-xs text-[#687873] dark:text-[#A3AAAD]">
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
              <h3 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
                Recent Activity
              </h3>
              <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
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
                  className="flex w-full items-center gap-3 rounded-xl border border-transparent px-3 py-2.5 text-left transition-colors hover:border-[#E1E8E5] hover:bg-[#F7F9F8] dark:hover:border-[#292F30] dark:hover:bg-[#101213]"
                >
                  <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#E2F5EF] text-[#0D9B78] dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
                    <MessageSquareText size={15} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-xs font-semibold text-[#172421] dark:text-[#F2F4F5]">
                      {chat.title}
                    </div>
                    <div className="mt-0.5 text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                      {dateLabel(chat.updated_at)}
                    </div>
                  </div>
                  <ArrowRight size={14} className="shrink-0 text-[#899791] dark:text-[#737B7E]" />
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
          <h3 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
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
              className="card group p-5 text-left transition-all hover:border-[#B7E4D6] dark:hover:border-[#55BFA3]/50"
            >
              <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
                <card.Icon size={18} />
              </div>
              <div className="mt-3.5 flex items-center justify-between text-sm font-bold text-[#172421] group-hover:text-[#0D9B78] dark:text-[#F2F4F5] dark:group-hover:text-[#55BFA3]">
                {card.title}
                <ArrowRight
                  size={15}
                  className="text-[#899791] transition-transform group-hover:translate-x-0.5 group-hover:text-[#0D9B78] dark:group-hover:text-[#55BFA3]"
                />
              </div>
              <p className="mt-1.5 text-xs leading-5 text-[#687873] dark:text-[#A3AAAD]">
                {card.desc}
              </p>
            </button>
          ))}
        </div>
      </section>

      <div className="flex flex-wrap items-center gap-2 border-t border-[#E1E8E5] pt-4 text-xs text-[#687873] dark:border-[#292F30] dark:text-[#A3AAAD]">
        <ShieldCheck size={15} className="text-[#168B61] dark:text-[#55B88A]" />
        Queries, credentials, and results remain on your local application server.
      </div>
    </div>
  );
}
