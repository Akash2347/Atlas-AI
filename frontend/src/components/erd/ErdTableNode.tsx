import { memo } from 'react';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import { Calendar, ChevronDown, ChevronRight, Hash, KeyRound, Link2, Table2, ToggleLeft, Type } from 'lucide-react';
import {
  colHandleId,
  HEADER_SOURCE_HANDLE,
  HEADER_SOURCE_LEFT_HANDLE,
  HEADER_TARGET_HANDLE,
  HEADER_TARGET_RIGHT_HANDLE,
  visibleColumnsForNode,
  type ErdTableNode as ErdTableNodeType,
} from './erdGraph';

function columnTypeIcon(rawType: string) {
  const t = (rawType || '').toLowerCase();
  if (/date|time|year/.test(t)) return <Calendar size={10} className="shrink-0 text-[#A78BFA]/80" />;
  if (/int|num|dec|float|double|real|money|bit|serial/.test(t)) return <Hash size={10} className="shrink-0 text-[#34D399]/80" />;
  if (/bool/.test(t)) return <ToggleLeft size={10} className="shrink-0 text-[#F472B6]/80" />;
  return <Type size={10} className="shrink-0 text-[#64748B] dark:text-[#64748B]" />;
}

function ErdTableNodeInner({ id, data }: NodeProps<ErdTableNodeType>) {
  const visibleCols = visibleColumnsForNode(data);
  const hiddenColCount = data.collapsed ? 0 : Math.max(0, data.columnOrder.length - visibleCols.length);
  const pkSet = new Set(data.primaryKeys);
  const fkSet = new Set(data.foreignKeys);
  const titleText = data.schema === 'default' ? data.table : `${data.schema}.${data.table}`;

  return (
    <div
      data-testid={`erd-table-card-${data.table}`}
      className={`w-[276px] overflow-hidden rounded-xl border bg-white text-left transition-all duration-150 dark:bg-[#0F172A] ${
        data.selected
          ? 'border-[#38BDF8] shadow-[0_0_0_2px_rgba(56,189,248,0.35),0_10px_28px_rgba(2,6,23,0.45)]'
          : data.highlighted
            ? 'border-[#60A5FA]/80 shadow-[0_0_0_1px_rgba(96,165,250,0.4),0_8px_20px_rgba(2,6,23,0.35)]'
            : 'border-[#CBD5E1] shadow-[0_4px_14px_rgba(15,23,42,0.12)] hover:border-[#94A3B8] dark:border-[#24324B] dark:shadow-[0_6px_20px_rgba(2,6,23,0.45)] dark:hover:border-[#3B5278]'
      } ${data.dimmed ? 'opacity-20' : 'opacity-100'}`}
    >
      {/* Card Header with distinctive restrained ERD band */}
      <div
        className="relative flex items-center gap-2 px-3 py-2 text-white"
        style={{
          backgroundColor: data.headerTheme.headerBg,
          borderBottom: `1px solid ${data.headerTheme.headerBorder}66`,
        }}
      >
        <Handle
          type="target"
          position={Position.Left}
          id={HEADER_TARGET_HANDLE}
          className="!h-2 !w-2 !border-0 !bg-white/75 !opacity-0 hover:!opacity-100"
        />
        <Handle
          type="source"
          position={Position.Left}
          id={HEADER_SOURCE_LEFT_HANDLE}
          className="pointer-events-none !h-2 !w-2 !border-0 !opacity-0"
        />
        <Table2 size={13} className="shrink-0 text-white/90" />
        <span
          className="min-w-0 flex-1 truncate font-mono text-[12px] font-bold tracking-tight text-white"
          title={titleText}
        >
          {titleText}
        </span>
        {data.showSourceBadge && (
          <span
            className="max-w-[78px] truncate rounded bg-black/25 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-white/90"
            title={data.database}
          >
            {data.database}
          </span>
        )}
        <button
          type="button"
          className="nodrag rounded p-0.5 text-white/80 transition-colors hover:bg-black/20 hover:text-white"
          title={data.collapsed ? 'Expand columns' : 'Collapse columns'}
          aria-label={data.collapsed ? `Expand ${data.table}` : `Collapse ${data.table}`}
          onClick={e => {
            e.stopPropagation();
            data.onToggleCollapse?.(id);
          }}
        >
          {data.collapsed ? <ChevronRight size={13} /> : <ChevronDown size={13} />}
        </button>
        <Handle
          type="source"
          position={Position.Right}
          id={HEADER_SOURCE_HANDLE}
          className="!h-2 !w-2 !border-0 !bg-white/75 !opacity-0 hover:!opacity-100"
        />
        <Handle
          type="target"
          position={Position.Right}
          id={HEADER_TARGET_RIGHT_HANDLE}
          className="pointer-events-none !h-2 !w-2 !border-0 !opacity-0"
        />
      </div>

      {/* Column Rows with column-level connection handles */}
      {!data.collapsed && (
        <div className="divide-y divide-[#F1F5F9] py-0.5 dark:divide-[#1E293B]">
          {visibleCols.map(colName => {
            const col = data.columns[colName];
            const isPk = pkSet.has(colName);
            const isFk = fkSet.has(colName);
            const isColHighlighted = data.highlightedColumn === colName;
            return (
              <div
                key={colName}
                onClick={e => {
                  e.stopPropagation();
                  data.onSelectColumn?.(id, colName);
                }}
                className={`nodrag group relative flex h-[26px] cursor-pointer items-center gap-1.5 px-3 font-mono text-[11px] transition-colors ${
                  isColHighlighted
                    ? 'bg-[#EFF6FF] text-[#1D4ED8] dark:bg-[#1E3A5F]/70 dark:text-[#BAE6FD]'
                    : 'text-[#1E293B] hover:bg-[#F8FAFC] dark:text-[#E2E8F0] dark:hover:bg-[#16223A]'
                }`}
              >
                <Handle
                  type="target"
                  position={Position.Left}
                  id={colHandleId(colName, 'tgt')}
                  className={`!h-2 !w-2 !border !border-[#0F172A] transition-opacity ${
                    isPk || isFk
                      ? '!bg-[#38BDF8] !opacity-90'
                      : '!bg-[#64748B] !opacity-0 group-hover:!opacity-70'
                  }`}
                />
                <Handle
                  type="source"
                  position={Position.Left}
                  id={colHandleId(colName, 'src', 'left')}
                  className="pointer-events-none !h-2 !w-2 !border-0 !opacity-0"
                />
                <span className="flex w-4 shrink-0 items-center justify-center">
                  {isPk ? (
                    <KeyRound size={11} className="text-[#D97706] dark:text-[#FBBF24]" aria-label="Primary key" />
                  ) : isFk ? (
                    <Link2 size={11} className="text-[#0284C7] dark:text-[#38BDF8]" aria-label="Foreign key" />
                  ) : (
                    columnTypeIcon(col?.type || '')
                  )}
                </span>
                <span
                  className={`min-w-0 flex-1 truncate ${isPk ? 'font-semibold' : 'font-normal'}`}
                  title={`${colName}${isPk ? ' (PK)' : ''}${isFk ? ' (FK)' : ''}${col?.nullable === false ? ' NOT NULL' : ''}`}
                >
                  {colName}
                </span>
                {isPk && isFk && (
                  <Link2 size={10} className="shrink-0 text-[#0284C7] dark:text-[#38BDF8]" aria-label="Foreign key" />
                )}
                <span
                  className="ml-2 max-w-[92px] shrink-0 truncate text-right text-[10px] text-[#64748B] dark:text-[#7E92B1]"
                  title={col?.type}
                >
                  {col?.type || 'unknown'}
                </span>
                <Handle
                  type="source"
                  position={Position.Right}
                  id={colHandleId(colName, 'src')}
                  className={`!h-2 !w-2 !border !border-[#0F172A] transition-opacity ${
                    isPk || isFk
                      ? '!bg-[#38BDF8] !opacity-90'
                      : '!bg-[#64748B] !opacity-0 group-hover:!opacity-70'
                  }`}
                />
                <Handle
                  type="target"
                  position={Position.Right}
                  id={colHandleId(colName, 'tgt', 'right')}
                  className="pointer-events-none !h-2 !w-2 !border-0 !opacity-0"
                />
              </div>
            );
          })}

          {hiddenColCount > 0 && (
            <div className="px-3 py-1.5 text-[10px] font-medium text-[#64748B] dark:text-[#7E92B1]">
              +{hiddenColCount} more {hiddenColCount === 1 ? 'column' : 'columns'} · select to inspect all
            </div>
          )}
        </div>
      )}

      {/* Compact Footer (displays only real discovered metadata) */}
      <div className="flex items-center justify-between gap-2 border-t border-[#E2E8F0] bg-[#F8FAFC] px-3 py-1.5 text-[10px] font-medium text-[#64748B] dark:border-[#1E293B] dark:bg-[#0B1220] dark:text-[#8BA0BD]">
        <span>
          {data.columnOrder.length} {data.columnOrder.length === 1 ? 'col' : 'cols'}
        </span>
        <div className="flex items-center gap-2">
          {data.foreignKeys.length > 0 && (
            <span className="inline-flex items-center gap-1 text-[#0284C7] dark:text-[#38BDF8]">
              <Link2 size={10} />
              {data.foreignKeys.length} FK
            </span>
          )}
          {data.uniqueConstraintCount > 0 && (
            <span className="text-[#64748B] dark:text-[#94A3B8]">
              {data.uniqueConstraintCount} UQ
            </span>
          )}
          {data.relationshipCount > 0 && (
            <span className="text-[#475569] dark:text-[#94A3B8]">
              {data.relationshipCount} {data.relationshipCount === 1 ? 'rel' : 'rels'}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

export const ErdTableNode = memo(ErdTableNodeInner);
export default ErdTableNode;
