import { useEffect, useMemo, useState } from 'react';
import { Database, FileSpreadsheet, ShieldCheck, X } from 'lucide-react';
import type { AdminEmployeeResource } from '../../lib/api';
import MinimalPillSelect from '../MinimalPillSelect';
import { Button, FieldError } from '../UI';

type Props = {
  open: boolean;
  resources: AdminEmployeeResource[];
  initialResourceId: string | null;
  saving: boolean;
  onClose: () => void;
  onSave: (payload: {
    resourceId: string;
    allowed_units: string[];
    restricted_columns: string[];
    operations: string[];
    reason: string;
  }) => Promise<void>;
};

export default function PermissionModal({
  open,
  resources,
  initialResourceId,
  saving,
  onClose,
  onSave,
}: Props) {
  const defaultResId = useMemo(() => {
    if (initialResourceId && resources.some(r => r.resource_id === initialResourceId)) {
      return initialResourceId;
    }
    return (
      resources.find(r => r.access_status === 'Revoked')?.resource_id ??
      resources[0]?.resource_id ??
      ''
    );
  }, [initialResourceId, resources]);

  const [selectedResourceId, setSelectedResourceId] = useState(defaultResId);
  const [selectedUnits, setSelectedUnits] = useState<string[]>([]);
  const [restrictedCols, setRestrictedCols] = useState<string[]>([]);
  const [operations, setOperations] = useState<string[]>([]);
  const [reason, setReason] = useState('');
  const [validationError, setValidationError] = useState<string | null>(null);

  const resource = useMemo(
    () => resources.find(r => r.resource_id === selectedResourceId) ?? null,
    [resources, selectedResourceId],
  );

  useEffect(() => {
    if (open) {
      setSelectedResourceId(defaultResId);
      setReason('');
      setValidationError(null);
    }
  }, [open, defaultResId]);

  useEffect(() => {
    if (!open || !resource) return;
    const isGranted = resource.access_status === 'Granted';
    if (resource.available_units.length > 0) {
      if (isGranted && resource.permission_scope.allowed_units.length > 0) {
        setSelectedUnits(resource.permission_scope.allowed_units);
      } else {
        setSelectedUnits(resource.available_units);
      }
    } else {
      setSelectedUnits([]);
    }
    setRestrictedCols(resource.permission_scope.restricted_columns ?? []);
    if (isGranted && resource.permission_scope.operations.length > 0) {
      setOperations(resource.permission_scope.operations);
    } else {
      setOperations(resource.supported_operations.slice(0, 2));
    }
    setValidationError(null);
  }, [open, resource]);

  const visibleColumns = useMemo(() => {
    if (!resource) return [];
    if (resource.resource_kind === 'file' && resource.file_type === 'csv') {
      return resource.available_columns;
    }
    if (selectedUnits.length > 0 && resource.columns_by_unit) {
      const seen = new Set<string>();
      const cols: string[] = [];
      for (const unit of selectedUnits) {
        for (const col of resource.columns_by_unit[unit] ?? []) {
          if (!seen.has(col)) {
            seen.add(col);
            cols.push(col);
          }
        }
      }
      if (cols.length > 0) return cols;
    }
    return resource.available_columns;
  }, [resource, selectedUnits]);

  if (!open) return null;

  const toggleItem = (list: string[], value: string, setter: (next: string[]) => void) => {
    if (list.includes(value)) {
      setter(list.filter(item => item !== value));
    } else {
      setter([...list, value]);
    }
  };

  const handleSubmit = async () => {
    if (!resource) {
      setValidationError('Please select a target resource.');
      return;
    }
    if (operations.length === 0) {
      setValidationError('Select at least one permitted operation.');
      return;
    }
    if (resource.available_units.length > 0 && selectedUnits.length === 0) {
      setValidationError(`Select at least one permitted ${resource.units_label.toLowerCase()}.`);
      return;
    }
    setValidationError(null);
    await onSave({
      resourceId: resource.resource_id,
      allowed_units: selectedUnits,
      restricted_columns: restrictedCols,
      operations,
      reason: reason.trim() || 'Administrative permission update',
    });
  };

  const isEditing = resource?.access_status === 'Granted';

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="admin-perm-modal-title"
      data-testid="permission-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#14213D]/45 p-4 backdrop-blur-[2px] dark:bg-black/70"
      onClick={e => {
        if (e.target === e.currentTarget && !saving) onClose();
      }}
    >
      <div className="flex max-h-[90vh] w-full max-w-xl flex-col overflow-hidden rounded-lg border border-[#D4CCBC] bg-white shadow-xl dark:border-[#2C3038] dark:bg-[#1C1E22]">
        <header className="flex items-start justify-between gap-4 border-b border-[#D4CCBC] px-6 py-4 dark:border-[#2C3038]">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <ShieldCheck size={18} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
              <h2
                id="admin-perm-modal-title"
                className="truncate font-display text-base font-bold text-[#14213D] dark:text-[#FAF7F2]"
              >
                {resource
                  ? `${isEditing ? 'Edit Permissions' : 'Grant Access'} — ${resource.name}`
                  : 'Configure Resource Permissions'}
              </h2>
            </div>
            <p className="mt-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
              Immediate Atlas-level enforcement. Customer database credentials remain isolated.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            aria-label="Close dialog"
            className="icon-button shrink-0"
          >
            <X size={16} />
          </button>
        </header>

        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
          <div>
            <label
              htmlFor="admin-perm-resource-select"
              className="mb-1.5 block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]"
            >
              Target Resource
            </label>
            <MinimalPillSelect
              id="admin-perm-resource-select"
              testId="perm-resource-select"
              ariaLabel="Target Resource"
              fullWidth
              size="md"
              alignText="left"
              value={selectedResourceId}
              disabled={saving}
              onChange={setSelectedResourceId}
              options={resources.map(r => ({
                value: r.resource_id,
                label: r.name,
                sublabel: r.resource_type,
                icon:
                  r.resource_kind === 'database' ? (
                    <Database size={13} />
                  ) : (
                    <FileSpreadsheet size={13} />
                  ),
              }))}
            />
          </div>

          {resource && resource.available_units.length > 0 && (
            <div>
              <div className="mb-2 flex items-center justify-between">
                <span className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Permitted {resource.units_label}
                </span>
                <button
                  type="button"
                  disabled={saving}
                  onClick={() =>
                    setSelectedUnits(
                      selectedUnits.length === resource.available_units.length
                        ? []
                        : [...resource.available_units],
                    )
                  }
                  className="text-[11px] font-semibold text-[#7B5902] hover:underline dark:text-[#EEC067]"
                >
                  {selectedUnits.length === resource.available_units.length ? 'Clear all' : 'Select all'}
                </button>
              </div>
              <div className="grid max-h-40 grid-cols-1 gap-2 overflow-y-auto sm:grid-cols-2">
                {resource.available_units.map(unit => {
                  const checked = selectedUnits.includes(unit);
                  return (
                    <label
                      key={unit}
                      className="flex cursor-pointer items-center gap-2 rounded border border-[#D4CCBC] bg-[#F6F2EA] px-2.5 py-2 text-xs text-[#14213D] transition-colors hover:border-[#B8AF9D] dark:border-[#2C3038] dark:bg-[#181A1E] dark:text-[#FAF7F2] dark:hover:border-[#3C424D]"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={saving}
                        onChange={() => toggleItem(selectedUnits, unit, setSelectedUnits)}
                        className="h-3.5 w-3.5 rounded border-[#B8AF9D] accent-[#14213D] dark:accent-[#EEC067]"
                      />
                      <span className="truncate font-mono text-[11.5px]">{unit}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          )}

          {resource && visibleColumns.length > 0 && (
            <div>
              <span className="mb-2 block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Restricted Columns (Hidden from Employee)
              </span>
              <div className="flex max-h-36 flex-wrap gap-2 overflow-y-auto">
                {visibleColumns.map(col => {
                  const checked = restrictedCols.includes(col);
                  return (
                    <label
                      key={col}
                      className="flex cursor-pointer items-center gap-1.5 rounded border border-[#D4CCBC] bg-[#F6F2EA] px-2.5 py-1.5 text-xs text-[#3E4A63] transition-colors hover:border-[#B8AF9D] dark:border-[#2C3038] dark:bg-[#181A1E] dark:text-[#C5C9D0] dark:hover:border-[#3C424D]"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={saving}
                        onChange={() => toggleItem(restrictedCols, col, setRestrictedCols)}
                        className="h-3.5 w-3.5 rounded border-[#B8AF9D] accent-[#14213D] dark:accent-[#EEC067]"
                      />
                      <span className="font-mono text-[11.5px]">{col}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          )}

          {resource && (
            <div>
              <span className="mb-2 block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Permitted Operations
              </span>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {resource.supported_operations.map(op => {
                  const checked = operations.includes(op);
                  return (
                    <label
                      key={op}
                      className="flex cursor-pointer items-center gap-2 rounded border border-[#D4CCBC] bg-[#F6F2EA] px-2.5 py-2 text-xs font-medium text-[#14213D] transition-colors hover:border-[#B8AF9D] dark:border-[#2C3038] dark:bg-[#181A1E] dark:text-[#FAF7F2] dark:hover:border-[#3C424D]"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={saving}
                        onChange={() => toggleItem(operations, op, setOperations)}
                        className="h-3.5 w-3.5 rounded border-[#B8AF9D] accent-[#14213D] dark:accent-[#EEC067]"
                      />
                      <span>{op}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          )}

          <div>
            <label
              htmlFor="admin-perm-reason-input"
              className="mb-1.5 block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]"
            >
              Reason for Administrative Change
            </label>
            <input
              id="admin-perm-reason-input"
              type="text"
              value={reason}
              disabled={saving}
              onChange={e => setReason(e.target.value)}
              placeholder="e.g., Approved analytical reporting scope"
              className="field"
            />
          </div>

          <FieldError message={validationError} />
        </div>

        <footer className="flex items-center justify-end gap-2.5 border-t border-[#D4CCBC] bg-[#F6F2EA] px-6 py-3.5 dark:border-[#2C3038] dark:bg-[#141619]">
          <Button type="button" variant="ghost" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="button" variant="primary" busy={saving} onClick={() => void handleSubmit()}>
            Save Permissions
          </Button>
        </footer>
      </div>
    </div>
  );
}
