import { useEffect, useState } from 'react';
import { ShieldAlert } from 'lucide-react';
import type { AdminEmployeeProfile, AdminEmployeeResource } from '../../lib/api';
import { Button } from '../UI';

type Props = {
  open: boolean;
  employee: AdminEmployeeProfile | null;
  resource: AdminEmployeeResource | null;
  revoking: boolean;
  onClose: () => void;
  onConfirm: (reason: string) => Promise<void>;
};

export default function RevokeModal({
  open,
  employee,
  resource,
  revoking,
  onClose,
  onConfirm,
}: Props) {
  const [reason, setReason] = useState('');

  useEffect(() => {
    if (open) {
      setReason('');
    }
  }, [open, resource?.resource_id]);

  if (!open || !employee || !resource) return null;

  const handleConfirm = async () => {
    await onConfirm(reason.trim());
  };

  return (
    <div
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="admin-revoke-title"
      data-testid="revoke-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#14213D]/45 p-4 backdrop-blur-[2px] dark:bg-black/70"
      onClick={e => {
        if (e.target === e.currentTarget && !revoking) onClose();
      }}
    >
      <div className="w-full max-w-md overflow-hidden rounded-lg border border-[#D4CCBC] bg-white shadow-xl dark:border-[#2C3038] dark:bg-[#1C1E22]">
        <header className="flex items-center gap-2.5 border-b border-[#D4CCBC] px-6 py-4 dark:border-[#2C3038]">
          <ShieldAlert size={18} className="shrink-0 text-[#BA1A1A] dark:text-[#FFB4AB]" />
          <h2
            id="admin-revoke-title"
            className="font-display text-base font-bold text-[#14213D] dark:text-[#FAF7F2]"
          >
            Revoke Resource Access?
          </h2>
        </header>

        <div className="space-y-4 px-6 py-5">
          <p className="text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
            Revoke <span className="font-semibold text-[#14213D] dark:text-[#FAF7F2]">{employee.full_name}</span>
            &apos;s access to{' '}
            <span className="font-mono font-semibold text-[#14213D] dark:text-[#FAF7F2]">{resource.name}</span>?
            Cached permissions, active exports, and dashboard refreshes will be invalidated immediately without
            deleting shared files, datasources, or schema snapshots.
          </p>

          <div>
            <label
              htmlFor="admin-revoke-reason"
              className="mb-1.5 block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]"
            >
              Reason for Revocation{' '}
              <span className="font-normal text-[#6E778C] dark:text-[#8B919E]">(Optional)</span>
            </label>
            <input
              id="admin-revoke-reason"
              type="text"
              value={reason}
              disabled={revoking}
              onChange={e => setReason(e.target.value)}
              placeholder="Optional — e.g., Project completed, least-privilege review"
              className="field"
            />
          </div>
        </div>

        <footer className="flex items-center justify-end gap-2.5 border-t border-[#D4CCBC] bg-[#F6F2EA] px-6 py-3.5 dark:border-[#2C3038] dark:bg-[#141619]">
          <Button type="button" variant="ghost" onClick={onClose} disabled={revoking}>
            Cancel
          </Button>
          <Button type="button" variant="danger" busy={revoking} onClick={() => void handleConfirm()}>
            Confirm Revocation
          </Button>
        </footer>
      </div>
    </div>
  );
}
