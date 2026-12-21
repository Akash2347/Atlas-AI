import { useEffect } from 'react';
import { AlertTriangle, LoaderCircle, Trash2, X } from 'lucide-react';

type Props = {
  dashboardTitle: string;
  deleting: boolean;
  error: string | null;
  onConfirm: () => void;
  onCancel: () => void;
};

export default function DeleteDashboardModal({
  dashboardTitle,
  deleting,
  error,
  onConfirm,
  onCancel,
}: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !deleting) onCancel();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [deleting, onCancel]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="delete-dashboard-title"
      data-testid="delete-dashboard-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
      onClick={e => {
        if (e.target === e.currentTarget && !deleting) onCancel();
      }}
    >
      <div className="w-full max-w-md rounded-xl border border-[#D4CCBC] bg-white p-5 shadow-xl dark:border-[#293961] dark:bg-[#18264A]">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] text-[#B43C3C] dark:border-[#5E2A2A] dark:bg-[#2A1617] dark:text-[#F09A9A]">
              <AlertTriangle size={17} strokeWidth={1.75} aria-hidden="true" />
            </span>
            <div>
              <h3
                id="delete-dashboard-title"
                className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]"
              >
                Delete dashboard permanently?
              </h3>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                This action cannot be undone.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={deleting}
            onClick={onCancel}
            aria-label="Close delete confirmation"
            className="rounded-md p-1 text-[#3E4A63] transition-colors hover:bg-[#F6F2EA] hover:text-[#14213D] disabled:opacity-50 dark:text-[#C7CEDE] dark:hover:bg-[#20315C] dark:hover:text-[#FAF7F2]"
          >
            <X size={15} />
          </button>
        </div>

        <div className="mt-4 rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] px-3 py-2.5 text-xs text-[#14213D] dark:border-[#293961] dark:bg-[#0F1833] dark:text-[#FAF7F2]">
          <span className="text-[#3E4A63] dark:text-[#C7CEDE]">Dashboard: </span>
          <strong className="font-semibold" data-testid="delete-dashboard-modal-name">
            {dashboardTitle}
          </strong>
        </div>

        <p className="mt-3 text-xs leading-5 text-[#3E4A63] dark:text-[#C7CEDE]">
          All widgets, saved versions, filter caches, and sharing permissions for this dashboard will be permanently removed.
          Your connected data sources, chat history, and query history will not be affected.
        </p>

        {error && (
          <div
            role="alert"
            data-testid="delete-dashboard-error"
            className="mt-3 rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] px-3 py-2 text-xs text-[#B43C3C] dark:border-[#5E2A2A] dark:bg-[#2A1617] dark:text-[#F09A9A]"
          >
            {error}
          </div>
        )}

        <div className="mt-5 flex items-center justify-end gap-2">
          <button
            type="button"
            disabled={deleting}
            data-testid="delete-dashboard-cancel"
            onClick={onCancel}
            className="rounded-lg border border-[#D4CCBC] bg-white px-3 py-1.5 text-xs font-medium text-[#14213D] transition-colors hover:bg-[#F6F2EA] disabled:opacity-50 dark:border-[#293961] dark:bg-[#20315C] dark:text-[#FAF7F2] dark:hover:bg-[#252A2C]"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={deleting}
            data-testid="delete-dashboard-confirm"
            onClick={onConfirm}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#C45151] px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-[#A93E3E] disabled:opacity-60 dark:bg-[#B84545] dark:hover:bg-[#C95454]"
          >
            {deleting ? (
              <>
                <LoaderCircle size={13} className="animate-spin" />
                Deleting…
              </>
            ) : (
              <>
                <Trash2 size={13} />
                Delete dashboard
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  );
}
