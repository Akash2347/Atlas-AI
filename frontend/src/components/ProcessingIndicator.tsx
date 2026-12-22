import { Layers, LoaderCircle } from 'lucide-react';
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
  onStop: _onStop,
  className,
}: Props) {
  if (mode === 'schema') {
    const { title, subtitle } = getFriendlyProcessingCopy(mode, elapsedSeconds, statusMessage);
    return (
      <div
        role="status"
        aria-live="polite"
        className={cn(
          'rounded-xl border border-[#B6C6F2] bg-white p-5 dark:border-[#454C59] dark:bg-[#1C1E22]',
          className,
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#B6C6F2] bg-[#D9E2FF] text-[#14213D] dark:border-[#454C59] dark:bg-[#262A32] dark:text-[#EEC067]">
              <LoaderCircle size={16} strokeWidth={1.5} className="animate-spin" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">{title}</h3>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{subtitle}</p>
            </div>
          </div>
        </div>

        <div
          role="progressbar"
          aria-label={title}
          className="mt-3.5 h-1.5 w-full overflow-hidden rounded-full bg-[#D9E2FF] dark:bg-[#141619]"
        >
          <div className="h-full w-2/5 rounded-full bg-[#14213D] animate-atlas-indeterminate dark:bg-[#EEC067]" />
        </div>
      </div>
    );
  }

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label="thinking..."
      data-testid="neural-wave-indicator"
      className={cn('flex items-center gap-3 py-1', className)}
    >
      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#14213D] text-white shadow-2xs dark:bg-[#EEC067] dark:text-[#0E0F11] dark:shadow-none">
        <Layers size={15} strokeWidth={2} />
      </div>

      <div className="inline-flex items-center gap-2.5 rounded-full border border-[#D4CCBC] bg-white px-3.5 py-2 shadow-2xs dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-none">
        <span className="inline-flex items-center gap-1.5" aria-hidden="true">
          <span className="neural-wave-dot" />
          <span className="neural-wave-dot" />
          <span className="neural-wave-dot" />
        </span>
        <span className="text-xs font-medium tracking-[0.01em] text-[#3E4A63] dark:text-[#C5C9D0]">
          thinking...
        </span>
      </div>
    </div>
  );
}
