import { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  BarChart3,
  BookOpenText,
  Briefcase,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Database,
  FileSpreadsheet,
  Folder,
  GitBranch,
  KeyRound,
  Link2,
  MapPin,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Users,
  Wallet,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { SchemaResponse } from '../lib/api';
import { api } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import {
  filterSchemaGroups,
  getHighlightSegments,
  groupSchemaTables,
  type SchemaGroupIconKey,
  type SchemaTableEntry,
} from '../lib/schemaGrouping';
import {
  clearSchemaClientCache,
  getCachedSchemaEntry,
  getInFlightSchemaPromise,
  setCachedSchemaEntry,
  setInFlightSchemaPromise,
} from '../lib/schemaCache';
import ProcessingIndicator from '../components/ProcessingIndicator';
import { Button, Empty, Loading } from '../components/UI';

const PlainView = lazy(() => import('../components/PlainView'));
export { clearSchemaClientCache };

type SchemaStatusState = 'idle' | 'running' | 'completed' | 'error';

const EXPANDED_GROUPS_STORAGE_KEY = 'atlas_schema_expanded_groups_v1';

function readPersistedGroups(): string[] | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.sessionStorage.getItem(EXPANDED_GROUPS_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : null;
  } catch {
    return null;
  }
}

function writePersistedGroups(ids: string[]) {
  if (typeof window === 'undefined') return;
  try {
    window.sessionStorage.setItem(EXPANDED_GROUPS_STORAGE_KEY, JSON.stringify(ids));
  } catch {
    /* ignore storage quota errors */
  }
}

export function AdvisoryDescription({
  description,
  status,
}: {
  description?: string;
  status?: string;
}) {
  if (description) return <>{description}</>;
  return (
    <span className="text-[#3E4A63] dark:text-[#C7CEDE]">
      {status !== 'ready' ? 'AI advisory unavailable (see warning above)' : 'Not described'}
    </span>
  );
}

export function schemaTableItems(schema: SchemaResponse | null): SchemaTableEntry[] {
  const items: SchemaTableEntry[] = [];
  for (const [db, meta] of Object.entries(schema?.schema.sql || {})) {
    const rels = meta.relationships ?? [];
    for (const [name, table] of Object.entries(meta.tables || {})) {
      const tableRels = rels.filter(rel => rel.from_table === name || rel.to_table === name);
      items.push({
        key: `${db}/${name}`,
        name,
        db: meta.label || db,
        sourceId: db,
        source: 'sql',
        columns: table.columns,
        description: table.description,
        relationships: rels,
        columnCount: Object.keys(table.columns || {}).length,
        relationshipCount: tableRels.length,
      });
    }
  }
  for (const [name, meta] of Object.entries(schema?.schema.excel || {})) {
    items.push({
      key: name,
      name,
      db: 'Spreadsheet',
      sourceId: `file:${name}`,
      source: 'file',
      columns: meta.columns,
      columnCount: Object.keys(meta.columns || {}).length,
      relationshipCount: 0,
    });
  }
  return items;
}

function GroupIcon({ icon }: { icon: SchemaGroupIconKey }) {
  const cls = 'shrink-0 text-[#3E4A63] dark:text-[#C7CEDE]';
  switch (icon) {
    case 'users':
      return <Users size={16} strokeWidth={1.5} className={cls} />;
    case 'building':
      return <Building2 size={16} strokeWidth={1.5} className={cls} />;
    case 'wallet':
      return <Wallet size={16} strokeWidth={1.5} className={cls} />;
    case 'chart':
      return <BarChart3 size={16} strokeWidth={1.5} className={cls} />;
    case 'map':
      return <MapPin size={16} strokeWidth={1.5} className={cls} />;
    case 'briefcase':
      return <Briefcase size={16} strokeWidth={1.5} className={cls} />;
    case 'sliders':
      return <SlidersHorizontal size={16} strokeWidth={1.5} className={cls} />;
    case 'sheet':
      return <FileSpreadsheet size={16} strokeWidth={1.5} className={cls} />;
    default:
      return <Folder size={16} strokeWidth={1.5} className={cls} />;
  }
}

function HighlightText({ text, query }: { text: string; query: string }) {
  const segments = getHighlightSegments(text, query);
  return (
    <>
      {segments.map((seg, idx) =>
        seg.match ? (
          <mark
            key={idx}
            className="rounded-xs bg-[#14213D]/15 px-0.5 text-[#0A7B5F] dark:bg-[#EEC067]/25 dark:text-[#7FD6BE]"
          >
            {seg.text}
          </mark>
        ) : (
          <span key={idx}>{seg.text}</span>
        ),
      )}
    </>
  );
}

type SchemaProps = {
  sourceRevision?: number;
  onPlainViewChange?: (active: boolean) => void;
};

export default function Schema({ sourceRevision = 0, onPlainViewChange }: SchemaProps = {}) {
  const cachedSchemaEntry = getCachedSchemaEntry();
  const initialCached =
    cachedSchemaEntry && cachedSchemaEntry.revision === sourceRevision
      ? cachedSchemaEntry.data
      : null;
  const [schema, setSchema] = useState<SchemaResponse | null>(initialCached);
  const [busy, setBusy] = useState(false);
  const [statusState, setStatusState] = useState<SchemaStatusState>(
    initialCached ? 'completed' : 'idle',
  );
  const [query, setQuery] = useState('');
  const [selectedGroupFilter, setSelectedGroupFilter] = useState<string>('all');
  const [selectedSourceFilter, setSelectedSourceFilter] = useState<string>('all');
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});
  const [selectedTableKey, setSelectedTableKey] = useState<string | null>(null);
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
  const initializedGroupsRef = useRef(false);

  async function load(refresh = false) {
    if (loadingRef.current) return;
    const cachedSchemaEntry = getCachedSchemaEntry();
    if (!refresh && cachedSchemaEntry && cachedSchemaEntry.revision === sourceRevision) {
      setSchema(cachedSchemaEntry.data);
      setStatusState('completed');
      setBusy(false);
      return;
    }

    loadingRef.current = true;
    setBusy(true);
    setStatusState('running');

    try {
      const inFlightSchemaPromise = getInFlightSchemaPromise();
      const promise =
        !refresh && inFlightSchemaPromise
          ? inFlightSchemaPromise
          : (() => {
              const next = api.schema(refresh).finally(() => {
                setInFlightSchemaPromise(null);
              });
              setInFlightSchemaPromise(next);
              return next;
            })();
      const data = await promise;
      setCachedSchemaEntry({ revision: sourceRevision, data });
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
    void load(false);
    return () => {
      mountedRef.current = false;
    };
  }, [sourceRevision]);

  const tables = useMemo(() => schemaTableItems(schema), [schema]);
  const groups = useMemo(() => groupSchemaTables(tables), [tables]);

  // Restore persisted expanded groups once groups are discovered; default to first 2 groups (or all if <= 3)
  useEffect(() => {
    if (!groups.length || initializedGroupsRef.current) return;
    initializedGroupsRef.current = true;
    const saved = readPersistedGroups();
    if (saved !== null) {
      const savedSet = new Set(saved);
      const next: Record<string, boolean> = {};
      for (const g of groups) {
        next[g.id] = savedSet.has(g.id);
      }
      setExpandedGroups(next);
      return;
    }
    const initial: Record<string, boolean> = {};
    groups.forEach((g, idx) => {
      initial[g.id] = groups.length <= 3 || idx < 2;
    });
    setExpandedGroups(initial);
  }, [groups]);

  const sourcesList = useMemo(() => {
    const map = new Map<string, string>();
    for (const t of tables) {
      if (!map.has(t.sourceId)) {
        map.set(t.sourceId, t.db);
      }
    }
    return Array.from(map.entries()).map(([id, label]) => ({ id, label }));
  }, [tables]);

  const filteredGroups = useMemo(
    () => filterSchemaGroups(groups, query, selectedGroupFilter, selectedSourceFilter),
    [groups, query, selectedGroupFilter, selectedSourceFilter],
  );

  const visibleTableCount = useMemo(
    () => filteredGroups.reduce((sum, g) => sum + g.tables.length, 0),
    [filteredGroups],
  );

  const totalColumns = useMemo(
    () => tables.reduce((sum, t) => sum + t.columnCount, 0),
    [tables],
  );

  const describedCount = useMemo(
    () => tables.filter(t => Boolean(t.description)).length,
    [tables],
  );

  const hasSqlSources = Boolean(schema?.schema.sql && Object.keys(schema.schema.sql).length);
  const isSearching = query.trim().length > 0;

  function toggleGroup(groupId: string) {
    setExpandedGroups(prev => {
      const next = { ...prev, [groupId]: !prev[groupId] };
      writePersistedGroups(Object.entries(next).filter(([, open]) => open).map(([id]) => id));
      return next;
    });
  }

  function expandAll() {
    const next: Record<string, boolean> = {};
    for (const g of groups) {
      next[g.id] = true;
    }
    setExpandedGroups(next);
    writePersistedGroups(groups.map(g => g.id));
  }

  function collapseAll() {
    const next: Record<string, boolean> = {};
    for (const g of groups) {
      next[g.id] = false;
    }
    setExpandedGroups(next);
    writePersistedGroups([]);
  }

  if (plainViewActive && schema) {
    return (
      <Suspense fallback={<Loading label="Loading ERD workspace..." />}>
        <PlainView sources={schema.schema.sql} onClose={() => setPlainView(false)} />
      </Suspense>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-[#D4CCBC] pb-4 dark:border-[#293961]">
        <div className="min-w-0">
          <h1 className="font-display text-2xl font-medium tracking-tight text-[#14213D] dark:text-[#EDEDED]">
            Schema Explorer
          </h1>
          <p className="mt-1 text-sm text-[#52645F] dark:text-[#A1A1A6]">
            Browse discovered tables, columns, keys, and verified relationships across connected sources
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={expandAll}
            disabled={!groups.length}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#D4CCBC] bg-white px-3 text-xs font-medium text-[#3B4D48] transition-colors duration-150 hover:bg-[#F4F6F5] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#14213D] disabled:opacity-40 dark:border-[#293961] dark:bg-[#19191B] dark:text-[#D4D4D8] dark:hover:bg-[#232325] dark:focus-visible:ring-[#EEC067]"
          >
            <ChevronsUpDown size={14} strokeWidth={1.5} />
            Expand all
          </button>
          <button
            type="button"
            onClick={collapseAll}
            disabled={!groups.length}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#D4CCBC] bg-white px-3 text-xs font-medium text-[#3B4D48] transition-colors duration-150 hover:bg-[#F4F6F5] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#14213D] disabled:opacity-40 dark:border-[#293961] dark:bg-[#19191B] dark:text-[#D4D4D8] dark:hover:bg-[#232325] dark:focus-visible:ring-[#EEC067]"
          >
            <ChevronsDownUp size={14} strokeWidth={1.5} />
            Collapse all
          </button>
          <Button
            variant="ghost"
            onClick={() => setPlainView(v => !v)}
            disabled={!hasSqlSources}
            className="!h-8 !px-3 !text-xs"
          >
            <GitBranch size={14} strokeWidth={1.5} />
            Plain view
          </Button>
          <Button
            variant="primary"
            busy={busy}
            onClick={() => void load(true)}
            className="!h-8 !px-3 !text-xs"
          >
            <RefreshCw size={14} strokeWidth={1.5} />
            Refresh schema
          </Button>
        </div>
      </div>

      {busy && <ProcessingIndicator mode="schema" />}

      {/* Per-source Warnings */}
      {schema?.errors && Object.keys(schema.errors).length > 0 && (
        <div className="space-y-2">
          {Object.entries(schema.errors).map(([sourceId, message]) => (
            <div
              key={sourceId}
              role="alert"
              className="flex items-start gap-3 rounded-xl border border-[#EAD5A7] bg-[#FDF6E7] px-4 py-3 text-xs text-[#8E6420] dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/10 dark:text-[#EAD5A7]"
            >
              <AlertCircle size={16} strokeWidth={1.5} className="mt-0.5 shrink-0" />
              <div className="min-w-0">
                <div className="font-medium">
                  {schema.schema.sql[sourceId]?.label || sourceId}: Schema inspection warning
                </div>
                <p className="mt-0.5 leading-5">
                  {sanitizeErrorMessage(message.replace(/\b(?:qwen|ollama)\b/gi, 'AI'), 'schema')}
                </p>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Compact Summary Row (Unslop: numbers only, hairline borders, 4px grid) */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {[
          { label: 'Discovered tables', value: tables.length },
          { label: 'Total columns', value: totalColumns },
          { label: 'Table descriptions', value: describedCount },
        ].map(stat => (
          <div
            key={stat.label}
            className="rounded-xl border border-[#D4CCBC] bg-white px-4 py-3 dark:border-[#293961] dark:bg-[#19191B]"
          >
            <div className="text-xs text-[#52645F] dark:text-[#A1A1A6]">{stat.label}</div>
            <div className="mt-1 font-display text-2xl font-medium tabular-nums text-[#14213D] dark:text-[#EDEDED]">
              {stat.value}
            </div>
          </div>
        ))}
      </div>

      {/* Search & Filter Toolbar */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1">
          <Search
            size={16}
            strokeWidth={1.5}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#3E4A63] dark:text-[#85858B]"
          />
          <input
            type="search"
            aria-label="Search schema"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="Search tables, columns, or descriptions"
            className="h-9 w-full rounded-lg border border-[#D8E0DD] bg-white pl-9 pr-8 text-sm text-[#14213D] placeholder-[#7A8A85] transition-colors duration-150 focus:border-[#14213D] focus:outline-none dark:border-[#293961] dark:bg-[#19191B] dark:text-[#EDEDED] dark:placeholder-[#85858B] dark:focus:border-[#EEC067]"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label="Clear search"
              className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded p-0.5 text-[#3E4A63] hover:text-[#14213D] dark:text-[#85858B] dark:hover:text-[#EDEDED]"
            >
              <X size={14} strokeWidth={1.5} />
            </button>
          )}
        </div>

        {groups.length > 1 && (
          <select
            aria-label="Filter by group"
            value={selectedGroupFilter}
            onChange={e => setSelectedGroupFilter(e.target.value)}
            className="h-9 rounded-lg border border-[#D8E0DD] bg-white px-3 text-xs font-medium text-[#3B4D48] transition-colors duration-150 focus:border-[#14213D] focus:outline-none dark:border-[#293961] dark:bg-[#19191B] dark:text-[#D4D4D8] dark:focus:border-[#EEC067]"
          >
            <option value="all">All groups ({groups.length})</option>
            {groups.map(g => (
              <option key={g.id} value={g.id}>
                {g.label} ({g.tables.length})
              </option>
            ))}
          </select>
        )}

        {sourcesList.length > 1 && (
          <select
            aria-label="Filter by data source"
            value={selectedSourceFilter}
            onChange={e => setSelectedSourceFilter(e.target.value)}
            className="h-9 rounded-lg border border-[#D8E0DD] bg-white px-3 text-xs font-medium text-[#3B4D48] transition-colors duration-150 focus:border-[#14213D] focus:outline-none dark:border-[#293961] dark:bg-[#19191B] dark:text-[#D4D4D8] dark:focus:border-[#EEC067]"
          >
            <option value="all">All sources ({sourcesList.length})</option>
            {sourcesList.map(src => (
              <option key={src.id} value={src.id}>
                {src.label}
              </option>
            ))}
          </select>
        )}
      </div>

      {/* Active filter summary */}
      {(isSearching || selectedGroupFilter !== 'all' || selectedSourceFilter !== 'all') && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[#52645F] dark:text-[#A1A1A6]">
          <span className="tabular-nums">
            Showing {visibleTableCount} of {tables.length} tables across {filteredGroups.length}{' '}
            {filteredGroups.length === 1 ? 'group' : 'groups'}
          </span>
          <button
            type="button"
            onClick={() => {
              setQuery('');
              setSelectedGroupFilter('all');
              setSelectedSourceFilter('all');
            }}
            className="font-medium text-[#14213D] hover:underline dark:text-[#EEC067]"
          >
            Reset filters
          </button>
        </div>
      )}

      {/* Grouped Expandable Sections */}
      {busy && !schema ? (
        <Loading label="Preparing table and column metadata" />
      ) : !filteredGroups.length ? (
        <Empty
          title={isSearching ? 'No matching tables or columns' : 'No schema available'}
          description={
            isSearching
              ? `No tables, columns, or descriptions matched "${query.trim()}". Try a shorter keyword or reset filters.`
              : 'Connect a SQL database or upload a spreadsheet in Data Sources to inspect its structure.'
          }
          icon={<BookOpenText size={20} strokeWidth={1.5} />}
        />
      ) : (
        <div className="space-y-3" data-testid="schema-groups-container">
          {filteredGroups.map(group => {
            // Auto-reveal matching groups during active search without mutating saved manual state
            const isOpen = isSearching || selectedGroupFilter !== 'all' ? true : Boolean(expandedGroups[group.id]);
            const selectedInGroup = group.tables.find(t => t.key === selectedTableKey) ?? null;

            return (
              <section
                key={group.id}
                data-testid={`schema-group-${group.id}`}
                className="rounded-xl border border-[#D4CCBC] bg-white dark:border-[#293961] dark:bg-[#19191B]"
              >
                {/* Group Header */}
                <button
                  type="button"
                  onClick={() => toggleGroup(group.id)}
                  aria-expanded={isOpen}
                  className="flex w-full items-center justify-between gap-3 rounded-xl px-4 py-3 text-left transition-colors duration-150 hover:bg-[#FCF9F4] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#14213D] dark:hover:bg-[#232325] dark:focus-visible:ring-[#EEC067]"
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <GroupIcon icon={group.icon} />
                    <span className="truncate text-sm font-medium text-[#14213D] dark:text-[#EDEDED]">
                      {group.label}
                    </span>
                    <span className="font-mono text-xs tabular-nums text-[#3E4A63] dark:text-[#C7CEDE]">
                      {group.tables.length} {group.tables.length === 1 ? 'table' : 'tables'}
                    </span>
                  </div>
                  <span className="shrink-0 text-[#3E4A63] dark:text-[#C7CEDE]">
                    {isOpen ? (
                      <ChevronDown size={16} strokeWidth={1.5} />
                    ) : (
                      <ChevronRight size={16} strokeWidth={1.5} />
                    )}
                  </span>
                </button>

                {/* Expanded 2-Column Compact Table Directory */}
                {isOpen && (
                  <div className="border-t border-[#D4CCBC] p-3 dark:border-[#293961]">
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                      {group.tables.map(item => {
                        const isSelected = selectedTableKey === item.key;
                        const matchedCols = group.matchedColumnsByTable[item.key] ?? [];
                        return (
                          <button
                            key={item.key}
                            type="button"
                            data-testid={`schema-table-${item.name}`}
                            aria-expanded={isSelected}
                            onClick={() =>
                              setSelectedTableKey(prev => (prev === item.key ? null : item.key))
                            }
                            className={`flex w-full items-center justify-between gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#14213D] dark:focus-visible:ring-[#EEC067] ${
                              isSelected
                                ? 'border-[#14213D] bg-[#D9E2FF]/50 dark:border-[#EEC067]/70 dark:bg-[#232325]'
                                : 'border-[#E8EEEB] bg-[#FAFAFA] hover:border-[#B8AF9D] hover:bg-white dark:border-[#262628] dark:bg-[#141415] dark:hover:border-[#3B4F82] dark:hover:bg-[#232325]'
                            }`}
                          >
                            <div className="flex min-w-0 items-center gap-2.5">
                              {item.source === 'sql' ? (
                                <Database
                                  size={16}
                                  strokeWidth={1.5}
                                  className={
                                    isSelected
                                      ? 'shrink-0 text-[#14213D] dark:text-[#EEC067]'
                                      : 'shrink-0 text-[#3E4A63] dark:text-[#C7CEDE]'
                                  }
                                />
                              ) : (
                                <FileSpreadsheet
                                  size={16}
                                  strokeWidth={1.5}
                                  className={
                                    isSelected
                                      ? 'shrink-0 text-[#14213D] dark:text-[#EEC067]'
                                      : 'shrink-0 text-[#3E4A63] dark:text-[#C7CEDE]'
                                  }
                                />
                              )}
                              <div className="min-w-0">
                                <div className="truncate font-mono text-[13px] font-medium text-[#14213D] dark:text-[#EDEDED]">
                                  <HighlightText text={item.name} query={query} />
                                </div>
                                {matchedCols.length > 0 && (
                                  <div className="mt-0.5 truncate text-[11px] text-[#52645F] dark:text-[#A1A1A6]">
                                    Matched columns:{' '}
                                    {matchedCols.slice(0, 3).map((col, idx) => (
                                      <span key={col}>
                                        {idx > 0 ? ', ' : ''}
                                        <HighlightText text={col} query={query} />
                                      </span>
                                    ))}
                                    {matchedCols.length > 3 ? ` +${matchedCols.length - 3}` : ''}
                                  </div>
                                )}
                              </div>
                            </div>

                            <div className="flex shrink-0 items-center gap-2 font-mono text-xs tabular-nums text-[#3E4A63] dark:text-[#85858B]">
                              <span>{item.columnCount} cols</span>
                              {item.relationshipCount > 0 && (
                                <>
                                  <span aria-hidden="true">·</span>
                                  <span>{item.relationshipCount} rels</span>
                                </>
                              )}
                            </div>
                          </button>
                        );
                      })}
                    </div>

                    {/* Detailed Table Schema View (opens inline below grid when a table in this group is selected) */}
                    {selectedInGroup && (() => {
                      const tableRels = (selectedInGroup.relationships ?? []).filter(
                        rel =>
                          rel.from_table === selectedInGroup.name ||
                          rel.to_table === selectedInGroup.name,
                      );
                      const fkColumns = new Set(
                        (selectedInGroup.relationships ?? [])
                          .filter(rel => rel.from_table === selectedInGroup.name)
                          .flatMap(rel => rel.from_columns),
                      );
                      const statusKey =
                        selectedInGroup.source === 'sql'
                          ? selectedInGroup.sourceId
                          : selectedInGroup.name;

                      return (
                        <div
                          data-testid={`schema-detail-${selectedInGroup.name}`}
                          className="mt-3 rounded-lg border border-[#D4CCBC] bg-[#FAFAFA] p-4 dark:border-[#293961] dark:bg-[#141415]"
                        >
                          <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0">
                              <div className="flex items-center gap-2">
                                <span className="font-mono text-sm font-medium text-[#14213D] dark:text-[#EDEDED]">
                                  {selectedInGroup.name}
                                </span>
                                <span className="font-mono text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                                  {selectedInGroup.db}
                                </span>
                              </div>
                              <p className="mt-1 text-xs leading-5 text-[#52645F] dark:text-[#A1A1A6]">
                                <AdvisoryDescription
                                  description={selectedInGroup.description}
                                  status={schema?.status?.[statusKey]}
                                />
                              </p>
                            </div>
                            <button
                              type="button"
                              onClick={() => setSelectedTableKey(null)}
                              aria-label="Close table details"
                              className="rounded-md p-1 text-[#3E4A63] transition-colors duration-150 hover:bg-[#E8EEEB] hover:text-[#14213D] dark:text-[#85858B] dark:hover:bg-[#232325] dark:hover:text-[#EDEDED]"
                            >
                              <X size={16} strokeWidth={1.5} />
                            </button>
                          </div>

                          <div className="overflow-x-auto rounded-lg border border-[#D4CCBC] bg-white dark:border-[#293961] dark:bg-[#19191B]">
                            <table className="w-full min-w-[480px] text-left text-xs">
                              <thead className="border-b border-[#D4CCBC] bg-[#FCF9F4] dark:border-[#293961] dark:bg-[#141415]">
                                <tr className="text-xs font-medium text-[#52645F] dark:text-[#A1A1A6]">
                                  <th className="px-4 py-2">Column</th>
                                  <th className="px-4 py-2">Data type</th>
                                  <th className="px-4 py-2">Constraints</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-[#F6F2EA] dark:divide-[#262628]">
                                {Object.entries(selectedInGroup.columns).map(([colName, col]) => {
                                  const isFk = fkColumns.has(colName);
                                  return (
                                    <tr
                                      key={colName}
                                      className="transition-colors duration-150 hover:bg-[#FCF9F4] dark:hover:bg-[#232325]"
                                    >
                                      <td className="px-4 py-2 font-mono font-medium text-[#14213D] dark:text-[#EDEDED]">
                                        <HighlightText text={colName} query={query} />
                                        {col.hint && (
                                          <div className="mt-0.5 font-sans text-[11px] font-normal text-[#3E4A63] dark:text-[#85858B]">
                                            <HighlightText text={col.hint} query={query} />
                                          </div>
                                        )}
                                      </td>
                                      <td className="px-4 py-2">
                                        <code className="rounded bg-[#F4F6F5] px-2 py-0.5 font-mono text-[11px] text-[#3B4D48] dark:bg-[#232325] dark:text-[#C7CEDE]">
                                          {col.type}
                                        </code>
                                      </td>
                                      <td className="px-4 py-2">
                                        <div className="flex flex-wrap items-center gap-1.5">
                                          {col.primary_key && (
                                            <span className="inline-flex items-center gap-1 rounded border border-[#EAD5A7] bg-[#FDF6E7] px-1.5 py-0.5 font-mono text-[11px] text-[#8E6420] dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/12 dark:text-[#D6A85C]">
                                              <KeyRound size={11} strokeWidth={1.5} />
                                              PK
                                            </span>
                                          )}
                                          {isFk && (
                                            <span className="inline-flex items-center gap-1 rounded border border-[#B6C6F2] bg-[#D9E2FF] px-1.5 py-0.5 font-mono text-[11px] text-[#14213D] dark:border-[#EEC067]/30 dark:bg-[#EEC067]/12 dark:text-[#EEC067]">
                                              <Link2 size={11} strokeWidth={1.5} />
                                              FK
                                            </span>
                                          )}
                                          {col.nullable === false && (
                                            <span className="rounded bg-[#F4F6F5] px-1.5 py-0.5 font-mono text-[11px] text-[#52645F] dark:bg-[#232325] dark:text-[#A1A1A6]">
                                              Not null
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
                            <div className="mt-3 rounded-lg border border-[#D4CCBC] bg-white p-3 dark:border-[#293961] dark:bg-[#19191B]">
                              <div className="mb-1.5 text-xs font-medium text-[#52645F] dark:text-[#A1A1A6]">
                                Verified foreign-key relationships ({tableRels.length})
                              </div>
                              <div className="space-y-1">
                                {tableRels.map((rel, idx) => (
                                  <div
                                    key={idx}
                                    className="flex items-center gap-2 font-mono text-xs text-[#3B4D48] dark:text-[#C7CEDE]"
                                  >
                                    <Link2
                                      size={12}
                                      strokeWidth={1.5}
                                      className="shrink-0 text-[#14213D] dark:text-[#EEC067]"
                                    />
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
                      );
                    })()}
                  </div>
                )}
              </section>
            );
          })}
        </div>
      )}

      {!busy && statusState === 'error' && (
        <div className="flex items-center gap-3 rounded-xl border border-[#F1C5C5] bg-[#FDEEEE] px-4 py-3 text-sm text-[#A84141] dark:border-[#D97777]/30 dark:bg-[#D97777]/12 dark:text-[#D97777]">
          <AlertCircle size={16} strokeWidth={1.5} />
          Unable to complete schema inspection. Verify your source connection and try again.
        </div>
      )}

      {!busy && statusState === 'completed' && (
        <div className="flex items-center gap-2 text-xs text-[#168B61] dark:text-[#55B88A]">
          <CheckCircle2 size={14} strokeWidth={1.5} />
          Schema is ready
        </div>
      )}
    </div>
  );
}
