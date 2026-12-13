import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  BookOpenText,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Database,
  FileSpreadsheet,
  GitBranch,
  KeyRound,
  Link2,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Table,
} from 'lucide-react';
import { toast } from 'sonner';
import type { Column, SchemaRelationship, SchemaResponse } from '../lib/api';
import { api } from '../lib/api';
import PlainView from '../components/PlainView';
import ProcessingIndicator from '../components/ProcessingIndicator';
import { Badge, Button, Empty, Loading, SectionHeading } from '../components/UI';

type TableItem = {
  key: string;
  name: string;
  db: string;
  source: 'sql' | 'file';
  columns: Record<string, Column>;
  description?: string;
  relationships?: SchemaRelationship[];
};

type SchemaStatusState = 'idle' | 'running' | 'completed' | 'error';

export function AdvisoryDescription({
  description,
  status,
}: {
  description?: string;
  status?: string;
}) {
  if (description) return <>{description}</>;
  return (
    <span className="italic text-[#64748B] dark:text-[#94A3B8]">
      {status !== 'ready' ? 'AI advisory unavailable (see warning above)' : 'Not described'}
    </span>
  );
}

export function schemaTableItems(schema: SchemaResponse | null): TableItem[] {
  const items: TableItem[] = [];
  for (const [db, meta] of Object.entries(schema?.schema.sql || {})) {
    for (const [name, table] of Object.entries(meta.tables || {})) {
      items.push({
        key: `${db}/${name}`,
        name,
        db: meta.label || db,
        source: 'sql',
        columns: table.columns,
        description: table.description,
        relationships: meta.relationships,
      });
    }
  }
  for (const [name, meta] of Object.entries(schema?.schema.excel || {})) {
    items.push({ key: name, name, db: 'Spreadsheet', source: 'file', columns: meta.columns });
  }
  return items;
}

export default function Schema() {
  const [schema, setSchema] = useState<SchemaResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [statusState, setStatusState] = useState<SchemaStatusState>('idle');
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [plainView, setPlainView] = useState(false);

  const mountedRef = useRef(true);
  const loadingRef = useRef(false);

  async function load(refresh = false) {
    if (loadingRef.current) return;
    loadingRef.current = true;
    setBusy(true);
    setStatusState('running');

    try {
      const data = await api.schema(refresh);
      if (!mountedRef.current) return;
      setSchema(data);
      setStatusState('completed');
      if (refresh) {
        toast.success('Database schema refreshed');
      }
    } catch (err) {
      if (!mountedRef.current) return;
      setStatusState('error');
      toast.error(err instanceof Error ? err.message : 'Unable to inspect schema');
    } finally {
      loadingRef.current = false;
      if (mountedRef.current) {
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    mountedRef.current = true;
    void load();
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const tables = useMemo(() => schemaTableItems(schema), [schema]);

  const filtered = tables.filter(
    t =>
      !query ||
      `${t.name} ${t.db} ${Object.keys(t.columns).join(' ')}`
        .toLowerCase()
        .includes(query.toLowerCase()),
  );

  const descriptions = tables.filter(table => table.description).length;
  const hasSqlSources = Boolean(schema?.schema.sql && Object.keys(schema.schema.sql).length);

  return (
    <div className="space-y-6">
      <SectionHeading
        eyebrow="METADATA & LINEAGE"
        title="Schema Explorer"
        description="Inspect verified tables, sheets, column data types, primary/foreign keys, and optional AI table descriptions."
        action={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="ghost"
              onClick={() => setPlainView(v => !v)}
              disabled={!hasSqlSources}
            >
              <GitBranch size={15} />
              {plainView ? 'Close Plain View' : 'Plain View'}
            </Button>
            <Button variant="primary" busy={busy} onClick={() => void load(true)}>
              <RefreshCw size={15} />
              Refresh Schema
            </Button>
          </div>
        }
      />

      {busy && <ProcessingIndicator mode="schema" />}

      {plainView && schema && (
        <PlainView sources={schema.schema.sql} onClose={() => setPlainView(false)} />
      )}

      {/* Privacy Notice */}
      <div className="card flex flex-wrap items-center gap-3.5 p-4">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#A7F3D0] bg-[#ECFDF5] text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]">
          <ShieldCheck size={18} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-xs font-bold text-[#111827] dark:text-[#F1F5F9]">
            Verified Schema Discovery
          </div>
          <p className="mt-0.5 text-xs leading-5 text-[#64748B] dark:text-[#94A3B8]">
            Sanitized table and column metadata is analyzed without exposing row values or
            credentials. AI descriptions are advisory only; query verification uses strict database
            metadata.
          </p>
        </div>
        <Badge tone="good">Private</Badge>
      </div>

      {/* Schema Status Pills */}
      {schema?.status && Object.keys(schema.status).length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-[#64748B] dark:text-[#94A3B8]">
          <span className="font-semibold text-[#475569] dark:text-[#CBD5E1]">Schema status:</span>
          {Object.entries(schema.status).map(([db, status]) => (
            <Badge
              key={db}
              tone={
                ['unavailable', 'partial', 'no_descriptions', 'inspection_error'].includes(status)
                  ? 'warn'
                  : 'accent'
              }
            >
              <Sparkles size={11} />
              {schema.schema.sql[db]?.label || db}: {status.replace(/_/g, ' ')}
            </Badge>
          ))}
        </div>
      )}

      {/* Per-source Warnings */}
      {schema?.errors && Object.keys(schema.errors).length > 0 && (
        <div className="space-y-2">
          {Object.entries(schema.errors).map(([sourceId, message]) => (
            <div
              key={sourceId}
              role="alert"
              className="flex items-start gap-3 rounded-xl border border-[#FDE68A] bg-[#FFFBEB] p-4 text-xs text-[#92400E] dark:border-[#FBBF24]/35 dark:bg-[#FBBF24]/12 dark:text-[#FDE68A]"
            >
              <AlertCircle size={16} className="mt-0.5 shrink-0 text-[#D97706] dark:text-[#FBBF24]" />
              <div>
                <div className="font-bold">
                  {schema.schema.sql[sourceId]?.label || sourceId}: Schema inspection warning
                </div>
                <p className="mt-1 leading-5">
                  {message.replace(/\b(?:qwen|ollama)\b/gi, 'AI')}
                </p>
                <p className="mt-1 text-[#B45309] dark:text-[#FBBF24]">
                  Verified metadata from accessible sources remains available. Check the service and
                  click Refresh Schema.
                </p>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Summary KPI Row */}
      <div className="grid gap-4 sm:grid-cols-3">
        {[
          {
            label: 'Discovered Tables & Sheets',
            value: tables.length,
            Icon: Table,
            tint: 'border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]',
          },
          {
            label: 'Total Columns',
            value: tables.reduce((n, t) => n + Object.keys(t.columns).length, 0),
            Icon: BookOpenText,
            tint: 'border-[#BAE6FD] bg-[#F0F9FF] text-[#0284C7] dark:border-[#38BDF8]/35 dark:bg-[#38BDF8]/14 dark:text-[#38BDF8]',
          },
          {
            label: 'AI Table Descriptions',
            value: descriptions,
            Icon: Sparkles,
            tint: 'border-[#A7F3D0] bg-[#ECFDF5] text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]',
          },
        ].map(item => (
          <div key={item.label} className="card flex items-center justify-between gap-4 p-5">
            <div>
              <span className="text-xs font-semibold uppercase tracking-[0.05em] text-[#64748B] dark:text-[#94A3B8]">
                {item.label}
              </span>
              <div className="mt-1.5 font-display text-2xl font-bold tabular-nums text-[#111827] dark:text-[#F1F5F9]">
                {item.value}
              </div>
            </div>
            <div className={`flex h-10 w-10 items-center justify-center rounded-xl border ${item.tint}`}>
              <item.Icon size={18} />
            </div>
          </div>
        ))}
      </div>

      {/* Search */}
      <div className="relative">
        <Search
          className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[#94A3B8] dark:text-[#7C8FA6]"
          size={17}
        />
        <input
          type="search"
          value={query}
          onChange={e => setQuery(e.target.value)}
          placeholder="Search tables, spreadsheets, or column names…"
          className="field !py-2.5 !pl-10"
        />
      </div>

      {/* Tables List */}
      {busy && !schema ? (
        <Loading label="Preparing table and column metadata…" />
      ) : !filtered.length ? (
        <Empty
          title={query ? 'No matching tables or columns' : 'No schema available'}
          description={
            query
              ? 'Try clearing or broadening your search term.'
              : 'Connect a SQL database or upload an Excel/CSV file in Data Sources to explore its structure.'
          }
          icon={<BookOpenText size={22} />}
        />
      ) : (
        <div className="space-y-2.5">
          {filtered.map(item => {
            const isExpanded = open === item.key;
            const tableRels = (item.relationships ?? []).filter(
              rel => rel.from_table === item.name || rel.to_table === item.name,
            );
            const fkColumns = new Set(
              (item.relationships ?? [])
                .filter(rel => rel.from_table === item.name)
                .flatMap(rel => rel.from_columns),
            );

            return (
              <article key={item.key} className="card overflow-hidden">
                <button
                  type="button"
                  onClick={() => setOpen(v => (v === item.key ? null : item.key))}
                  className="flex w-full items-center gap-3.5 px-5 py-3.5 text-left transition-colors hover:bg-[#F8FAFC] dark:hover:bg-[#1E2D47]/70"
                >
                  <div
                    className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border ${
                      item.source === 'sql'
                        ? 'border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]'
                        : 'border-[#A7F3D0] bg-[#ECFDF5] text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]'
                    }`}
                  >
                    {item.source === 'sql' ? (
                      <Database size={17} />
                    ) : (
                      <FileSpreadsheet size={17} />
                    )}
                  </div>

                  <div className="min-w-0 flex-1">
                    <p className="truncate font-display text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">
                      {item.name}
                    </p>
                    <p className="mt-0.5 truncate text-xs text-[#64748B] dark:text-[#94A3B8]">
                      {item.db} · {Object.keys(item.columns).length} columns
                      {tableRels.length > 0 && ` · ${tableRels.length} relationships`}
                    </p>
                  </div>

                  <Badge tone="neutral">{item.source === 'sql' ? 'Table' : 'Sheet'}</Badge>

                  {isExpanded ? (
                    <ChevronDown size={16} className="text-[#64748B] dark:text-[#94A3B8]" />
                  ) : (
                    <ChevronRight size={16} className="text-[#64748B] dark:text-[#94A3B8]" />
                  )}
                </button>

                {isExpanded && (
                  <div className="border-t border-[#E2E8F0] bg-[#F8FAFC]/50 px-5 pb-5 pt-3.5 dark:border-[#29384F] dark:bg-[#111C31]/70">
                    <p className="mb-3 rounded-lg border border-[#E2E8F0] bg-white px-3.5 py-2.5 text-xs leading-5 text-[#475569] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1]">
                      <span className="mr-1.5 font-semibold text-[#111827] dark:text-[#F1F5F9]">
                        AI description (advisory):
                      </span>
                      <AdvisoryDescription
                        description={item.description}
                        status={
                          schema?.status?.[
                            item.source === 'sql' ? item.key.split('/')[0] : item.name
                          ]
                        }
                      />
                    </p>

                    <div className="overflow-x-auto rounded-lg border border-[#E2E8F0] bg-white dark:border-[#29384F] dark:bg-[#172338]">
                      <table className="w-full min-w-[480px] text-left text-xs">
                        <thead className="border-b border-[#E2E8F0] bg-[#F8FAFC] dark:border-[#29384F] dark:bg-[#111C31]">
                          <tr className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#64748B] dark:text-[#94A3B8]">
                            <th className="px-4 py-2.5">Column</th>
                            <th className="px-4 py-2.5">Data Type</th>
                            <th className="px-4 py-2.5">Constraints</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#F1F5F9] dark:divide-[#29384F]/70">
                          {Object.entries(item.columns).map(([name, col]) => {
                            const isFk = fkColumns.has(name);
                            return (
                              <tr
                                key={name}
                                className="hover:bg-[#F8FAFC] dark:hover:bg-[#1E2D47]/70"
                              >
                                <td className="px-4 py-2.5 font-mono font-semibold text-[#111827] dark:text-[#F1F5F9]">
                                  {name}
                                </td>
                                <td className="px-4 py-2.5">
                                  <code className="rounded border border-[#E2E8F0] bg-[#F8FAFC] px-2 py-0.5 font-mono text-[11px] text-[#334155] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#CBD5E1]">
                                    {col.type}
                                  </code>
                                </td>
                                <td className="px-4 py-2.5">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    {col.primary_key && (
                                      <span className="inline-flex items-center gap-1 rounded border border-[#FDE68A] bg-[#FFFBEB] px-1.5 py-0.5 text-[10px] font-bold text-[#B45309] dark:border-[#FBBF24]/35 dark:bg-[#FBBF24]/14 dark:text-[#FBBF24]">
                                        <KeyRound size={10} /> PK
                                      </span>
                                    )}
                                    {isFk && (
                                      <span className="inline-flex items-center gap-1 rounded border border-[#BAE6FD] bg-[#F0F9FF] px-1.5 py-0.5 text-[10px] font-bold text-[#0284C7] dark:border-[#38BDF8]/35 dark:bg-[#38BDF8]/14 dark:text-[#38BDF8]">
                                        <Link2 size={10} /> FK
                                      </span>
                                    )}
                                    {col.nullable === false && (
                                      <span className="rounded bg-[#F1F5F9] px-1.5 py-0.5 text-[10px] font-medium text-[#64748B] dark:bg-[#111C31] dark:text-[#94A3B8]">
                                        NOT NULL
                                      </span>
                                    )}
                                  </div>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>

                    {tableRels.length > 0 && (
                      <div className="mt-3 rounded-lg border border-[#E2E8F0] bg-white p-3 dark:border-[#29384F] dark:bg-[#172338]">
                        <div className="mb-1.5 text-[11px] font-bold uppercase tracking-[0.05em] text-[#64748B] dark:text-[#94A3B8]">
                          Verified Foreign-Key Relationships ({tableRels.length})
                        </div>
                        <div className="space-y-1">
                          {tableRels.map((rel, idx) => (
                            <div
                              key={idx}
                              className="flex items-center gap-1.5 font-mono text-[11px] text-[#334155] dark:text-[#CBD5E1]"
                            >
                              <Link2 size={11} className="shrink-0 text-[#2563EB] dark:text-[#60A5FA]" />
                              <span>
                                {rel.from_table}.{rel.from_columns.join(', ')} → {rel.to_table}.
                                {rel.to_columns.join(', ')}
                              </span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}

      {!busy && statusState === 'error' && (
        <div className="flex items-center gap-3 rounded-xl border border-[#FECACA] bg-[#FEF2F2] p-4 text-sm text-[#B91C1C] dark:border-[#F87171]/35 dark:bg-[#F87171]/12 dark:text-[#FCA5A5]">
          <AlertCircle size={18} />
          Unable to complete schema inspection. Please verify your source connection and try again.
        </div>
      )}

      {!busy && statusState === 'completed' && (
        <div className="flex items-center gap-2 text-xs font-medium text-[#059669] dark:text-[#34D399]">
          <CheckCircle2 size={15} />
          Schema is ready
        </div>
      )}
    </div>
  );
}
