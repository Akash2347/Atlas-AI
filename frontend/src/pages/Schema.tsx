import { Suspense, lazy, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  AlertCircle,
  BarChart3,
  BookOpenText,
  Briefcase,
  Building2,
  CheckCircle2,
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
import type { Overview, SchemaResponse, Source } from '../lib/api';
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
import DatasourcePillSelect from '../components/DatasourcePillSelect';
import MinimalPillSelect from '../components/MinimalPillSelect';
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
    <span className="text-[#3E4A63] dark:text-[#C5C9D0]">
      {status !== 'ready' ? 'AI advisory unavailable (see warning above)' : 'Not described'}
    </span>
  );
}

function formatSourceKind(kind: string): string {
  const k = (kind || '').toLowerCase();
  if (k === 'mssql') return 'SQL Server';
  if (k === 'mysql') return 'MySQL';
  if (k === 'mariadb') return 'MariaDB';
  if (k === 'postgresql' || k === 'postgres') return 'PostgreSQL';
  if (k === 'sqlite') return 'SQLite';
  if (k === 'excel') return 'Excel';
  if (k === 'csv') return 'CSV';
  if (k === 'file') return 'Spreadsheet';
  return kind || 'Data source';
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
    const displaySheet = meta.sheet || (name.includes('::') ? name.split('::').slice(1).join('::') : name);
    const workbookLabel = schema?.source_label || meta.source_file || 'Spreadsheet';
    const workbookSourceId = schema?.source_id || (meta.source_file ? `file:${meta.source_file}` : `file:${name}`);
    items.push({
      key: name,
      name: displaySheet,
      db: workbookLabel,
      sourceId: workbookSourceId,
      source: 'file',
      columns: meta.columns,
      description: meta.description,
      columnCount: Object.keys(meta.columns || {}).length,
      relationshipCount: 0,
    });
  }
  return items;
}

function GroupIcon({ icon }: { icon: SchemaGroupIconKey }) {
  const cls = 'shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]';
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

function TableDetailCollapse({
  table,
  renderDetail,
}: {
  table: SchemaTableEntry | null;
  renderDetail: (entry: SchemaTableEntry) => ReactNode;
}) {
  const [rendered, setRendered] = useState<SchemaTableEntry | null>(table);
  const [visible, setVisible] = useState(Boolean(table));

  useEffect(() => {
    if (table) {
      setRendered(table);
      const raf = requestAnimationFrame(() => setVisible(true));
      return () => cancelAnimationFrame(raf);
    }
    setVisible(false);
    const timer = window.setTimeout(() => setRendered(null), 260);
    return () => window.clearTimeout(timer);
  }, [table]);

  if (!rendered) return null;

  return (
    <div
      aria-hidden={!visible}
      className={`grid transition-[grid-template-rows,opacity] duration-[250ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
        visible ? 'grid-rows-[1fr] opacity-100' : 'pointer-events-none grid-rows-[0fr] opacity-0'
      }`}
    >
      <div className="overflow-hidden">
        <div
          className={`transition-transform duration-[250ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
            visible ? 'translate-y-0' : '-translate-y-1.5'
          }`}
        >
          {renderDetail(rendered)}
        </div>
      </div>
    </div>
  );
}

type SchemaProps = {
  sourceRevision?: number;
  overview?: Overview | null;
  activeSourceId?: string;
  onPlainViewChange?: (active: boolean) => void;
};

export default function Schema({
  sourceRevision = 0,
  overview,
  activeSourceId,
  onPlainViewChange,
}: SchemaProps = {}) {
  const [fetchedSources, setFetchedSources] = useState<Source[] | null>(null);
  const connectedSources = useMemo(
    () => overview?.sources ?? fetchedSources ?? [],
    [overview?.sources, fetchedSources],
  );

  const [selectedSourceId, setSelectedSourceId] = useState<string>(() => {
    if (activeSourceId && activeSourceId !== 'all') return activeSourceId;
    return overview?.sources?.[0]?.id ?? '';
  });

  // Fallback fetch of connected sources if Schema is rendered standalone without overview prop
  useEffect(() => {
    if (overview?.sources) return;
    let active = true;
    api
      .overview()
      .then(data => {
        if (active) setFetchedSources(data.sources ?? []);
      })
      .catch(() => {
        if (active) setFetchedSources([]);
      });
    return () => {
      active = false;
    };
  }, [overview?.sources, sourceRevision]);

  // Keep selectedSourceId strictly bound to an actually connected datasource (never 'all')
  // Immediately unload schema, tables, columns, and ERD view if the active source is disconnected/revoked.
  useEffect(() => {
    if (connectedSources.length === 0) {
      if (selectedSourceId !== '') setSelectedSourceId('');
      setSchema(null);
      setSelectedTableKey(null);
      setPlainView(false);
      setStatusState('idle');
      return;
    }
    const stillValid = connectedSources.some(s => s.id === selectedSourceId);
    if (!stillValid) {
      setSchema(null);
      setSelectedTableKey(null);
      setPlainView(false);
      const preferred =
        activeSourceId && activeSourceId !== 'all' && connectedSources.some(s => s.id === activeSourceId)
          ? activeSourceId
          : connectedSources[0].id;
      setSelectedSourceId(preferred);
    }
  }, [connectedSources, selectedSourceId, activeSourceId]);

  const selectedSource = useMemo(
    () => connectedSources.find(s => s.id === selectedSourceId) ?? null,
    [connectedSources, selectedSourceId],
  );

  const cachedSchemaEntry = selectedSourceId ? getCachedSchemaEntry(selectedSourceId) : null;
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
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});
  const [selectedTableKey, setSelectedTableKey] = useState<string | null>(null);
  const [plainView, setPlainView] = useState(false);

  const selectedSqlSources = useMemo(() => {
    const sqlMap = schema?.schema.sql ?? {};
    if (!selectedSourceId || !sqlMap[selectedSourceId]) {
      return {};
    }
    return { [selectedSourceId]: sqlMap[selectedSourceId] };
  }, [schema, selectedSourceId]);

  const hasSqlSources = Object.keys(selectedSqlSources).length > 0;
  const plainViewActive = Boolean(plainView && schema && hasSqlSources);

  useEffect(() => {
    onPlainViewChange?.(plainViewActive);
  }, [onPlainViewChange, plainViewActive]);

  useEffect(() => {
    return () => {
      onPlainViewChange?.(false);
    };
  }, [onPlainViewChange]);

  const mountedRef = useRef(true);
  const activeLoadKeyRef = useRef<string>('');
  const initializedGroupsForSourceRef = useRef<string>('');

  async function load(targetSourceId: string, refresh = false) {
    if (!targetSourceId) {
      setSchema(null);
      setStatusState('idle');
      setBusy(false);
      return;
    }
    const cachedEntry = getCachedSchemaEntry(targetSourceId);
    if (!refresh && cachedEntry && cachedEntry.revision === sourceRevision) {
      setSchema(cachedEntry.data);
      setStatusState('completed');
      setBusy(false);
      return;
    }

    const loadKey = `${targetSourceId}:${sourceRevision}:${refresh ? 'refresh' : 'load'}:${Date.now()}`;
    activeLoadKeyRef.current = loadKey;
    setBusy(true);
    setStatusState('running');

    try {
      const inFlightSchemaPromise = getInFlightSchemaPromise(targetSourceId);
      const promise =
        !refresh && inFlightSchemaPromise
          ? inFlightSchemaPromise
          : (() => {
              if (refresh) {
                clearSchemaClientCache(targetSourceId);
              }
              const next = api.schema(refresh, targetSourceId).finally(() => {
                setInFlightSchemaPromise(null, targetSourceId);
              });
              setInFlightSchemaPromise(next, targetSourceId);
              return next;
            })();
      const data = await promise;
      setCachedSchemaEntry({ revision: sourceRevision, data }, targetSourceId);
      if (!mountedRef.current || activeLoadKeyRef.current !== loadKey) return;
      setSchema(data);
      setStatusState('completed');
      if (refresh) {
        toast.success(`Schema refreshed for ${selectedSource?.label ?? 'selected source'}`);
      }
    } catch (err) {
      if (!mountedRef.current || activeLoadKeyRef.current !== loadKey) return;
      setSchema(null);
      setStatusState('error');
      toast.error(sanitizeErrorMessage(err, 'schema'));
    } finally {
      if (mountedRef.current && activeLoadKeyRef.current === loadKey) {
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    mountedRef.current = true;
    setQuery('');
    setSelectedGroupFilter('all');
    setSelectedTableKey(null);
    setPlainView(false);
    if (!selectedSourceId) {
      setSchema(null);
      setStatusState('idle');
      setBusy(false);
    } else {
      const cached = getCachedSchemaEntry(selectedSourceId);
      if (cached && cached.revision === sourceRevision) {
        setSchema(cached.data);
        setStatusState('completed');
        setBusy(false);
      } else {
        setSchema(null);
        void load(selectedSourceId, false);
      }
    }
    return () => {
      mountedRef.current = false;
    };
  }, [selectedSourceId, sourceRevision]);

  const tables = useMemo(() => schemaTableItems(schema), [schema]);
  const groups = useMemo(() => groupSchemaTables(tables), [tables]);

  // Restore persisted expanded groups per datasource; default to first 2 groups (or all if <= 3)
  useEffect(() => {
    if (!groups.length || !selectedSourceId) return;
    if (initializedGroupsForSourceRef.current === selectedSourceId) return;
    initializedGroupsForSourceRef.current = selectedSourceId;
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
  }, [groups, selectedSourceId]);

  const filteredGroups = useMemo(
    () => filterSchemaGroups(groups, query, selectedGroupFilter, 'all'),
    [groups, query, selectedGroupFilter],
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

  const isSearching = query.trim().length > 0;

  const anyExpanded = useMemo(() => {
    if (selectedTableKey !== null) return true;
    if (!groups.length) return false;
    return groups.some((g, idx) =>
      isSearching || selectedGroupFilter !== 'all'
        ? true
        : g.id in expandedGroups
          ? Boolean(expandedGroups[g.id])
          : groups.length <= 3 || idx < 2,
    );
  }, [groups, expandedGroups, selectedTableKey, isSearching, selectedGroupFilter]);

  function toggleGroup(groupId: string) {
    const groupObj = groups.find(g => g.id === groupId);
    const idx = groups.findIndex(g => g.id === groupId);
    const currentlyOpen =
      groupId in expandedGroups
        ? Boolean(expandedGroups[groupId])
        : groups.length <= 3 || idx < 2;
    const nextOpen = !currentlyOpen;
    if (!nextOpen && selectedTableKey && groupObj?.tables.some(t => t.key === selectedTableKey)) {
      setSelectedTableKey(null);
    }
    setExpandedGroups(prev => {
      const next = { ...prev, [groupId]: nextOpen };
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
    setSelectedTableKey(null);
    writePersistedGroups([]);
  }

  function toggleExpandAll() {
    if (anyExpanded) {
      collapseAll();
    } else {
      expandAll();
    }
  }

  if (plainViewActive && schema) {
    return (
      <Suspense fallback={<Loading label="Loading ERD workspace..." />}>
        <PlainView
          sources={selectedSqlSources}
          sourceScopeKey={selectedSourceId}
          onClose={() => setPlainView(false)}
        />
      </Suspense>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-[#D4CCBC] pb-4 dark:border-[#2C3038]">
        <div className="min-w-0">
          <h1 className="font-display text-2xl font-medium tracking-tight text-[#14213D] dark:text-[#EDEDED]">
            Schema Explorer
          </h1>
          <p className="mt-1 text-sm text-[#52645F] dark:text-[#A1A1A6]">
            {selectedSource
              ? `Inspecting isolated schema for ${selectedSource.label} (${formatSourceKind(selectedSource.kind)})`
              : 'Select a connected data source to browse its tables, columns, keys, and verified relationships'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <DatasourcePillSelect
            id="schema-datasource-select"
            testId="schema-datasource-selector"
            sources={connectedSources}
            value={selectedSourceId}
            onChange={setSelectedSourceId}
            ariaLabel="Select data source"
            title={
              selectedSource
                ? `${selectedSource.label} (${formatSourceKind(selectedSource.kind)})`
                : 'Select data source'
            }
            emptyLabel="No connected sources"
            placement="bottom-right"
            size="md"
          />
          <button
            type="button"
            onClick={toggleExpandAll}
            disabled={!groups.length}
            aria-pressed={anyExpanded}
            className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[#2F3238] bg-[#191A1D] px-3.5 text-xs font-medium text-[#F5F2EB] transition-all duration-200 ease-out hover:border-[#454A54] hover:bg-[#202226] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {anyExpanded ? (
              <>
                <ChevronsDownUp size={14} strokeWidth={1.6} className="text-[#9DA3AE]" />
                Collapse all
              </>
            ) : (
              <>
                <ChevronsUpDown size={14} strokeWidth={1.6} className="text-[#9DA3AE]" />
                Expand all
              </>
            )}
          </button>
          <Button
            variant="ghost"
            onClick={() => setPlainView(v => !v)}
            disabled={!hasSqlSources}
            title={
              hasSqlSources
                ? `Open ERD relationship view for ${selectedSource?.label ?? 'selected database'}`
                : 'ERD relationship view is available for SQL databases'
            }
            className="!h-8 !px-3 !text-xs"
          >
            <GitBranch size={14} strokeWidth={1.5} />
            Plain view
          </Button>
          <Button
            variant="primary"
            busy={busy}
            disabled={!selectedSourceId}
            onClick={() => void load(selectedSourceId, true)}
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
            className="rounded-xl border border-[#D4CCBC] bg-white px-4 py-3 dark:border-[#2C3038] dark:bg-[#19191B]"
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
            className="h-9 w-full rounded-lg border border-[#D8E0DD] bg-white pl-9 pr-8 text-sm text-[#14213D] placeholder-[#7A8A85] transition-colors duration-150 focus:border-[#14213D] focus:outline-none dark:border-[#2C3038] dark:bg-[#19191B] dark:text-[#EDEDED] dark:placeholder-[#85858B] dark:focus:border-[#EEC067]"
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
          <MinimalPillSelect
            ariaLabel="Filter by group"
            value={selectedGroupFilter}
            onChange={setSelectedGroupFilter}
            placement="bottom-right"
            size="md"
            options={[
              { value: 'all', label: `All groups (${groups.length})` },
              ...groups.map(g => ({
                value: g.id,
                label: `${g.label} (${g.tables.length})`,
              })),
            ]}
          />
        )}
      </div>

      {/* Active filter summary */}
      {(isSearching || selectedGroupFilter !== 'all') && (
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
            }}
            className="font-medium text-[#14213D] hover:underline dark:text-[#EEC067]"
          >
            Reset filters
          </button>
        </div>
      )}

      {/* Grouped Expandable Sections */}
      {busy && !schema ? (
        <Loading label={`Preparing schema metadata for ${selectedSource?.label ?? 'selected source'}`} />
      ) : !connectedSources.length ? (
        <Empty
          title="No data sources connected"
          description="Connect a SQL database or upload an Excel or CSV file in Data Sources to inspect its schema."
          icon={<BookOpenText size={20} strokeWidth={1.5} />}
        />
      ) : !filteredGroups.length ? (
        <Empty
          title={
            isSearching
              ? 'No matching tables or columns'
              : `No schema available for ${selectedSource?.label ?? 'this source'}`
          }
          description={
            isSearching
              ? `No tables, columns, or descriptions matched "${query.trim()}" in ${selectedSource?.label ?? 'this source'}. Try a shorter keyword or reset filters.`
              : 'No tables or columns were discovered for the selected data source. Verify the connection or click Refresh schema.'
          }
          icon={<BookOpenText size={20} strokeWidth={1.5} />}
        />
      ) : (
        <div className="space-y-3" data-testid="schema-groups-container">
          {filteredGroups.map((group, groupIdx) => {
            // Auto-reveal matching groups during active search without mutating saved manual state
            const defaultOpen = groups.length <= 3 || groupIdx < 2;
            const isOpen =
              isSearching || selectedGroupFilter !== 'all'
                ? true
                : group.id in expandedGroups
                  ? Boolean(expandedGroups[group.id])
                  : defaultOpen;
            const selectedInGroup = group.tables.find(t => t.key === selectedTableKey) ?? null;

            return (
              <section
                key={group.id}
                data-testid={`schema-group-${group.id}`}
                className="rounded-xl border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#19191B]"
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
                    <span className="font-mono text-xs tabular-nums text-[#3E4A63] dark:text-[#C5C9D0]">
                      {group.tables.length} {group.tables.length === 1 ? 'table' : 'tables'}
                    </span>
                  </div>
                  <span className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]">
                    <ChevronRight
                      size={16}
                      strokeWidth={1.5}
                      className={`transition-transform duration-200 ease-out ${isOpen ? 'rotate-90' : 'rotate-0'}`}
                    />
                  </span>
                </button>

                {/* Expanded 2-Column Compact Table Directory (smooth height + opacity + slide) */}
                <div
                  aria-hidden={!isOpen}
                  className={`grid transition-[grid-template-rows,opacity] duration-[250ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
                    isOpen ? 'grid-rows-[1fr] opacity-100' : 'pointer-events-none grid-rows-[0fr] opacity-0'
                  }`}
                >
                  <div className="overflow-hidden">
                    <div
                      className={`border-t border-[#D4CCBC] p-3 transition-transform duration-[250ms] ease-[cubic-bezier(0.22,1,0.36,1)] dark:border-[#2C3038] ${
                        isOpen ? 'translate-y-0' : '-translate-y-1.5'
                      }`}
                    >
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
                                : 'border-[#E8EEEB] bg-[#FAFAFA] hover:border-[#B8AF9D] hover:bg-white dark:border-[#262628] dark:bg-[#141415] dark:hover:border-[#3C424D] dark:hover:bg-[#232325]'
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
                                      : 'shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]'
                                  }
                                />
                              ) : (
                                <FileSpreadsheet
                                  size={16}
                                  strokeWidth={1.5}
                                  className={
                                    isSelected
                                      ? 'shrink-0 text-[#14213D] dark:text-[#EEC067]'
                                      : 'shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]'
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

                    {/* Detailed Table Schema View (smoothly expands/collapses inline below grid) */}
                    <TableDetailCollapse
                      table={selectedInGroup}
                      renderDetail={detailTable => {
                        const tableRels = (detailTable.relationships ?? []).filter(
                          rel =>
                            rel.from_table === detailTable.name ||
                            rel.to_table === detailTable.name,
                        );
                        const fkColumns = new Set(
                          (detailTable.relationships ?? [])
                            .filter(rel => rel.from_table === detailTable.name)
                            .flatMap(rel => rel.from_columns),
                        );
                        const statusKey =
                          detailTable.source === 'sql'
                            ? detailTable.sourceId
                            : detailTable.key;

                        return (
                          <div
                            data-testid={`schema-detail-${detailTable.name}`}
                            className="mt-3 rounded-lg border border-[#D4CCBC] bg-[#FAFAFA] p-4 dark:border-[#2C3038] dark:bg-[#141415]"
                          >
                            <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
                              <div className="min-w-0">
                                <div className="flex items-center gap-2">
                                  <span className="font-mono text-sm font-medium text-[#14213D] dark:text-[#EDEDED]">
                                    {detailTable.name}
                                  </span>
                                  <span className="font-mono text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                                    {detailTable.db}
                                  </span>
                                </div>
                                <p className="mt-1 text-xs leading-5 text-[#52645F] dark:text-[#A1A1A6]">
                                  <AdvisoryDescription
                                    description={detailTable.description}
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

                            <div className="overflow-x-auto rounded-lg border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#19191B]">
                              <table className="w-full min-w-[480px] text-left text-xs">
                                <thead className="border-b border-[#D4CCBC] bg-[#FCF9F4] dark:border-[#2C3038] dark:bg-[#141415]">
                                  <tr className="text-xs font-medium text-[#52645F] dark:text-[#A1A1A6]">
                                    <th className="px-4 py-2">Column</th>
                                    <th className="px-4 py-2">Data type</th>
                                    <th className="px-4 py-2">Constraints</th>
                                  </tr>
                                </thead>
                                <tbody className="divide-y divide-[#F6F2EA] dark:divide-[#262628]">
                                  {Object.entries(detailTable.columns).map(([colName, col]) => {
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
                                          <code className="rounded bg-[#F4F6F5] px-2 py-0.5 font-mono text-[11px] text-[#3B4D48] dark:bg-[#232325] dark:text-[#C5C9D0]">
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
                              <div className="mt-3 rounded-lg border border-[#D4CCBC] bg-white p-3 dark:border-[#2C3038] dark:bg-[#19191B]">
                                <div className="mb-1.5 text-xs font-medium text-[#52645F] dark:text-[#A1A1A6]">
                                  Verified foreign-key relationships ({tableRels.length})
                                </div>
                                <div className="space-y-1">
                                  {tableRels.map((rel, idx) => (
                                    <div
                                      key={idx}
                                      className="flex items-center gap-2 font-mono text-xs text-[#3B4D48] dark:text-[#C5C9D0]"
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
                      }}
                    />
                    </div>
                  </div>
                </div>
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
