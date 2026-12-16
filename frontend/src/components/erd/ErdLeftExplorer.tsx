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
      className="flex w-[272px] shrink-0 flex-col border-r border-[#E1E8E5] bg-[#F7F9F8] dark:border-[#1B1F20] dark:bg-[#101213]"
    >
      {/* Sidebar Header */}
      <div className="flex items-center justify-between border-b border-[#E1E8E5] px-3 py-2.5 dark:border-[#1B1F20]">
        <div className="min-w-0">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#687873] dark:text-[#A3AAAD]">
            Database Explorer
          </div>
          <div className="text-[10px] text-[#687873] dark:text-[#737B7E]">
            {visibleCount}/{nodes.length} tables visible
          </div>
        </div>
        <button
          type="button"
          onClick={onCollapseSidebar}
          title="Collapse explorer"
          aria-label="Collapse database explorer"
          className="rounded-md p-1 text-[#687873] hover:bg-[#E1E8E5]/70 hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:bg-[#1B1F20] dark:hover:text-[#F2F4F5]"
        >
          <PanelLeftClose size={14} />
        </button>
      </div>

      {/* Search & Visibility Controls */}
      <div className="space-y-2 border-b border-[#E1E8E5] p-2.5 dark:border-[#1B1F20]">
        <div className="relative">
          <Search
            size={13}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#899791] dark:text-[#737B7E]"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={e => onSearchChange(e.target.value)}
            placeholder="Filter tables or columns..."
            aria-label="Filter tables or columns"
            className="w-full rounded-lg border border-[#CBD6D1] bg-white py-1.5 pl-8 pr-7 text-xs text-[#172421] placeholder:text-[#899791] focus:border-[#55BFA3] focus:outline-none dark:border-[#292F30] dark:bg-[#101213] dark:text-[#F2F4F5] dark:placeholder:text-[#737B7E]"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => onSearchChange('')}
              aria-label="Clear search"
              className="absolute right-2 top-1/2 -translate-y-1/2 text-[#899791] hover:text-[#172421] dark:hover:text-[#F2F4F5]"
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
            className="flex-1 rounded-md border border-[#CBD6D1] bg-white px-2 py-1 font-semibold text-[#3B4D48] hover:bg-[#F1F5F3] disabled:opacity-40 dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
          >
            Show All
          </button>
          <button
            type="button"
            onClick={onHideAll}
            disabled={visibleCount === 0}
            className="flex-1 rounded-md border border-[#CBD6D1] bg-white px-2 py-1 font-semibold text-[#3B4D48] hover:bg-[#F1F5F3] disabled:opacity-40 dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
          >
            Hide All
          </button>
        </div>
      </div>

      {/* Grouped Table Tree */}
      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {groupedBySource.length === 0 ? (
          <div className="px-3 py-8 text-center text-xs text-[#687873] dark:text-[#737B7E]">
            {needle ? 'No matching tables or columns.' : 'No tables discovered in this source.'}
          </div>
        ) : (
          <div className="space-y-3">
            {groupedBySource.map(group => (
              <div key={group.sourceId}>
                <div className="mb-1 flex items-center gap-1.5 px-1.5 text-[10px] font-bold uppercase tracking-wider text-[#687873] dark:text-[#737B7E]">
                  <Database size={11} className="shrink-0 text-[#55BFA3]" />
                  <span className="min-w-0 flex-1 truncate" title={group.database}>
                    {group.database}
                  </span>
                  <span className="rounded bg-[#E1E8E5] px-1.5 py-0.5 font-mono text-[9px] text-[#687873] dark:bg-[#151819] dark:text-[#A3AAAD]">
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
                              ? 'bg-[#E2F5EF] font-semibold text-[#0A8265] dark:bg-[#172724] dark:text-[#55BFA3]'
                              : isHidden
                                ? 'text-[#899791] dark:text-[#363E40]'
                                : 'text-[#172421] hover:bg-[#E1E8E5]/60 dark:text-[#C8CFD1] dark:hover:bg-[#101213]'
                          }`}
                        >
                          <button
                            type="button"
                            onClick={() => toggleExpand(node.id)}
                            aria-label={`Toggle columns for ${node.data.table}`}
                            className="shrink-0 rounded p-0.5 text-[#687873] hover:text-[#172421] dark:text-[#737B7E] dark:hover:text-[#F2F4F5]"
                          >
                            {isExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                          </button>

                          <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{
                              backgroundColor: isHidden ? '#687873' : node.data.headerTheme.headerBorder,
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
                            className="shrink-0 font-mono text-[9px] text-[#687873] dark:text-[#737B7E]"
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
                                ? 'text-[#899791] hover:text-[#55BFA3] dark:text-[#363E40] dark:hover:text-[#55BFA3]'
                                : 'text-[#899791] opacity-60 hover:text-[#172421] hover:opacity-100 group-hover:opacity-100 dark:text-[#737B7E] dark:hover:text-[#F2F4F5]'
                            }`}
                          >
                            {isHidden ? <EyeOff size={12} /> : <Eye size={12} />}
                          </button>
                        </div>

                        {isExpanded && (
                          <div className="ml-4 mt-0.5 space-y-0.5 border-l border-[#E1E8E5] pl-2 pb-1 dark:border-[#1B1F20]">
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
                                      ? 'bg-[#D1EFE5] text-[#0A8265] dark:bg-[#172724] dark:text-[#B7E4D6]'
                                      : 'text-[#687873] hover:bg-[#E1E8E5]/60 dark:text-[#A3AAAD] dark:hover:bg-[#101213] dark:hover:text-[#C8CFD1]'
                                  }`}
                                >
                                  {isPk ? (
                                    <KeyRound size={10} className="shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
                                  ) : isFk ? (
                                    <Link2 size={10} className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />
                                  ) : (
                                    <span className="h-1 w-1 shrink-0 rounded-full bg-[#687873]" />
                                  )}
                                  <span className="min-w-0 flex-1 truncate">{colName}</span>
                                  <span className="max-w-[70px] shrink-0 truncate text-[9px] text-[#899791] dark:text-[#737B7E]">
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
