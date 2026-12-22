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
  streamingText?: boolean;
  streamingTable?: boolean;
};

/** A completed message (and its potentially large result table) renders only when its data changes. */
function ChatMessage({
  message: msg,
  userInitials,
  onEmail,
  streamingText = false,
  streamingTable = false,
}: Props) {
  if (msg.role === 'user') {
    return (
      <div className="flex items-start justify-end gap-3">
        <div className="max-w-[84%] rounded-2xl border border-[#D4CCBC] border-r-2 border-r-[#14213D] bg-[#F6F2EA] px-4 py-3 text-[13.5px] leading-6 text-[#14213D] shadow-2xs dark:border-[#2C3038] dark:border-r-[#EEC067] dark:bg-[#24272D] dark:text-[#FAF7F2] dark:shadow-none sm:max-w-[74%]">
          <p className="whitespace-pre-wrap break-words">{msg.content}</p>
        </div>
        <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[#D4CCBC] bg-white text-xs font-semibold text-[#14213D] shadow-2xs dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:shadow-none">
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
      <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#14213D] text-white shadow-2xs dark:bg-[#EEC067] dark:text-[#0E0F11] dark:shadow-none">
        <Layers size={15} strokeWidth={2} />
      </div>

      <article
        data-testid={streamingText || streamingTable ? 'streaming-message' : undefined}
        className="min-w-0 flex-1 rounded-xl border border-[#D4CCBC] bg-white p-4 shadow-card dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-none sm:p-5"
      >
        {/* Assistant Response Metadata Header */}
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[#D4CCBC] pb-2.5 dark:border-[#2C3038]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">Atlas</span>
            {streamingText && (
              <span
                data-testid="streaming-indicator-dot"
                aria-hidden="true"
                className="streaming-dot"
              />
            )}
            {isVerified && (
              <span className="inline-flex items-center gap-1 rounded-md border border-[#B6C6F2] bg-[#D9E2FF] px-2 py-0.5 text-[11px] font-medium text-[#14213D] dark:border-[#55B88A]/30 dark:bg-[#55B88A]/12 dark:text-[#55B88A]">
                <CheckCircle2 size={12} strokeWidth={1.5} />
                Verified SQL
              </span>
            )}
            {provenanceList.slice(0, 3).map((p, idx) => (
              <span
                key={`${p.source_id}-${p.table}-${idx}`}
                className="inline-flex items-center gap-1 rounded-md border border-[#D4CCBC] bg-[#FCF9F4] px-2 py-0.5 font-mono text-[11px] text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]"
              >
                <Database size={11} strokeWidth={1.5} className="text-[#3E4A63] dark:text-[#C5C9D0]" />
                {p.table}
              </span>
            ))}
          </div>
          {responseSeconds && (
            <span
              className="inline-flex items-center gap-1 font-mono text-[11px] tabular-nums text-[#3E4A63] dark:text-[#C5C9D0]"
              title={`Completed in ${responseSeconds} seconds`}
            >
              <Clock size={12} strokeWidth={1.5} />
              {responseSeconds}s
            </span>
          )}
        </div>

        {/* Natural-Language Analyst Answer (rendered independently of table streaming) */}
        {msg.content && (
          <div className="prose-chat text-[13.5px] leading-6 text-[#14213D] dark:text-[#FAF7F2]">
            <ReactMarkdown>{msg.content}</ReactMarkdown>
          </div>
        )}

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

        {/* Query Results Workspace (Table / Pivot / Chart / SQL) — never rendered ahead of preceding text while streaming */}
        {msg.result && !msg.result.dashboard && (!streamingTable || Boolean(msg.content)) && (
          <ResultView
            result={msg.result}
            streaming={streamingTable}
            onEmail={typeof msg.id === 'number' ? () => onEmail(msg.id as number) : undefined}
          />
        )}
      </article>
    </div>
  );
}

export default memo(ChatMessage);
