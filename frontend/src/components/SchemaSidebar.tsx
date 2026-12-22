import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookOpenText,
  ChevronDown,
  ChevronRight,
  Database,
  ExternalLink,
  FileSpreadsheet,
  KeyRound,
  Link2,
  LoaderCircle,
  PanelRightClose,
  RefreshCw,
  Search,
  Table2,
  X,
} from 'lucide-react';
import { api, type Column, type SchemaRelationship, type SchemaResponse } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { cn } from '../lib/utils';

type Props = {
  open: boolean;
  onClose: () => void;
  activeSourceId: string;
  sourceRevision: number;
  onOpenFullSchema: () => void;
  onAskAboutTable?: (prompt: string) => void;
};

type NormalizedSource = {
  id: string;
  label: string;
  kind: 'sql' | 'excel';
  dialect?: string;
  status?: string;
  relationships: SchemaRelationship[];
  tables: Array<{
    name: string;
    description?: string;
    columns: Record<string, Column>;
    foreignKeys: Map<string, string[]>;
    outgoingRels: SchemaRelationship[];
  }>;
};

export default function SchemaSidebar({
  open,
  onClose,
  activeSourceId,
  sourceRevision,
  onOpenFullSchema,
  onAskAboutTable,
}: Props) {
  const [schema, setSchema] = useState<SchemaResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [expandedSources, setExpandedSources] = useState<Record<string, boolean>>({});
  const [expandedTables, setExpandedTables] = useState<Record<string, boolean>>({});
  const [width, setWidth] = useState(320);
  const draggingRef = useRef(false);

  const loadSchema = useCallback(async (refresh = false) => {
    setLoading(true);
    setError('');
    try {
      const res = await api.schema(refresh);
      setSchema(res);
      const initialSources: Record<string, boolean> = {};
      Object.keys(res.schema.sql || {}).forEach(id => { initialSources[`sql:${id}`] = true; });
      if (Object.keys(res.schema.excel || {}).length > 0) {
        initialSources['excel:sheets'] = true;
      }
      setExpandedSources(prev => ({ ...initialSources, ...prev }));
    } catch (err) {
      setError(sanitizeErrorMessage(err, 'schema'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      void loadSchema(false);
    }
  }, [open, sourceRevision, loadSchema]);

  useEffect(() => {
    const onMove = (event: MouseEvent) => {
      if (!draggingRef.current) return;
      const nextWidth = Math.min(520, Math.max(260, window.innerWidth - event.clientX));
      setWidth(nextWidth);
    };
    const onUp = () => {
      if (draggingRef.current) {
        draggingRef.current = false;
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
      }
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
  }, []);

  const sources = useMemo<NormalizedSource[]>(() => {
    if (!schema) return [];
    const list: NormalizedSource[] = [];

    for (const [sourceId, dbMeta] of Object.entries(schema.schema.sql || {})) {
      const relationships = dbMeta.relationships || [];
      const tables = Object.entries(dbMeta.tables || {}).map(([tableName, tableMeta]) => {
        const fkMap = new Map<string, string[]>();
        const outgoing = relationships.filter(rel => rel.from_table === tableName);
        outgoing.forEach(rel => {
          rel.from_columns.forEach((col, idx) => {
            const targetCol = rel.to_columns[idx] || rel.to_columns[0] || '';
            const prev = fkMap.get(col) || [];
            prev.push(`${rel.to_table}.${targetCol}`);
            fkMap.set(col, prev);
          });
        });
        return {
          name: tableName,
          description: tableMeta.description,
          columns: tableMeta.columns || {},
          foreignKeys: fkMap,
          outgoingRels: outgoing,
        };
      });

      list.push({
        id: sourceId,
        label: dbMeta.label || sourceId,
        kind: 'sql',
        dialect: dbMeta.dialect,
        status: schema.status?.[sourceId],
        relationships,
        tables,
      });
    }

    const excelEntries = Object.entries(schema.schema.excel || {});
    for (const [sheetId, sheetMeta] of excelEntries) {
      list.push({
        id: sheetId,
        label: sheetId,
        kind: 'excel',
        dialect: 'spreadsheet',
        status: schema.status?.[sheetId],
        relationships: [],
        tables: [
          {
            name: sheetId,
            columns: sheetMeta.columns || {},
            foreignKeys: new Map(),
            outgoingRels: [],
          },
        ],
      });
    }

    return list;
  }, [schema]);

  const filteredSources = useMemo(() => {
    const q = query.trim().toLowerCase();
    return sources
      .filter(src => activeSourceId === 'all' || src.id === activeSourceId)
      .map(src => {
        if (!q) return src;
        if (src.label.toLowerCase().includes(q)) return src;
        const matchingTables = src.tables.filter(
          t =>
            t.name.toLowerCase().includes(q) ||
            Object.keys(t.columns).some(c => c.toLowerCase().includes(q)),
        );
        return { ...src, tables: matchingTables };
      })
      .filter(src => src.tables.length > 0 || !q);
  }, [sources, query, activeSourceId]);

  const totalTables = useMemo(
    () => sources.reduce((sum, src) => sum + src.tables.length, 0),
    [sources],
  );

  if (!open) return null;

  const content = (
    <div className="flex h-full flex-col bg-white dark:bg-[#141619]">
      {/* Header */}
      <div className="flex h-14 shrink-0 items-center justify-between border-b border-[#D4CCBC] px-4 dark:border-[#2C3038]">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-[#D4CCBC] bg-[#F6F2EA] text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#24272D] dark:text-[#C5C9D0]">
            <BookOpenText size={14} strokeWidth={1.5} />
          </div>
          <div className="min-w-0">
            <h2 className="truncate text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              Schema explorer
            </h2>
            <p className="truncate font-mono text-[10px] tabular-nums text-[#3E4A63] dark:text-[#C5C9D0]">
              {sources.length} {sources.length === 1 ? 'source' : 'sources'} · {totalTables}{' '}
              {totalTables === 1 ? 'table' : 'tables'}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => void loadSchema(true)}
            disabled={loading}
            title="Refresh schema"
            aria-label="Refresh schema"
            className="icon-button !h-7 !w-7"
          >
            <RefreshCw
              size={14}
              className={cn(loading && 'animate-spin text-[#14213D] dark:text-[#EEC067]')}
            />
          </button>
          <button
            type="button"
            onClick={onOpenFullSchema}
            title="Open full Schema Explorer & Relationship Graph"
            aria-label="Open full Schema Explorer"
            className="icon-button !h-7 !w-7"
          >
            <ExternalLink size={14} />
          </button>
          <button
            type="button"
            onClick={onClose}
            title="Collapse Schema Explorer"
            aria-label="Collapse Schema Explorer"
            className="icon-button !h-7 !w-7"
          >
            <PanelRightClose size={15} className="hidden xl:block" />
            <X size={15} className="xl:hidden" />
          </button>
        </div>
      </div>

      {/* Search */}
      <div className="border-b border-[#D4CCBC] bg-[#FCF9F4] p-3 dark:border-[#2C3038] dark:bg-[#141619]">
        <div className="relative">
          <Search
            size={14}
            className="absolute left-3 top-1/2 -translate-y-1/2 text-[#6E778C] dark:text-[#737B7E]"
          />
          <input
            type="text"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="Search tables or columns…"
            aria-label="Search schema tables or columns"
            className="w-full rounded-lg border border-[#D4CCBC] bg-white py-1.5 pl-8 pr-7 text-xs text-[#14213D] placeholder:text-[#6E778C] focus:border-[#14213D] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:placeholder:text-[#737B7E] dark:focus:border-[#EEC067]"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label="Clear schema search"
              className="absolute right-2 top-1/2 -translate-y-1/2 text-[#6E778C] hover:text-[#3E4A63] dark:hover:text-[#FAF7F2]"
            >
              <X size={13} />
            </button>
          )}
        </div>
      </div>

      {/* Tree Content */}
      <div className="min-h-0 flex-1 overflow-y-auto p-2.5">
        {loading && !schema ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
            <LoaderCircle size={15} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
            Inspecting connected sources…
          </div>
        ) : error ? (
          <div className="rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] p-3 text-xs text-[#A84141] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777]">
            <p className="font-semibold">Unable to load schema</p>
            <p className="mt-1 text-[11px]">{error}</p>
            <button
              type="button"
              onClick={() => void loadSchema(false)}
              className="mt-2 rounded border border-[#F1C5C5] bg-white px-2.5 py-1 text-[11px] font-semibold text-[#C45151] hover:bg-[#FDEEEE] dark:border-[#D97777]/40 dark:bg-[#1C1E22] dark:text-[#D97777] dark:hover:bg-[#24272D]"
            >
              Retry
            </button>
          </div>
        ) : filteredSources.length === 0 ? (
          <div className="px-3 py-10 text-center">
            <Database size={22} className="mx-auto text-[#6E778C] dark:text-[#737B7E]" />
            <p className="mt-2.5 text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              {query ? 'No matching tables or columns' : 'No connected schema'}
            </p>
            <p className="mt-1 text-[11px] leading-4 text-[#3E4A63] dark:text-[#C5C9D0]">
              {query
                ? 'Try another table or column keyword.'
                : 'Connect a SQL database or upload an Excel/CSV file to inspect its schema.'}
            </p>
          </div>
        ) : (
          <div className="space-y-2">
            {filteredSources.map(source => {
              const sourceKey = `${source.kind}:${source.id}`;
              const isSourceOpen = expandedSources[sourceKey] ?? true;
              return (
                <div
                  key={sourceKey}
                  className="overflow-hidden rounded-lg border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#1C1E22]"
                >
                  <button
                    type="button"
                    onClick={() =>
                      setExpandedSources(prev => ({ ...prev, [sourceKey]: !isSourceOpen }))
                    }
                    className="flex w-full items-center gap-2 bg-[#FCF9F4] px-2.5 py-2 text-left transition-colors hover:bg-[#F6F2EA] dark:bg-[#24272D]/70 dark:hover:bg-[#24272D]"
                  >
                    {isSourceOpen ? (
                      <ChevronDown size={14} className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]" />
                    ) : (
                      <ChevronRight size={14} className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]" />
                    )}
                    {source.kind === 'sql' ? (
                      <Database size={14} className="shrink-0 text-[#14213D] dark:text-[#EEC067]" />
                    ) : (
                      <FileSpreadsheet
                        size={14}
                        className="shrink-0 text-[#168B61] dark:text-[#55B88A]"
                      />
                    )}
                    <span className="min-w-0 flex-1 truncate text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                      {source.label}
                    </span>
                    <span className="rounded border border-[#D4CCBC] bg-white px-1.5 py-0.5 text-[10px] font-medium text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                      {source.tables.length}
                    </span>
                  </button>

                  {isSourceOpen && (
                    <div className="divide-y divide-[#F6F2EA] dark:divide-[#2C3038]/70">
                      {source.tables.map(table => {
                        const tableKey = `${sourceKey}:${table.name}`;
                        const isTableOpen =
                          Boolean(query.trim()) || Boolean(expandedTables[tableKey]);
                        const colEntries = Object.entries(table.columns);
                        const q = query.trim().toLowerCase();
                        const visibleCols = q
                          ? colEntries.filter(
                              ([colName]) =>
                                table.name.toLowerCase().includes(q) ||
                                colName.toLowerCase().includes(q),
                            )
                          : colEntries;

                        return (
                          <div key={tableKey} className="bg-white dark:bg-[#1C1E22]">
                            <div className="group flex items-center gap-1.5 px-2.5 py-1.5 hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]/70">
                              <button
                                type="button"
                                onClick={() =>
                                  setExpandedTables(prev => ({
                                    ...prev,
                                    [tableKey]: !isTableOpen,
                                  }))
                                }
                                className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                              >
                                {isTableOpen ? (
                                  <ChevronDown
                                    size={13}
                                    className="shrink-0 text-[#6E778C] dark:text-[#737B7E]"
                                  />
                                ) : (
                                  <ChevronRight
                                    size={13}
                                    className="shrink-0 text-[#6E778C] dark:text-[#737B7E]"
                                  />
                                )}
                                <Table2
                                  size={13}
                                  className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]"
                                />
                                <span
                                  className="min-w-0 flex-1 truncate text-xs font-medium text-[#14213D] dark:text-[#C5C9D0]"
                                  title={table.name}
                                >
                                  {table.name}
                                </span>
                                <span className="text-[10px] tabular-nums text-[#6E778C] dark:text-[#737B7E]">
                                  {colEntries.length}
                                </span>
                              </button>
                              {onAskAboutTable && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    onAskAboutTable(`Show a summary of records from ${table.name}`)
                                  }
                                  title={`Ask about ${table.name}`}
                                  className="hidden rounded px-1.5 py-0.5 text-[10px] font-semibold text-[#14213D] hover:bg-[#D9E2FF] group-hover:inline-block dark:text-[#EEC067] dark:hover:bg-[#EEC067]/15"
                                >
                                  Ask
                                </button>
                              )}
                            </div>

                            {isTableOpen && (
                              <div className="border-t border-[#F6F2EA] bg-[#FCF9F4] px-3 py-2 dark:border-[#2C3038] dark:bg-[#141619]">
                                {table.description && (
                                  <p className="mb-2 rounded-md border border-[#D4CCBC] bg-white px-2.5 py-1.5 text-[11px] leading-4 text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0]">
                                    {table.description}
                                  </p>
                                )}
                                <div className="space-y-1">
                                  {visibleCols.map(([colName, colMeta]) => {
                                    const fkTargets = table.foreignKeys.get(colName);
                                    return (
                                      <div
                                        key={colName}
                                        className="flex items-center justify-between gap-2 rounded px-1.5 py-1 text-[11px] hover:bg-white dark:hover:bg-[#1C1E22]"
                                      >
                                        <div className="flex min-w-0 items-center gap-1.5">
                                          {colMeta.primary_key && (
                                            <span
                                              title="Primary Key"
                                              className="inline-flex items-center gap-0.5 rounded border border-[#EAD5A7] bg-[#FDF6E7] px-1 py-0.5 text-[9px] font-bold text-[#A97928] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/14 dark:text-[#D6A85C]"
                                            >
                                              <KeyRound size={9} />
                                              PK
                                            </span>
                                          )}
                                          {fkTargets && (
                                            <span
                                              title={`Foreign Key → ${fkTargets.join(', ')}`}
                                              className="inline-flex items-center gap-0.5 rounded border border-[#B6C6F2] bg-[#D9E2FF] px-1 py-0.5 text-[9px] font-bold text-[#14213D] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067]"
                                            >
                                              <Link2 size={9} />
                                              FK
                                            </span>
                                          )}
                                          <span
                                            className="truncate font-mono text-[11px] text-[#14213D] dark:text-[#FAF7F2]"
                                            title={colName}
                                          >
                                            {colName}
                                          </span>
                                        </div>
                                        <span className="shrink-0 font-mono text-[10px] uppercase text-[#3E4A63] dark:text-[#C5C9D0]">
                                          {colMeta.type || 'unknown'}
                                        </span>
                                      </div>
                                    );
                                  })}
                                </div>

                                {table.outgoingRels.length > 0 && (
                                  <div className="mt-2 border-t border-[#D4CCBC] pt-2 dark:border-[#2C3038]">
                                    <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                                      Relationships
                                    </div>
                                    <div className="space-y-1">
                                      {table.outgoingRels.map((rel, i) => (
                                        <div
                                          key={i}
                                          className="flex items-center gap-1 truncate font-mono text-[10px] text-[#3E4A63] dark:text-[#C5C9D0]"
                                          title={`${rel.from_table}.${rel.from_columns.join(',')} → ${rel.to_table}.${rel.to_columns.join(',')}`}
                                        >
                                          <Link2
                                            size={10}
                                            className="shrink-0 text-[#14213D] dark:text-[#EEC067]"
                                          />
                                          <span className="truncate">
                                            {rel.from_columns.join(', ')} → {rel.to_table}.
                                            {rel.to_columns.join(', ')}
                                          </span>
                                        </div>
                                      ))}
                                    </div>
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop Resizable Right Panel */}
      <aside
        style={{ width }}
        className="relative sticky top-0 hidden h-screen shrink-0 border-l border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#141619] xl:block"
        aria-label="Schema Explorer Sidebar"
      >
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize Schema Explorer"
          onMouseDown={() => {
            draggingRef.current = true;
            document.body.style.cursor = 'col-resize';
            document.body.style.userSelect = 'none';
          }}
          className="absolute -left-1 top-0 z-20 h-full w-2 cursor-col-resize transition-colors hover:bg-[#14213D]/25 dark:hover:bg-[#EEC067]/35"
        />
        {content}
      </aside>

      {/* Tablet / Mobile Drawer */}
      <div className="fixed inset-0 z-50 xl:hidden">
        <button
          type="button"
          aria-label="Close Schema Explorer"
          onClick={onClose}
          className="absolute inset-0 bg-black/45 backdrop-blur-[1px]"
        />
        <aside className="absolute right-0 top-0 h-full w-full max-w-[340px] border-l border-[#D4CCBC] bg-white shadow-float dark:border-[#2C3038] dark:bg-[#141619]">
          {content}
        </aside>
      </div>
    </>
  );
}
