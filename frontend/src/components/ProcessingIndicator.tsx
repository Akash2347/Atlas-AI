import { Layers, LoaderCircle, Square } from 'lucide-react';
import { cn } from '../lib/utils';

export type ProcessingMode = 'chat' | 'schema';

type Props = {
  mode?: ProcessingMode;
  elapsedSeconds?: number;
  statusMessage?: string | null;
  onStop?: () => void;
  className?: string;
};

const FRIENDLY_DASHBOARD_STATUSES = new Set([
  'Analyzing data...',
  'Preparing dashboard...',
  'Generating visualizations...',
  'Loading dashboard...',
  'Refreshing dashboard...',
]);

/**
 * Unified, user-friendly AI processing indicator.
 * Intentionally hides internal pipeline details (SQL attempts, model names, retries,
 * repair stages, or validation internals) and uses an honest indeterminate animation.
 */
export function getFriendlyProcessingCopy(
  mode: ProcessingMode = 'chat',
  elapsedSeconds = 0,
  statusMessage?: string | null,
): { title: string; subtitle: string } {
  if (mode === 'schema') {
    return {
      title: 'Atlas AI is working',
      subtitle: 'Analyzing your data structure and preparing table metadata...',
    };
  }
  if (statusMessage && FRIENDLY_DASHBOARD_STATUSES.has(statusMessage)) {
    return {
      title: statusMessage.replace(/\.+$/, ''),
      subtitle: 'Building your interactive BI dashboard from verified data...',
    };
  }
  if (elapsedSeconds >= 8) {
    return {
      title: 'Atlas AI is working',
      subtitle: 'Processing your data. This may take a moment...',
    };
  }
  return {
    title: 'Atlas AI is analyzing your request',
    subtitle: 'Understanding your question and preparing your results...',
  };
}

export default function ProcessingIndicator({
  mode = 'chat',
  elapsedSeconds = 0,
  statusMessage,
  onStop,
  className,
}: Props) {
  const { title, subtitle } = getFriendlyProcessingCopy(mode, elapsedSeconds, statusMessage);

  if (mode === 'schema') {
    return (
      <div
        role="status"
        aria-live="polite"
        className={cn(
          'rounded-xl border border-[#B7E4D6] bg-white p-5 dark:border-[#28453E] dark:bg-[#151819]',
          className,
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#B7E4D6] bg-[#E6F5F0] text-[#0D9B78] dark:border-[#28453E] dark:bg-[#192B27] dark:text-[#55BFA3]">
              <LoaderCircle size={16} strokeWidth={1.5} className="animate-spin" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-[#172421] dark:text-[#F1F3F2]">{title}</h3>
              <p className="mt-0.5 text-xs text-[#687873] dark:text-[#9AA3A0]">{subtitle}</p>
            </div>
          </div>
        </div>

        <div
          role="progressbar"
          aria-label={title}
          className="mt-3.5 h-1.5 w-full overflow-hidden rounded-full bg-[#E6F5F0] dark:bg-[#101213]"
        >
          <div className="h-full w-2/5 rounded-full bg-[#0D9B78] animate-atlas-indeterminate dark:bg-[#55BFA3]" />
        </div>
      </div>
    );
  }

  return (
    <div role="status" aria-live="polite" className={cn('flex items-start gap-3', className)}>
      <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#0D9B78] text-white dark:bg-[#55BFA3] dark:text-[#0B0D0E]">
        <Layers size={15} strokeWidth={2} />
      </div>

      <div className="w-full max-w-xl rounded-xl border border-[#B2DDD0] bg-white p-4 shadow-card dark:border-[#28453E] dark:bg-[#151819] dark:shadow-none">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-[#111D1A] dark:text-[#F1F3F2]">
            <LoaderCircle size={15} strokeWidth={1.5} className="shrink-0 animate-spin text-[#0C8A6B] dark:text-[#55BFA3]" />
            <span>{title}</span>
          </div>

          {onStop && (
            <button
              type="button"
              onClick={onStop}
              aria-label="Stop request"
              className="inline-flex items-center gap-1 rounded-full border border-[#F1C5C5] bg-[#FDEEEE] px-2.5 py-1 text-[11px] font-medium text-[#C04444] transition-colors hover:bg-[#F9DFDF] dark:border-[#D97777]/35 dark:bg-[#D97777]/14 dark:text-[#D97777] dark:hover:bg-[#D97777]/25"
            >
              <Square size={10} fill="currentColor" />
              Stop
            </button>
          )}
        </div>

        <p className="mt-1.5 text-xs leading-5 text-[#485A55] dark:text-[#9AA3A0]">{subtitle}</p>

        <div
          role="progressbar"
          aria-label={title}
          className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-[#E8F5F1] dark:bg-[#101213]"
        >
          <div className="h-full w-2/5 rounded-full bg-[#0C8A6B] animate-atlas-indeterminate dark:bg-[#55BFA3]" />
        </div>
      </div>
    </div>
  );
}
