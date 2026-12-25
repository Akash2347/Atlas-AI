import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Database, FileSpreadsheet, Plus } from 'lucide-react';
import type { Source } from '../lib/api';
import { cn } from '../lib/utils';

export function formatDatasourceKind(kind: string): string {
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

export function isFileDatasource(src: Source | null | undefined): boolean {
  if (!src) return false;
  return (
    src.category === 'file' ||
    src.kind === 'file' ||
    src.kind === 'excel' ||
    src.kind === 'csv'
  );
}

type DatasourcePillSelectProps = {
  sources: Source[];
  value: string;
  onChange: (sourceId: string) => void;
  id?: string;
  testId?: string;
  ariaLabel?: string;
  title?: string;
  emptyLabel?: string;
  placement?: 'bottom-right' | 'bottom-left' | 'top-left';
  size?: 'sm' | 'md';
  showKindInTrigger?: boolean;
  onOpenChange?: (open: boolean) => void;
  onNavigateSources?: () => void;
  className?: string;
};

export default function DatasourcePillSelect({
  sources,
  value,
  onChange,
  id,
  testId,
  ariaLabel = 'Select data source',
  title = 'Select data source',
  emptyLabel = 'No connected sources',
  placement = 'bottom-right',
  size = 'md',
  showKindInTrigger = false,
  onOpenChange,
  onNavigateSources,
  className,
}: DatasourcePillSelectProps) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const selectedSource = sources.find(s => s.id === value) ?? sources[0] ?? null;
  const selectedIsFile = isFileDatasource(selectedSource);

  const setMenuOpen = (next: boolean) => {
    setOpen(next);
    onOpenChange?.(next);
  };

  useEffect(() => {
    if (!open) return;
    const handleOutside = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
    };
  }, [open]);

  const handleTriggerKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (sources.length === 0) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) {
        setMenuOpen(true);
        return;
      }
      const currentIdx = Math.max(
        0,
        sources.findIndex(s => s.id === selectedSource?.id),
      );
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      const nextIdx = (currentIdx + delta + sources.length) % sources.length;
      onChange(sources[nextIdx].id);
    }
  };

  const triggerText = selectedSource
    ? showKindInTrigger
      ? `${selectedSource.label} — ${formatDatasourceKind(selectedSource.kind)}`
      : selectedSource.label
    : emptyLabel;

  const menuPositionClass =
    placement === 'top-left'
      ? 'bottom-[calc(100%+8px)] left-0'
      : placement === 'bottom-left'
        ? 'top-[calc(100%+8px)] left-0'
        : 'top-[calc(100%+8px)] right-0';

  const transformOrigin =
    placement === 'top-left'
      ? 'bottom left'
      : placement === 'bottom-left'
        ? 'top left'
        : 'top right';

  return (
    <div ref={containerRef} className={cn('relative inline-flex max-w-full', className)}>
      <button
        id={id}
        type="button"
        data-testid={testId}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        title={title}
        onClick={() => setMenuOpen(!open)}
        onKeyDown={handleTriggerKeyDown}
        className={cn(
          'inline-flex max-w-full items-center gap-2 rounded-full border bg-[#191A1D] text-xs font-medium text-[#F5F2EB] transition-all duration-200 ease-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50',
          size === 'sm' ? 'h-7 max-w-[220px] px-3' : 'h-8 min-w-[168px] max-w-[260px] px-3.5',
          open
            ? 'border-[#4D525E] bg-[#202226] shadow-[0_4px_14px_rgba(0,0,0,0.24)]'
            : 'border-[#2F3238] hover:border-[#454A54] hover:bg-[#202226]',
        )}
      >
        {selectedIsFile ? (
          <FileSpreadsheet
            size={size === 'sm' ? 13 : 14}
            strokeWidth={1.65}
            className="shrink-0 text-[#D8B45C]"
          />
        ) : (
          <Database
            size={size === 'sm' ? 13 : 14}
            strokeWidth={1.65}
            className={cn(
              'shrink-0',
              sources.length > 0 ? 'text-[#D8B45C]' : 'text-[#8B8E95]',
            )}
          />
        )}
        <span className="min-w-0 flex-1 truncate text-center">{triggerText}</span>
        <ChevronDown
          size={size === 'sm' ? 12 : 13}
          strokeWidth={1.7}
          className={cn(
            'shrink-0 text-[#9DA3AE] transition-transform duration-200 ease-out',
            open && 'rotate-180 text-[#E6E8EC]',
          )}
        />
      </button>

      <div
        role="listbox"
        aria-label={ariaLabel}
        data-open={open ? 'true' : 'false'}
        style={{ transformOrigin }}
        className={cn(
          'origin-menu absolute z-50 flex min-w-[210px] max-w-[290px] flex-col gap-1.5 bg-transparent p-0',
          menuPositionClass,
        )}
      >
        {sources.length === 0 ? (
          <div className="flex items-center justify-center rounded-full border border-[#34363C] bg-[#191A1D] px-3.5 py-1.5 text-xs text-[#A1A5AE] shadow-[0_4px_12px_rgba(0,0,0,0.25)]">
            {emptyLabel}
          </div>
        ) : (
          sources.map(src => {
            const isFile = isFileDatasource(src);
            const isSelected = selectedSource?.id === src.id;
            const kindLabel = formatDatasourceKind(src.kind);
            return (
              <button
                key={src.id}
                type="button"
                role="option"
                aria-selected={isSelected}
                onClick={() => {
                  onChange(src.id);
                  setMenuOpen(false);
                }}
                className={cn(
                  'flex w-full items-center gap-2 rounded-full border px-3.5 py-1.5 text-left text-xs transition-all duration-200 ease-out will-change-transform focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50',
                  'hover:-translate-y-[2.5px] hover:border-[#4D525E] hover:bg-[#23252A] hover:shadow-[0_6px_16px_rgba(0,0,0,0.3)]',
                  isSelected
                    ? 'border-[#4D525E] bg-[#23252A] text-[#FAF6ED] shadow-[0_4px_12px_rgba(0,0,0,0.25)]'
                    : 'border-[#2E3137] bg-[#191A1D] text-[#E6E2D8] shadow-[0_3px_10px_rgba(0,0,0,0.2)]',
                )}
              >
                {isFile ? (
                  <FileSpreadsheet
                    size={13}
                    strokeWidth={1.6}
                    className={cn(
                      'shrink-0',
                      isSelected ? 'text-[#E3BE66]' : 'text-[#A8A39A]',
                    )}
                  />
                ) : (
                  <Database
                    size={13}
                    strokeWidth={1.6}
                    className={cn(
                      'shrink-0',
                      isSelected ? 'text-[#E3BE66]' : 'text-[#A8A39A]',
                    )}
                  />
                )}
                <span className="min-w-0 flex-1 truncate font-medium">
                  {`${src.label} — ${kindLabel}`}
                </span>
                {isSelected && (
                  <Check size={13} strokeWidth={1.9} className="shrink-0 text-[#E3BE66]" />
                )}
              </button>
            );
          })
        )}

        {onNavigateSources && (
          <button
            type="button"
            onClick={() => {
              setMenuOpen(false);
              onNavigateSources();
            }}
            className="flex w-full items-center justify-center gap-1.5 rounded-full border border-[#2F3238] bg-[#191A1D] px-3.5 py-1.5 text-xs font-medium text-[#E3BE66] shadow-[0_3px_10px_rgba(0,0,0,0.2)] transition-all duration-200 ease-out hover:-translate-y-[2.5px] hover:border-[#4D525E] hover:bg-[#23252A] hover:shadow-[0_6px_16px_rgba(0,0,0,0.3)]"
          >
            <Plus size={13} strokeWidth={1.8} />
            Manage data sources
          </button>
        )}
      </div>
    </div>
  );
}
