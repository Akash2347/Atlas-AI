import { memo } from 'react';
import { AlertTriangle, CheckCircle2, Clock, Database, Layers } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import type { Message } from '../lib/api';
import DashboardCanvas from './dashboard/DashboardCanvas';
import KpiCards from './KpiCards';
import ResultView from './ResultView';

type Props = {
  message: Message;
  userInitials: string;
  onEmail: (messageId: number) => void;
};

/** A completed message (and its potentially large result table) renders only when its data changes. */
function ChatMessage({ message: msg, userInitials, onEmail }: Props) {
  if (msg.role === 'user') {
    return (
      <div className="flex items-start justify-end gap-2.5">
        <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-[#2563EB] px-4 py-2.5 text-[13.5px] leading-6 text-white shadow-xs dark:bg-[#3B82F6] sm:max-w-[74%]">
          <p className="whitespace-pre-wrap break-words">{msg.content}</p>
        </div>
        <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[#BFDBFE] bg-[#EFF6FF] text-xs font-bold text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
          {userInitials}
        </div>
      </div>
    );
  }

  const provenanceList = msg.result?.provenance ?? [];
  const isVerified = msg.result?.verification?.status?.toLowerCase() === 'verified';
  const responseSeconds =
    typeof msg.result?.performance?.response_time_ms === 'number'
      ? (msg.result.performance.response_time_ms / 1000).toFixed(2)
      : null;

  return (
    <div className="flex items-start gap-3">
      <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#2563EB] text-white shadow-xs dark:bg-[#3B82F6]">
        <Layers size={15} strokeWidth={2.3} />
      </div>

      <div className="min-w-0 flex-1 rounded-xl border border-[#E2E8F0] bg-white p-4 shadow-card dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_2px_10px_rgba(2,6,23,0.35)] sm:p-5">
        {/* Assistant Card Header */}
        <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-bold text-[#111827] dark:text-[#F1F5F9]">Atlas AI</span>
            {isVerified && (
              <span className="inline-flex items-center gap-1 rounded-full border border-[#A7F3D0] bg-[#ECFDF5] px-2 py-0.5 text-[10px] font-semibold text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]">
                <CheckCircle2 size={11} />
                Verified Query
              </span>
            )}
            {provenanceList.slice(0, 2).map((p, idx) => (
              <span
                key={`${p.source_id}-${p.table}-${idx}`}
                className="inline-flex items-center gap-1 rounded-full border border-[#E2E8F0] bg-[#F8FAFC] px-2 py-0.5 text-[10px] font-medium text-[#64748B] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#94A3B8]"
              >
                <Database size={10} className="text-[#2563EB] dark:text-[#60A5FA]" />
                {p.table}
              </span>
            ))}
          </div>
          {responseSeconds && (
            <span className="inline-flex items-center gap-1 text-[11px] text-[#94A3B8] tabular-nums dark:text-[#7C8FA6]">
              <Clock size={11} />
              {responseSeconds}s
            </span>
          )}
        </div>

        {/* Natural-Language Answer */}
        <div className="prose-chat text-[13.5px] leading-6 text-[#1E293B] dark:text-[#E2E8F0]">
          <ReactMarkdown>{msg.content}</ReactMarkdown>
        </div>

        {/* Native BI Dashboard Workspace (rendered only for explicit dashboard responses) */}
        {msg.result?.dashboard && <DashboardCanvas initialDashboard={msg.result.dashboard} />}

        {/* Dynamic KPI Summary Cards (single-row structured summary metrics only) */}
        {msg.result && !msg.result.dashboard && <KpiCards result={msg.result} />}

        {/* Limitations / Advisory Banner */}
        {!!msg.result?.limitations?.length && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-xs text-[#92400E] dark:border-[#FBBF24]/35 dark:bg-[#FBBF24]/12 dark:text-[#FDE68A]">
            <AlertTriangle size={14} className="mt-0.5 shrink-0 text-[#D97706] dark:text-[#FBBF24]" />
            <span>{msg.result.limitations.join('; ')}</span>
          </div>
        )}

        {/* Query Results Workspace (Table / Pivot / Chart / SQL) */}
        {msg.result && !msg.result.dashboard && (
          <ResultView
            result={msg.result}
            onEmail={typeof msg.id === 'number' ? () => onEmail(msg.id as number) : undefined}
          />
        )}

        {responseSeconds && (
          <p className="mt-3 text-[11px] text-[#94A3B8] dark:text-[#7C8FA6]">
            Completed in {responseSeconds} seconds
          </p>
        )}
      </div>
    </div>
  );
}

export default memo(ChatMessage);
