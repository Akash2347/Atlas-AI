import { memo, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Database,
  Focus,
  Info,
  KeyRound,
  Link2,
  PanelRightClose,
  Search,
  Table2,
} from 'lucide-react';
import type { ErdRelationshipEdge, ErdTableNode } from './erdGraph';

type Props = {
  selectedTable: ErdTableNode | null;
  selectedEdge: ErdRelationshipEdge | null;
  allNodes: ErdTableNode[];
  allEdges: ErdRelationshipEdge[];
  visibleNodeCount: number;
  componentCount: number;
  isolatedCount: number;
  highlightedColumn: string | null;
  onSelectTable: (tableId: string) => void;
  onSelectEdge: (edgeId: string) => void;
  onSelectColumn: (tableId: string, column: string) => void;
  onFocusTable: (tableId: string) => void;
  onClose: () => void;
};

function ErdRightInspectorInner({
  selectedTable,
  selectedEdge,
  allNodes,
  allEdges,
  visibleNodeCount,
  componentCount,
  isolatedCount,
  highlightedColumn,
  onSelectTable,
  onSelectEdge,
  onSelectColumn,
  onFocusTable,
  onClose,
}: Props) {
  const [colFilter, setColFilter] = useState('');

  const tableRelationships = useMemo(() => {
    if (!selectedTable) return { outgoing: [] as ErdRelationshipEdge[], incoming: [] as ErdRelationshipEdge[] };
    return {
      outgoing: allEdges.filter(e => e.source === selectedTable.id),
      incoming: allEdges.filter(e => e.target === selectedTable.id),
    };
  }, [selectedTable, allEdges]);

  const totalColumns = useMemo(
    () => allNodes.reduce((sum, n) => sum + n.data.columnOrder.length, 0),
    [allNodes],
  );

  return (
    <aside
      data-testid="erd-right-inspector"
      className="flex w-[320px] shrink-0 flex-col border-l border-[#D4CCBC] bg-[#FCF9F4] dark:border-[#24272D] dark:bg-[#141619]"
    >
      {/* Inspector Header */}
      <div className="flex items-center justify-between border-b border-[#D4CCBC] px-3.5 py-2.5 dark:border-[#24272D]">
        <div className="min-w-0">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#3E4A63] dark:text-[#C5C9D0]">
            {selectedTable ? 'Table Inspector' : selectedEdge ? 'Relationship Inspector' : 'Schema Inspector'}
          </div>
          <div className="truncate text-[10px] text-[#3E4A63] dark:text-[#737B7E]">
            {selectedTable
              ? selectedTable.data.database
              : selectedEdge
                ? selectedEdge.data?.database
                : 'Select a table or relationship'}
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          title="Collapse inspector"
          aria-label="Collapse inspector"
          className="rounded-md p-1 text-[#3E4A63] hover:bg-[#D4CCBC]/70 hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#24272D] dark:hover:text-[#FAF7F2]"
        >
          <PanelRightClose size={14} />
        </button>
      </div>

      {/* Inspector Body */}
      <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
        {selectedTable ? (
          <div className="space-y-4">
            {/* Table Identity Header */}
            <div className="rounded-xl border border-[#D4CCBC] bg-white p-3 dark:border-[#24272D] dark:bg-[#141619]">
              <div className="flex items-start justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <span
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-white"
                    style={{ backgroundColor: selectedTable.data.headerTheme.headerBg }}
                  >
                    <Table2 size={14} />
                  </span>
                  <div className="min-w-0">
                    <h3
                      className="truncate font-mono text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]"
                      title={selectedTable.data.fullTableName}
                    >
                      {selectedTable.data.schema === 'default'
                        ? selectedTable.data.table
                        : `${selectedTable.data.schema}.${selectedTable.data.table}`}
                    </h3>
                    <div className="mt-0.5 flex items-center gap-1.5 text-[10px] text-[#3E4A63] dark:text-[#C5C9D0]">
                      <Database size={10} />
                      <span className="truncate">{selectedTable.data.database}</span>
                      <span>·</span>
                      <span className="uppercase">{selectedTable.data.dialect}</span>
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => onFocusTable(selectedTable.id)}
                  title="Focus this table and its connected neighbors"
                  className="inline-flex shrink-0 items-center gap-1 rounded-md border border-[#B6C6F2] bg-[#D9E2FF] px-2 py-1 text-[10px] font-semibold text-[#14213D] hover:bg-[#C7D4FA] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067] dark:hover:bg-[#EEC067]/25"
                >
                  <Focus size={11} />
                  Focus
                </button>
              </div>

              {selectedTable.data.description ? (
                <p className="mt-2.5 border-t border-[#F6F2EA] pt-2 text-[11px] leading-4 text-[#3E4A63] dark:border-[#24272D] dark:text-[#C5C9D0]">
                  {selectedTable.data.description}
                </p>
              ) : (
                <p className="mt-2.5 border-t border-[#F6F2EA] pt-2 text-[11px] italic text-[#6E778C] dark:border-[#24272D] dark:text-[#737B7E]">
                  No table description available.
                </p>
              )}
            </div>

            {/* Key Metrics Grid */}
            <div className="grid grid-cols-2 gap-2">
              {[
                { label: 'Columns', value: selectedTable.data.columnOrder.length },
                { label: 'Primary Keys', value: selectedTable.data.primaryKeys.length },
                { label: 'Foreign Keys', value: selectedTable.data.foreignKeys.length },
                { label: 'Relationships', value: tableRelationships.outgoing.length + tableRelationships.incoming.length },
              ].map(stat => (
                <div
                  key={stat.label}
                  className="rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-2 dark:border-[#24272D] dark:bg-[#141619]"
                >
                  <div className="text-[10px] font-medium text-[#3E4A63] dark:text-[#737B7E]">{stat.label}</div>
                  <div className="mt-0.5 font-mono text-sm font-bold text-[#14213D] dark:text-[#FAF7F2]">
                    {stat.value}
                  </div>
                </div>
              ))}
            </div>

            {/* Primary & Foreign Keys Summary */}
            {(selectedTable.data.primaryKeys.length > 0 || selectedTable.data.foreignKeys.length > 0) && (
              <div className="space-y-2 rounded-xl border border-[#D4CCBC] bg-white p-3 dark:border-[#24272D] dark:bg-[#141619]">
                {selectedTable.data.primaryKeys.length > 0 && (
                  <div>
                    <div className="mb-1 flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider text-[#A97928] dark:text-[#D6A85C]">
                      <KeyRound size={10} /> Primary Key
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {selectedTable.data.primaryKeys.map(pk => (
                        <span
                          key={pk}
                          className="rounded border border-[#EAD5A7] bg-[#FDF6E7] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[#A97928] dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/15 dark:text-[#D6A85C]"
                        >
                          {pk}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {selectedTable.data.foreignKeys.length > 0 && (
                  <div>
                    <div className="mb-1 flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider text-[#14213D] dark:text-[#EEC067]">
                      <Link2 size={10} /> Foreign Keys
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {selectedTable.data.foreignKeys.map(fk => (
                        <span
                          key={fk}
                          className="rounded border border-[#B6C6F2] bg-[#D9E2FF] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[#14213D] dark:border-[#EEC067]/30 dark:bg-[#EEC067]/15 dark:text-[#EEC067]"
                        >
                          {fk}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Complete Column List */}
            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <span className="text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                  Columns ({selectedTable.data.columnOrder.length})
                </span>
              </div>
              {selectedTable.data.columnOrder.length > 8 && (
                <div className="relative mb-2">
                  <Search size={12} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#6E778C]" />
                  <input
                    type="text"
                    value={colFilter}
                    onChange={e => setColFilter(e.target.value)}
                    placeholder="Filter columns..."
                    className="w-full rounded-md border border-[#B8AF9D] bg-white py-1 pl-7 pr-2 text-[11px] text-[#14213D] focus:border-[#EEC067] focus:outline-none dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#FAF7F2]"
                  />
                </div>
              )}
              <div className="max-h-64 divide-y divide-[#F6F2EA] overflow-y-auto rounded-xl border border-[#D4CCBC] bg-white dark:divide-[#24272D] dark:border-[#24272D] dark:bg-[#141619]">
                {selectedTable.data.columnOrder
                  .filter(c => !colFilter.trim() || c.toLowerCase().includes(colFilter.trim().toLowerCase()))
                  .map(colName => {
                    const col = selectedTable.data.columns[colName];
                    const isPk = selectedTable.data.primaryKeys.includes(colName);
                    const isFk = selectedTable.data.foreignKeys.includes(colName);
                    return (
                      <button
                        key={colName}
                        type="button"
                        onClick={() => onSelectColumn(selectedTable.id, colName)}
                        className={`flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left font-mono text-[11px] transition-colors ${
                          highlightedColumn === colName
                            ? 'bg-[#D9E2FF] dark:bg-[#172724]/70'
                            : 'hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]'
                        }`}
                      >
                        <span className="min-w-0 flex-1 truncate font-medium text-[#14213D] dark:text-[#C5C9D0]">
                          {colName}
                        </span>
                        {isPk && (
                          <span className="rounded bg-[#FDF6E7] px-1 text-[9px] font-bold text-[#A97928] dark:bg-[#D6A85C]/20 dark:text-[#D6A85C]">
                            PK
                          </span>
                        )}
                        {isFk && (
                          <span className="rounded bg-[#C7D4FA] px-1 text-[9px] font-bold text-[#14213D] dark:bg-[#EEC067]/20 dark:text-[#EEC067]">
                            FK
                          </span>
                        )}
                        {col?.nullable === false && (
                          <span className="text-[9px] text-[#3E4A63] dark:text-[#737B7E]" title="NOT NULL">
                            NN
                          </span>
                        )}
                        <span className="max-w-[84px] shrink-0 truncate text-right text-[10px] text-[#3E4A63] dark:text-[#737B7E]">
                          {col?.type}
                        </span>
                      </button>
                    );
                  })}
              </div>
            </div>

            {/* Connected Relationships */}
            <div>
              <div className="mb-1.5 text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                Relationships ({tableRelationships.outgoing.length + tableRelationships.incoming.length})
              </div>
              {tableRelationships.outgoing.length + tableRelationships.incoming.length === 0 ? (
                <div className="rounded-lg border border-dashed border-[#B8AF9D] px-3 py-2.5 text-[11px] text-[#3E4A63] dark:border-[#2C3038] dark:text-[#737B7E]">
                  No declared relationships connect to this table.
                </div>
              ) : (
                <div className="space-y-1.5">
                  {[...tableRelationships.outgoing, ...tableRelationships.incoming].map(edge => {
                    const isOutgoing = edge.source === selectedTable.id;
                    return (
                      <button
                        key={edge.id}
                        type="button"
                        onClick={() => onSelectEdge(edge.id)}
                        className="w-full rounded-lg border border-[#D4CCBC] bg-white p-2 text-left text-[11px] transition-colors hover:border-[#EEC067] dark:border-[#24272D] dark:bg-[#141619] dark:hover:border-[#EEC067]/60"
                      >
                        <div className="flex items-center justify-between gap-1">
                          <span className="text-[9px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#737B7E]">
                            {isOutgoing ? 'References' : 'Referenced by'}
                          </span>
                          <span className="rounded bg-[#C7D4FA] px-1.5 py-0.5 font-mono text-[9px] font-bold text-[#14213D] dark:bg-[#EEC067]/15 dark:text-[#EEC067]">
                            {edge.data?.cardinality}
                          </span>
                        </div>
                        <div className="mt-1 flex items-center gap-1 truncate font-mono text-[10px] text-[#14213D] dark:text-[#C5C9D0]">
                          <span className="truncate">
                            {edge.data?.from_table}.{edge.data?.from_columns.join(', ')}
                          </span>
                          <ArrowRight size={10} className="shrink-0 text-[#EEC067]" />
                          <span className="truncate">
                            {edge.data?.to_table}.{edge.data?.to_columns.join(', ')}
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Honest Table Statistics Notice */}
            <div className="rounded-xl border border-[#D4CCBC] bg-white p-3 dark:border-[#24272D] dark:bg-[#141619]">
              <div className="mb-1 text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                Table Statistics
              </div>
              {selectedTable.data.uniqueConstraintCount > 0 && (
                <div className="mb-1.5 flex items-center justify-between text-[11px] text-[#3B4D48] dark:text-[#C5C9D0]">
                  <span>Unique Constraints</span>
                  <span className="font-mono font-semibold">{selectedTable.data.uniqueConstraintCount}</span>
                </div>
              )}
              <p className="text-[11px] leading-4 text-[#3E4A63] dark:text-[#737B7E]">
                Live row counts, index counts, and trigger statistics are unavailable in lightweight schema metadata.
              </p>
            </div>
          </div>
        ) : selectedEdge && selectedEdge.data ? (
          <div className="space-y-4">
            {/* Verification Status Badge */}
            <div
              className={`flex items-center gap-2 rounded-xl border p-3 text-xs font-semibold ${
                selectedEdge.data.verificationStatus === 'verified'
                  ? 'border-[#B6C6F2] bg-[#E6F6EF] text-[#127250] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/12 dark:text-[#55B88A]'
                  : 'border-[#EAD5A7] bg-[#FDF6E7] text-[#A97928] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#D6A85C]'
              }`}
            >
              {selectedEdge.data.verificationStatus === 'verified' ? (
                <CheckCircle2 size={15} className="shrink-0" />
              ) : (
                <AlertTriangle size={15} className="shrink-0" />
              )}
              <span>
                {selectedEdge.data.verificationStatus === 'verified'
                  ? 'Verified Foreign-Key Constraint'
                  : `Status: ${selectedEdge.data.verificationStatus}`}
              </span>
            </div>

            {/* Endpoints */}
            <div className="space-y-2.5 rounded-xl border border-[#D4CCBC] bg-white p-3 dark:border-[#24272D] dark:bg-[#141619]">
              <div>
                <div className="text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#737B7E]">
                  Source (Foreign Key)
                </div>
                <button
                  type="button"
                  onClick={() => onSelectTable(selectedEdge.source)}
                  className="mt-1 block w-full truncate text-left font-mono text-xs font-bold text-[#14213D] hover:underline dark:text-[#EEC067]"
                >
                  {selectedEdge.data.from_table}
                </button>
                <div className="mt-0.5 font-mono text-[11px] text-[#3B4D48] dark:text-[#C5C9D0]">
                  Column: {selectedEdge.data.from_columns.join(', ')}
                </div>
              </div>

              <div className="flex items-center gap-2 py-0.5 text-[#EEC067]">
                <div className="h-px flex-1 bg-[#D4CCBC] dark:bg-[#24272D]" />
                <ArrowRight size={13} />
                <div className="h-px flex-1 bg-[#D4CCBC] dark:bg-[#24272D]" />
              </div>

              <div>
                <div className="text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#737B7E]">
                  Target (Referenced Key)
                </div>
                <button
                  type="button"
                  onClick={() => onSelectTable(selectedEdge.target)}
                  className="mt-1 block w-full truncate text-left font-mono text-xs font-bold text-[#14213D] hover:underline dark:text-[#EEC067]"
                >
                  {selectedEdge.data.to_table}
                </button>
                <div className="mt-0.5 font-mono text-[11px] text-[#3B4D48] dark:text-[#C5C9D0]">
                  Column: {selectedEdge.data.to_columns.join(', ')}
                </div>
              </div>
            </div>

            {/* Metadata Details */}
            <div className="divide-y divide-[#F6F2EA] rounded-xl border border-[#D4CCBC] bg-white text-xs dark:divide-[#24272D] dark:border-[#24272D] dark:bg-[#141619]">
              {[
                { label: 'Relationship Type', value: selectedEdge.data.relationshipType },
                { label: 'Cardinality', value: selectedEdge.data.cardinality },
                { label: 'Verification', value: selectedEdge.data.verificationStatus },
                { label: 'Datasource', value: selectedEdge.data.database },
                { label: 'Dialect', value: selectedEdge.data.dialect.toUpperCase() },
              ].map(row => (
                <div key={row.label} className="flex items-center justify-between gap-2 px-3 py-2">
                  <span className="text-[11px] text-[#3E4A63] dark:text-[#737B7E]">{row.label}</span>
                  <span className="font-mono text-[11px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                    {row.value}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="rounded-xl border border-[#D4CCBC] bg-white p-3.5 dark:border-[#24272D] dark:bg-[#141619]">
              <div className="flex items-center gap-2 text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
                <Info size={14} className="text-[#EEC067]" />
                Schema Overview
              </div>
              <p className="mt-1.5 text-[11px] leading-4 text-[#3E4A63] dark:text-[#C5C9D0]">
                Click any table card to inspect its columns, keys, and relationships, or click a connector line to inspect foreign-key details.
              </p>
            </div>

            <div className="grid grid-cols-2 gap-2">
              {[
                { label: 'Visible Tables', value: `${visibleNodeCount}/${allNodes.length}` },
                { label: 'Total Columns', value: totalColumns },
                { label: 'Verified Links', value: allEdges.length },
                { label: 'Connected Groups', value: componentCount },
                { label: 'Isolated Tables', value: isolatedCount },
              ].map(item => (
                <div
                  key={item.label}
                  className="rounded-lg border border-[#D4CCBC] bg-white px-2.5 py-2 dark:border-[#24272D] dark:bg-[#141619]"
                >
                  <div className="text-[10px] text-[#3E4A63] dark:text-[#737B7E]">{item.label}</div>
                  <div className="mt-0.5 font-mono text-sm font-bold text-[#14213D] dark:text-[#FAF7F2]">
                    {item.value}
                  </div>
                </div>
              ))}
            </div>

            <div className="rounded-xl border border-[#D4CCBC] bg-white p-3 text-[11px] text-[#3E4A63] dark:border-[#24272D] dark:bg-[#141619] dark:text-[#C5C9D0]">
              <div className="mb-1.5 text-[10px] font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                Legend
              </div>
              <div className="space-y-1.5">
                <div className="flex items-center gap-2">
                  <KeyRound size={11} className="text-[#D6A85C]" />
                  <span>Primary Key column</span>
                </div>
                <div className="flex items-center gap-2">
                  <Link2 size={11} className="text-[#EEC067]" />
                  <span>Foreign Key column</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="h-0.5 w-4 bg-[#EEC067]" />
                  <span>Verified foreign-key relationship</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="h-0.5 w-4 border-t-2 border-dashed border-[#A97928]" />
                  <span>Inferred / unverified relationship</span>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}

export const ErdRightInspector = memo(ErdRightInspectorInner);
export default ErdRightInspector;
