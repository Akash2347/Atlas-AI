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
      <div className="flex items-start justify-end gap-3">
        <div className="max-w-[84%] rounded-2xl border border-[#D8E2DD] border-r-2 border-r-[#0C8A6B] bg-[#EEF3F1] px-4 py-3 text-[13.5px] leading-6 text-[#111D1A] shadow-2xs dark:border-[#292F30] dark:border-r-[#55BFA3] dark:bg-[#1B1F20] dark:text-[#F1F3F2] dark:shadow-none sm:max-w-[74%]">
          <p className="whitespace-pre-wrap break-words">{msg.content}</p>
        </div>
        <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[#D8E2DD] bg-white text-xs font-semibold text-[#111D1A] shadow-2xs dark:border-[#292F30] dark:bg-[#151819] dark:text-[#F1F3F2] dark:shadow-none">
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
      <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#0C8A6B] text-white shadow-2xs dark:bg-[#55BFA3] dark:text-[#0B0D0E] dark:shadow-none">
        <Layers size={15} strokeWidth={2} />
      </div>

      <article className="min-w-0 flex-1 rounded-xl border border-[#D8E2DD] bg-white p-4 shadow-card dark:border-[#292F30] dark:bg-[#151819] dark:shadow-none sm:p-5">
        {/* Assistant Response Metadata Header */}
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[#D8E2DD] pb-2.5 dark:border-[#292F30]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold text-[#111D1A] dark:text-[#F1F3F2]">Atlas AI</span>
            {isVerified && (
              <span className="inline-flex items-center gap-1 rounded-md border border-[#B2DDD0] bg-[#E8F5F1] px-2 py-0.5 text-[11px] font-medium text-[#0C8A6B] dark:border-[#55B88A]/30 dark:bg-[#55B88A]/12 dark:text-[#55B88A]">
                <CheckCircle2 size={12} strokeWidth={1.5} />
                Verified SQL
              </span>
            )}
            {provenanceList.slice(0, 3).map((p, idx) => (
              <span
                key={`${p.source_id}-${p.table}-${idx}`}
                className="inline-flex items-center gap-1 rounded-md border border-[#D8E2DD] bg-[#F4F7F6] px-2 py-0.5 font-mono text-[11px] text-[#485A55] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#9AA3A0]"
              >
                <Database size={11} strokeWidth={1.5} className="text-[#485A55] dark:text-[#9AA3A0]" />
                {p.table}
              </span>
            ))}
          </div>
          {responseSeconds && (
            <span
              className="inline-flex items-center gap-1 font-mono text-[11px] tabular-nums text-[#485A55] dark:text-[#9AA3A0]"
              title={`Completed in ${responseSeconds} seconds`}
            >
              <Clock size={12} strokeWidth={1.5} />
              {responseSeconds}s
            </span>
          )}
        </div>

        {/* Natural-Language Analyst Answer */}
        <div className="prose-chat text-[13.5px] leading-6 text-[#111D1A] dark:text-[#F1F3F2]">
          <ReactMarkdown>{msg.content}</ReactMarkdown>
        </div>

        {/* Native BI Dashboard Workspace (rendered only for explicit dashboard responses) */}
        {msg.result?.dashboard && <DashboardCanvas initialDashboard={msg.result.dashboard} />}

        {/* Dynamic KPI Summary Cards (single-row structured summary metrics only) */}
        {msg.result && !msg.result.dashboard && <KpiCards result={msg.result} />}

        {/* Limitations / Advisory Banner */}
        {!!msg.result?.limitations?.length && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-3 py-2 text-xs text-[#8E6420] dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]">
            <AlertTriangle size={14} strokeWidth={1.5} className="mt-0.5 shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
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
      </article>
    </div>
  );
}

export default memo(ChatMessage);
