import { useEffect, useRef, useState } from 'react';
import { Calendar, Check, ChevronDown, Filter, LoaderCircle, RotateCcw, X } from 'lucide-react';
import type { DashboardFilter } from '../../lib/api';

type Props = {
  filters: DashboardFilter[];
  refreshing: boolean;
  onFilterChange: (
    next: DashboardFilter[],
    changedIds: string[],
    options?: { immediate?: boolean },
  ) => void;
};

export function isFilterActive(f: DashboardFilter): boolean {
  if (!f.value) return false;
  if (Array.isArray(f.value)) return f.value.length > 0;
  if (typeof f.value === 'object') return Boolean(f.value.from || f.value.to);
  return Boolean(String(f.value).trim());
}

export function isValidDateRange(val: DashboardFilter['value']): boolean {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return true;
  const from = val.from?.trim() || '';
  const to = val.to?.trim() || '';
  const iso = /^\d{4}-\d{2}-\d{2}$/;
  if (from && !iso.test(from)) return false;
  if (to && !iso.test(to)) return false;
  if (from && to && from > to) return false;
  return true;
}

function activeLabel(f: DashboardFilter): string {
  if (!f.value) return '';
  if (Array.isArray(f.value)) {
    return f.value.length <= 2 ? f.value.join(', ') : `${f.value.slice(0, 2).join(', ')} +${f.value.length - 2}`;
  }
  if (typeof f.value === 'object') {
    const from = f.value.from || '…';
    const to = f.value.to || '…';
    return `${from} → ${to}`;
  }
  return String(f.value);
}

export default function DashboardFilterBar({ filters, refreshing, onFilterChange }: Props) {
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [dateError, setDateError] = useState<string | null>(null);
  const barRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onDocClick(e: MouseEvent) {
      if (barRef.current && !barRef.current.contains(e.target as Node)) {
        setOpenMenuId(null);
      }
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') setOpenMenuId(null);
    }
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, []);

  // Show only relevant filters (date ranges, or category filters with >=2 options or an active value).
  const visibleFilters = filters.filter(
    f => f.filter_type === 'date_range' || (f.options && f.options.length >= 2) || isFilterActive(f),
  );
  if (!visibleFilters.length) return null;

  const applied = visibleFilters.filter(isFilterActive);

  function emitChange(
    id: string,
    value: DashboardFilter['value'],
    immediate: boolean,
  ) {
    const next = filters.map(f => (f.id === id ? { ...f, value } : f));
    onFilterChange(next, [id], { immediate });
  }

  function handleDateChange(f: DashboardFilter, bound: 'from' | 'to', rawVal: string) {
    const prev = (typeof f.value === 'object' && f.value !== null && !Array.isArray(f.value) ? f.value : {}) as { from?: string; to?: string };
    const nextVal = { ...prev, [bound]: rawVal || undefined };
    const normalized = !nextVal.from && !nextVal.to ? null : nextVal;
    const nextFilters = filters.map(item => (item.id === f.id ? { ...item, value: normalized } : item));
    if (!isValidDateRange(normalized)) {
      setDateError('Start date must be on or before end date.');
      // Still update input UI without triggering an invalid query.
      onFilterChange(nextFilters, [], { immediate: false });
      return;
    }
    setDateError(null);
    onFilterChange(nextFilters, [f.id], { immediate: false });
  }

  function toggleCategoryOption(f: DashboardFilter, option: string) {
    const current = Array.isArray(f.value) ? f.value : typeof f.value === 'string' && f.value ? [f.value] : [];
    const nextVals = current.includes(option) ? current.filter(v => v !== option) : [...current, option];
    const nextValue = nextVals.length === 0 ? null : nextVals.length === 1 ? nextVals[0] : nextVals;
    // Short debounce batches rapid multi-select clicks while keeping selection instant.
    emitChange(f.id, nextValue, false);
  }

  function clearOne(id: string) {
    setDateError(null);
    emitChange(id, null, true);
  }

  function resetAll() {
    setOpenMenuId(null);
    setDateError(null);
    const activeIds = filters.filter(isFilterActive).map(f => f.id);
    if (!activeIds.length) return;
    const cleared = filters.map(f => ({ ...f, value: null }));
    onFilterChange(cleared, activeIds, { immediate: true });
  }

  return (
    <div
      ref={barRef}
      data-testid="dashboard-filter-bar"
      className="flex flex-col gap-2 rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] px-3 py-2.5 text-xs dark:border-[#292F30] dark:bg-[#101213]"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 font-semibold text-[#687873] dark:text-[#A3AAAD]">
          {refreshing ? (
            <LoaderCircle size={12} className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" />
          ) : (
            <Filter size={12} />
          )}
          Filters
        </span>

        {visibleFilters.map(f => {
          if (f.filter_type === 'date_range') {
            const val = (typeof f.value === 'object' && f.value !== null && !Array.isArray(f.value) ? f.value : {}) as { from?: string; to?: string };
            return (
              <div key={f.id} className="inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-[#E1E8E5] bg-white px-2 py-1 dark:border-[#292F30] dark:bg-[#151819]">
                <Calendar size={12} className="text-[#0D9B78] dark:text-[#55BFA3]" />
                <span className="font-medium text-[#3B4D48] dark:text-[#C8CFD1]">{f.label}:</span>
                <input
                  type="date"
                  aria-label={`${f.label} start date`}
                  value={val.from ?? ''}
                  onChange={e => handleDateChange(f, 'from', e.target.value)}
                  className="rounded border border-[#E1E8E5] bg-transparent px-1 py-0.5 text-[11px] dark:border-[#363E40] dark:text-[#F2F4F5]"
                />
                <span className="text-[#899791]">to</span>
                <input
                  type="date"
                  aria-label={`${f.label} end date`}
                  value={val.to ?? ''}
                  onChange={e => handleDateChange(f, 'to', e.target.value)}
                  className="rounded border border-[#E1E8E5] bg-transparent px-1 py-0.5 text-[11px] dark:border-[#363E40] dark:text-[#F2F4F5]"
                />
              </div>
            );
          }

          const options = f.options ?? [];
          const selectedList = Array.isArray(f.value)
            ? f.value
            : typeof f.value === 'string' && f.value
              ? [f.value]
              : [];

          if (options.length >= 2) {
            const isOpen = openMenuId === f.id;
            return (
              <div key={f.id} className="relative">
                <button
                  type="button"
                  onClick={() => setOpenMenuId(isOpen ? null : f.id)}
                  aria-label={`Filter by ${f.label}`}
                  aria-expanded={isOpen}
                  className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                    selectedList.length > 0
                      ? 'border-[#B7E4D6] bg-[#E6F5F0] text-[#0A8265] dark:border-[#28453E] dark:bg-[#192B27] dark:text-[#55BFA3]'
                      : 'border-[#E1E8E5] bg-white text-[#172421] hover:border-[#CBD6D1] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#F1F3F2] dark:hover:border-[#363E40]'
                  }`}
                >
                  <span>{f.label}:</span>
                  <span className="font-semibold text-[#172421] dark:text-[#F2F4F5]">
                    {selectedList.length === 0 ? 'All' : selectedList.length === 1 ? selectedList[0] : `${selectedList.length} selected`}
                  </span>
                  <ChevronDown size={11} className="text-[#899791]" />
                </button>
                {isOpen && (
                  <div className="absolute left-0 top-full z-40 mt-1 max-h-56 min-w-[180px] max-w-[260px] overflow-y-auto rounded-lg border border-[#E1E8E5] bg-white p-1.5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_28px_rgba(0,0,0,0.55)]">
                    {options.map(opt => {
                      const checked = selectedList.includes(opt);
                      return (
                        <button
                          key={opt}
                          type="button"
                          onClick={() => toggleCategoryOption(f, opt)}
                          className="flex w-full items-center justify-between rounded px-2 py-1 text-left text-[11px] text-[#3B4D48] hover:bg-[#F1F5F3] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
                        >
                          <span className="truncate">{opt}</span>
                          {checked && <Check size={12} className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />}
                        </button>
                      );
                    })}
                    {selectedList.length > 0 && (
                      <button
                        type="button"
                        onClick={() => clearOne(f.id)}
                        className="mt-1 w-full border-t border-[#E1E8E5] pt-1 text-center text-[11px] font-medium text-[#687873] hover:text-[#172421] dark:border-[#292F30] dark:text-[#A3AAAD]"
                      >
                        Clear {f.label}
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          }

          const strVal = typeof f.value === 'string' ? f.value : '';
          return (
            <div key={f.id} className="inline-flex items-center gap-1.5 rounded-lg border border-[#E1E8E5] bg-white px-2 py-1 dark:border-[#292F30] dark:bg-[#151819]">
              <span className="font-medium text-[#3B4D48] dark:text-[#C8CFD1]">{f.label}:</span>
              <input
                type="text"
                aria-label={`Filter by ${f.label}`}
                value={strVal}
                onChange={e => emitChange(f.id, e.target.value || null, false)}
                placeholder="Any"
                className="w-24 bg-transparent text-[11px] text-[#172421] placeholder-[#899791] focus:outline-none dark:text-[#F2F4F5]"
              />
            </div>
          );
        })}

        {applied.length > 0 && (
          <button
            type="button"
            onClick={resetAll}
            title="Reset all filters"
            className="ml-auto inline-flex items-center gap-1 rounded-md border border-[#E1E8E5] bg-white px-2 py-1 text-[11px] font-medium text-[#687873] hover:bg-[#F1F5F3] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1]"
          >
            <RotateCcw size={11} />
            Reset all
          </button>
        )}
      </div>

      {dateError && (
        <div className="text-[11px] font-medium text-[#C45151] dark:text-[#D97777]">{dateError}</div>
      )}

      {/* Applied Filter Chips (update immediately) */}
      {applied.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-[#E1E8E5] pt-1.5 text-[11px] dark:border-[#292F30]">
          <span className="text-[#687873] dark:text-[#A3AAAD]">Applied:</span>
          {applied.map(f => (
            <span
              key={f.id}
              className="inline-flex items-center gap-1 rounded-full border border-[#B7E4D6] bg-[#E2F5EF] px-2 py-0.5 font-medium text-[#0A8265] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]"
            >
              <span>
                {f.label}: {activeLabel(f)}
              </span>
              <button
                type="button"
                onClick={() => clearOne(f.id)}
                title={`Remove ${f.label} filter`}
                aria-label={`Remove ${f.label} filter`}
                className="rounded-full hover:bg-[#D1EFE5] dark:hover:bg-[#55BFA3]/25"
              >
                <X size={11} />
              </button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
