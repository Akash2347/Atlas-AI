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
        <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-[#0D9B78] px-4 py-2.5 text-[13.5px] leading-6 text-white shadow-xs dark:border dark:border-[#292F30] dark:bg-[#1B1F20] dark:text-[#F2F4F5] sm:max-w-[74%]">
          <p className="whitespace-pre-wrap break-words">{msg.content}</p>
        </div>
        <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[#B7E4D6] bg-[#E2F5EF] text-xs font-bold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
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
      <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#0D9B78] text-white shadow-xs dark:bg-[#55BFA3] dark:text-[#0B0D0E]">
        <Layers size={15} strokeWidth={2.3} />
      </div>

      <div className="min-w-0 flex-1 rounded-xl border border-[#E1E8E5] bg-white p-4 shadow-card dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_2px_10px_rgba(0,0,0,0.35)] sm:p-5">
        {/* Assistant Card Header */}
        <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">Atlas AI</span>
            {isVerified && (
              <span className="inline-flex items-center gap-1 rounded-full border border-[#B7E4D6] bg-[#E6F6EF] px-2 py-0.5 text-[10px] font-semibold text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]">
                <CheckCircle2 size={11} />
                Verified Query
              </span>
            )}
            {provenanceList.slice(0, 2).map((p, idx) => (
              <span
                key={`${p.source_id}-${p.table}-${idx}`}
                className="inline-flex items-center gap-1 rounded-full border border-[#E1E8E5] bg-[#F7F9F8] px-2 py-0.5 text-[10px] font-medium text-[#687873] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#A3AAAD]"
              >
                <Database size={10} className="text-[#0D9B78] dark:text-[#55BFA3]" />
                {p.table}
              </span>
            ))}
          </div>
          {responseSeconds && (
            <span className="inline-flex items-center gap-1 text-[11px] text-[#899791] tabular-nums dark:text-[#737B7E]">
              <Clock size={11} />
              {responseSeconds}s
            </span>
          )}
        </div>

        {/* Natural-Language Answer */}
        <div className="prose-chat text-[13.5px] leading-6 text-[#172421] dark:text-[#C8CFD1]">
          <ReactMarkdown>{msg.content}</ReactMarkdown>
        </div>

        {/* Native BI Dashboard Workspace (rendered only for explicit dashboard responses) */}
        {msg.result?.dashboard && <DashboardCanvas initialDashboard={msg.result.dashboard} />}

        {/* Dynamic KPI Summary Cards (single-row structured summary metrics only) */}
        {msg.result && !msg.result.dashboard && <KpiCards result={msg.result} />}

        {/* Limitations / Advisory Banner */}
        {!!msg.result?.limitations?.length && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-3 py-2 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]">
            <AlertTriangle size={14} className="mt-0.5 shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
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
          <p className="mt-3 text-[11px] text-[#899791] dark:text-[#737B7E]">
            Completed in {responseSeconds} seconds
          </p>
        )}
      </div>
    </div>
  );
}

export default memo(ChatMessage);
