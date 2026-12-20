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
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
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
    <span className="italic text-[#687873] dark:text-[#A3AAAD]">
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

type SchemaProps = {
  onPlainViewChange?: (active: boolean) => void;
};

export default function Schema({ onPlainViewChange }: SchemaProps = {}) {
  const [schema, setSchema] = useState<SchemaResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [statusState, setStatusState] = useState<SchemaStatusState>('idle');
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [plainView, setPlainView] = useState(false);

  const plainViewActive = Boolean(plainView && schema);

  useEffect(() => {
    onPlainViewChange?.(plainViewActive);
  }, [onPlainViewChange, plainViewActive]);

  useEffect(() => {
    return () => {
      onPlainViewChange?.(false);
    };
  }, [onPlainViewChange]);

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
      toast.error(sanitizeErrorMessage(err, 'schema'));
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

  if (plainViewActive && schema) {
    return <PlainView sources={schema.schema.sql} onClose={() => setPlainView(false)} />;
  }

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

      {/* Privacy Notice */}
      <div className="card flex flex-wrap items-center gap-3.5 p-4">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]">
          <ShieldCheck size={18} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">
            Verified Schema Discovery
          </div>
          <p className="mt-0.5 text-xs leading-5 text-[#687873] dark:text-[#A3AAAD]">
            Sanitized table and column metadata is analyzed without exposing row values or
            credentials. AI descriptions are advisory only; query verification uses strict database
            metadata.
          </p>
        </div>
        <Badge tone="good">Private</Badge>
      </div>

      {/* Schema Status Pills */}
      {schema?.status && Object.keys(schema.status).length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-[#687873] dark:text-[#A3AAAD]">
          <span className="font-semibold text-[#687873] dark:text-[#C8CFD1]">Schema status:</span>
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
              className="flex items-start gap-3 rounded-xl border border-[#EAD5A7] bg-[#FDF6E7] p-4 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]"
            >
              <AlertCircle size={16} className="mt-0.5 shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
              <div>
                <div className="font-bold">
                  {schema.schema.sql[sourceId]?.label || sourceId}: Schema inspection warning
                </div>
                <p className="mt-1 leading-5">
                  {sanitizeErrorMessage(message.replace(/\b(?:qwen|ollama)\b/gi, 'AI'), 'schema')}
                </p>
                <p className="mt-1 text-[#A97928] dark:text-[#D6A85C]">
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
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]',
          },
          {
            label: 'Total Columns',
            value: tables.reduce((n, t) => n + Object.keys(t.columns).length, 0),
            Icon: BookOpenText,
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/14 dark:text-[#55BFA3]',
          },
          {
            label: 'AI Table Descriptions',
            value: descriptions,
            Icon: Sparkles,
            tint: 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]',
          },
        ].map(item => (
          <div key={item.label} className="card flex items-center justify-between gap-4 p-5">
            <div>
              <span className="text-xs font-semibold uppercase tracking-[0.05em] text-[#687873] dark:text-[#A3AAAD]">
                {item.label}
              </span>
              <div className="mt-1.5 font-display text-2xl font-bold tabular-nums text-[#172421] dark:text-[#F2F4F5]">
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
          className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[#899791] dark:text-[#737B7E]"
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
                  className="flex w-full items-center gap-3.5 px-5 py-3.5 text-left transition-colors hover:bg-[#F7F9F8] dark:hover:bg-[#1B1F20]/70"
                >
                  <div
                    className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border ${
                      item.source === 'sql'
                        ? 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
                        : 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]'
                    }`}
                  >
                    {item.source === 'sql' ? (
                      <Database size={17} />
                    ) : (
                      <FileSpreadsheet size={17} />
                    )}
                  </div>

                  <div className="min-w-0 flex-1">
                    <p className="truncate font-display text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
                      {item.name}
                    </p>
                    <p className="mt-0.5 truncate text-xs text-[#687873] dark:text-[#A3AAAD]">
                      {item.db} · {Object.keys(item.columns).length} columns
                      {tableRels.length > 0 && ` · ${tableRels.length} relationships`}
                    </p>
                  </div>

                  <Badge tone="neutral">{item.source === 'sql' ? 'Table' : 'Sheet'}</Badge>

                  {isExpanded ? (
                    <ChevronDown size={16} className="text-[#687873] dark:text-[#A3AAAD]" />
                  ) : (
                    <ChevronRight size={16} className="text-[#687873] dark:text-[#A3AAAD]" />
                  )}
                </button>

                {isExpanded && (
                  <div className="border-t border-[#E1E8E5] bg-[#F7F9F8]/50 px-5 pb-5 pt-3.5 dark:border-[#292F30] dark:bg-[#101213]/70">
                    <p className="mb-3 rounded-lg border border-[#E1E8E5] bg-white px-3.5 py-2.5 text-xs leading-5 text-[#687873] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1]">
                      <span className="mr-1.5 font-semibold text-[#172421] dark:text-[#F2F4F5]">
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

                    <div className="overflow-x-auto rounded-lg border border-[#E1E8E5] bg-white dark:border-[#292F30] dark:bg-[#151819]">
                      <table className="w-full min-w-[480px] text-left text-xs">
                        <thead className="border-b border-[#E1E8E5] bg-[#F7F9F8] dark:border-[#292F30] dark:bg-[#101213]">
                          <tr className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#687873] dark:text-[#A3AAAD]">
                            <th className="px-4 py-2.5">Column</th>
                            <th className="px-4 py-2.5">Data Type</th>
                            <th className="px-4 py-2.5">Constraints</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#F1F5F3] dark:divide-[#292F30]/70">
                          {Object.entries(item.columns).map(([name, col]) => {
                            const isFk = fkColumns.has(name);
                            return (
                              <tr
                                key={name}
                                className="hover:bg-[#F7F9F8] dark:hover:bg-[#1B1F20]/70"
                              >
                                <td className="px-4 py-2.5 font-mono font-semibold text-[#172421] dark:text-[#F2F4F5]">
                                  {name}
                                </td>
                                <td className="px-4 py-2.5">
                                  <code className="rounded border border-[#E1E8E5] bg-[#F7F9F8] px-2 py-0.5 font-mono text-[11px] text-[#3B4D48] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]">
                                    {col.type}
                                  </code>
                                </td>
                                <td className="px-4 py-2.5">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    {col.primary_key && (
                                      <span className="inline-flex items-center gap-1 rounded border border-[#EAD5A7] bg-[#FDF6E7] px-1.5 py-0.5 text-[10px] font-bold text-[#A97928] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/14 dark:text-[#D6A85C]">
                                        <KeyRound size={10} /> PK
                                      </span>
                                    )}
                                    {isFk && (
                                      <span className="inline-flex items-center gap-1 rounded border border-[#B7E4D6] bg-[#E2F5EF] px-1.5 py-0.5 text-[10px] font-bold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/14 dark:text-[#55BFA3]">
                                        <Link2 size={10} /> FK
                                      </span>
                                    )}
                                    {col.nullable === false && (
                                      <span className="rounded bg-[#F1F5F3] px-1.5 py-0.5 text-[10px] font-medium text-[#687873] dark:bg-[#101213] dark:text-[#A3AAAD]">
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
                      <div className="mt-3 rounded-lg border border-[#E1E8E5] bg-white p-3 dark:border-[#292F30] dark:bg-[#151819]">
                        <div className="mb-1.5 text-[11px] font-bold uppercase tracking-[0.05em] text-[#687873] dark:text-[#A3AAAD]">
                          Verified Foreign-Key Relationships ({tableRels.length})
                        </div>
                        <div className="space-y-1">
                          {tableRels.map((rel, idx) => (
                            <div
                              key={idx}
                              className="flex items-center gap-1.5 font-mono text-[11px] text-[#3B4D48] dark:text-[#C8CFD1]"
                            >
                              <Link2 size={11} className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />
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
        <div className="flex items-center gap-3 rounded-xl border border-[#F1C5C5] bg-[#FDEEEE] p-4 text-sm text-[#A84141] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777]">
          <AlertCircle size={18} />
          Unable to complete schema inspection. Please verify your source connection and try again.
        </div>
      )}

      {!busy && statusState === 'completed' && (
        <div className="flex items-center gap-2 text-xs font-medium text-[#168B61] dark:text-[#55B88A]">
          <CheckCircle2 size={15} />
          Schema is ready
        </div>
      )}
    </div>
  );
}
