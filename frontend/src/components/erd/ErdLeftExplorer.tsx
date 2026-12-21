import { memo, useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Database,
  Eye,
  EyeOff,
  KeyRound,
  Link2,
  PanelLeftClose,
  Search,
  X,
} from 'lucide-react';
import type { ErdTableNode } from './erdGraph';

type Props = {
  nodes: ErdTableNode[];
  selectedTableId: string | null;
  highlightedColumn: { tableId: string; column: string } | null;
  hiddenIds: Set<string>;
  searchQuery: string;
  onSearchChange: (q: string) => void;
  onSelectTable: (tableId: string) => void;
  onSelectColumn: (tableId: string, column: string) => void;
  onToggleVisibility: (tableId: string) => void;
  onShowAll: () => void;
  onHideAll: () => void;
  onCollapseSidebar: () => void;
};

function ErdLeftExplorerInner({
  nodes,
  selectedTableId,
  highlightedColumn,
  hiddenIds,
  searchQuery,
  onSearchChange,
  onSelectTable,
  onSelectColumn,
  onToggleVisibility,
  onShowAll,
  onHideAll,
  onCollapseSidebar,
}: Props) {
  const [expandedTables, setExpandedTables] = useState<Set<string>>(() => new Set());
  const needle = searchQuery.trim().toLowerCase();

  const groupedBySource = useMemo(() => {
    const groups = new Map<string, { sourceId: string; database: string; dialect: string; items: ErdTableNode[] }>();
    for (const node of nodes) {
      const matchesTable =
        !needle ||
        node.data.table.toLowerCase().includes(needle) ||
        node.data.schema.toLowerCase().includes(needle) ||
        node.data.database.toLowerCase().includes(needle) ||
        node.data.columnOrder.some(c => c.toLowerCase().includes(needle));
      if (!matchesTable) continue;
      const entry = groups.get(node.data.sourceId) || {
        sourceId: node.data.sourceId,
        database: node.data.database,
        dialect: node.data.dialect,
        items: [],
      };
      entry.items.push(node);
      groups.set(node.data.sourceId, entry);
    }
    return [...groups.values()];
  }, [nodes, needle]);

  const hiddenCount = nodes.filter(n => hiddenIds.has(n.id)).length;
  const visibleCount = nodes.length - hiddenCount;

  const toggleExpand = (id: string) =>
    setExpandedTables(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <aside
      data-testid="erd-left-explorer"
      className="flex w-[272px] shrink-0 flex-col border-r border-[#D4CCBC] bg-[#FCF9F4] dark:border-[#20315C] dark:bg-[#0F1833]"
    >
      {/* Sidebar Header */}
      <div className="flex items-center justify-between border-b border-[#D4CCBC] px-3 py-2.5 dark:border-[#20315C]">
        <div className="min-w-0">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#3E4A63] dark:text-[#C7CEDE]">
            Database Explorer
          </div>
          <div className="text-[10px] text-[#3E4A63] dark:text-[#737B7E]">
            {visibleCount}/{nodes.length} tables visible
          </div>
        </div>
        <button
          type="button"
          onClick={onCollapseSidebar}
          title="Collapse explorer"
          aria-label="Collapse database explorer"
          className="rounded-md p-1 text-[#3E4A63] hover:bg-[#D4CCBC]/70 hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]"
        >
          <PanelLeftClose size={14} />
        </button>
      </div>

      {/* Search & Visibility Controls */}
      <div className="space-y-2 border-b border-[#D4CCBC] p-2.5 dark:border-[#20315C]">
        <div className="relative">
          <Search
            size={13}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#6E778C] dark:text-[#737B7E]"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={e => onSearchChange(e.target.value)}
            placeholder="Filter tables or columns..."
            aria-label="Filter tables or columns"
            className="w-full rounded-lg border border-[#B8AF9D] bg-white py-1.5 pl-8 pr-7 text-xs text-[#14213D] placeholder:text-[#6E778C] focus:border-[#EEC067] focus:outline-none dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#FAF7F2] dark:placeholder:text-[#737B7E]"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => onSearchChange('')}
              aria-label="Clear search"
              className="absolute right-2 top-1/2 -translate-y-1/2 text-[#6E778C] hover:text-[#14213D] dark:hover:text-[#FAF7F2]"
            >
              <X size={12} />
            </button>
          )}
        </div>
        <div className="flex items-center justify-between gap-1.5 text-[10px]">
          <button
            type="button"
            onClick={onShowAll}
            disabled={hiddenCount === 0}
            className="flex-1 rounded-md border border-[#B8AF9D] bg-white px-2 py-1 font-semibold text-[#3B4D48] hover:bg-[#F6F2EA] disabled:opacity-40 dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE] dark:hover:bg-[#20315C]"
          >
            Show All
          </button>
          <button
            type="button"
            onClick={onHideAll}
            disabled={visibleCount === 0}
            className="flex-1 rounded-md border border-[#B8AF9D] bg-white px-2 py-1 font-semibold text-[#3B4D48] hover:bg-[#F6F2EA] disabled:opacity-40 dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#C7CEDE] dark:hover:bg-[#20315C]"
          >
            Hide All
          </button>
        </div>
      </div>

      {/* Grouped Table Tree */}
      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {groupedBySource.length === 0 ? (
          <div className="px-3 py-8 text-center text-xs text-[#3E4A63] dark:text-[#737B7E]">
            {needle ? 'No matching tables or columns.' : 'No tables discovered in this source.'}
          </div>
        ) : (
          <div className="space-y-3">
            {groupedBySource.map(group => (
              <div key={group.sourceId}>
                <div className="mb-1 flex items-center gap-1.5 px-1.5 text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#737B7E]">
                  <Database size={11} className="shrink-0 text-[#EEC067]" />
                  <span className="min-w-0 flex-1 truncate" title={group.database}>
                    {group.database}
                  </span>
                  <span className="rounded bg-[#D4CCBC] px-1.5 py-0.5 font-mono text-[9px] text-[#3E4A63] dark:bg-[#18264A] dark:text-[#C7CEDE]">
                    {group.items.length}
                  </span>
                </div>

                <div className="space-y-0.5">
                  {group.items.map(node => {
                    const isHidden = hiddenIds.has(node.id);
                    const isSelected = selectedTableId === node.id;
                    const matchingCols = needle
                      ? node.data.columnOrder.filter(c => c.toLowerCase().includes(needle))
                      : [];
                    const isExpanded = expandedTables.has(node.id) || (Boolean(needle) && matchingCols.length > 0);
                    const displayCols = needle && matchingCols.length > 0 && !expandedTables.has(node.id)
                      ? matchingCols
                      : node.data.columnOrder;
                    const pkSet = new Set(node.data.primaryKeys);
                    const fkSet = new Set(node.data.foreignKeys);

                    return (
                      <div key={node.id} className="rounded-lg">
                        <div
                          className={`group flex items-center gap-1 rounded-lg px-1.5 py-1.5 text-xs transition-colors ${
                            isSelected
                              ? 'bg-[#D9E2FF] font-semibold text-[#1E3159] dark:bg-[#172724] dark:text-[#EEC067]'
                              : isHidden
                                ? 'text-[#6E778C] dark:text-[#3B4F82]'
                                : 'text-[#14213D] hover:bg-[#D4CCBC]/60 dark:text-[#C7CEDE] dark:hover:bg-[#0F1833]'
                          }`}
                        >
                          <button
                            type="button"
                            onClick={() => toggleExpand(node.id)}
                            aria-label={`Toggle columns for ${node.data.table}`}
                            className="shrink-0 rounded p-0.5 text-[#3E4A63] hover:text-[#14213D] dark:text-[#737B7E] dark:hover:text-[#FAF7F2]"
                          >
                            {isExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                          </button>

                          <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{
                              backgroundColor: isHidden ? '#3E4A63' : node.data.headerTheme.headerBorder,
                            }}
                          />

                          <button
                            type="button"
                            onClick={() => onSelectTable(node.id)}
                            className="min-w-0 flex-1 truncate text-left font-mono text-[11px]"
                            title={node.data.fullTableName}
                          >
                            {node.data.schema === 'default'
                              ? node.data.table
                              : `${node.data.schema}.${node.data.table}`}
                          </button>

                          <span
                            className="shrink-0 font-mono text-[9px] text-[#3E4A63] dark:text-[#737B7E]"
                            title={`${node.data.columnOrder.length} columns${node.data.relationshipCount ? `, ${node.data.relationshipCount} relationships` : ''}`}
                          >
                            {node.data.columnOrder.length}
                            {node.data.relationshipCount > 0 ? `·${node.data.relationshipCount}` : ''}
                          </span>

                          <button
                            type="button"
                            onClick={() => onToggleVisibility(node.id)}
                            aria-label={`${isHidden ? 'Show' : 'Hide'} ${node.data.table}`}
                            title={isHidden ? 'Show on canvas' : 'Hide from canvas'}
                            className={`shrink-0 rounded p-0.5 transition-colors ${
                              isHidden
                                ? 'text-[#6E778C] hover:text-[#EEC067] dark:text-[#3B4F82] dark:hover:text-[#EEC067]'
                                : 'text-[#6E778C] opacity-60 hover:text-[#14213D] hover:opacity-100 group-hover:opacity-100 dark:text-[#737B7E] dark:hover:text-[#FAF7F2]'
                            }`}
                          >
                            {isHidden ? <EyeOff size={12} /> : <Eye size={12} />}
                          </button>
                        </div>

                        {isExpanded && (
                          <div className="ml-4 mt-0.5 space-y-0.5 border-l border-[#D4CCBC] pl-2 pb-1 dark:border-[#20315C]">
                            {displayCols.map(colName => {
                              const col = node.data.columns[colName];
                              const isPk = pkSet.has(colName);
                              const isFk = fkSet.has(colName);
                              const isColActive =
                                highlightedColumn?.tableId === node.id &&
                                highlightedColumn?.column === colName;
                              return (
                                <button
                                  key={colName}
                                  type="button"
                                  onClick={() => onSelectColumn(node.id, colName)}
                                  className={`flex w-full items-center gap-1.5 rounded px-1.5 py-1 text-left font-mono text-[10px] transition-colors ${
                                    isColActive
                                      ? 'bg-[#C7D4FA] text-[#1E3159] dark:bg-[#172724] dark:text-[#B6C6F2]'
                                      : 'text-[#3E4A63] hover:bg-[#D4CCBC]/60 dark:text-[#C7CEDE] dark:hover:bg-[#0F1833] dark:hover:text-[#C7CEDE]'
                                  }`}
                                >
                                  {isPk ? (
                                    <KeyRound size={10} className="shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
                                  ) : isFk ? (
                                    <Link2 size={10} className="shrink-0 text-[#14213D] dark:text-[#EEC067]" />
                                  ) : (
                                    <span className="h-1 w-1 shrink-0 rounded-full bg-[#3E4A63]" />
                                  )}
                                  <span className="min-w-0 flex-1 truncate">{colName}</span>
                                  <span className="max-w-[70px] shrink-0 truncate text-[9px] text-[#6E778C] dark:text-[#737B7E]">
                                    {col?.type}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}

export const ErdLeftExplorer = memo(ErdLeftExplorerInner);
export default ErdLeftExplorer;
