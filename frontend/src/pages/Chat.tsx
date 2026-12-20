import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
  ArrowUpRight,
  BarChart3,
  Database,
  Layers,
  Plus,
  ShieldCheck,
  Table2,
  TrendingUp,
} from 'lucide-react';
import { toast } from 'sonner';
import type { EmailAccount, Message, ModelSelection, Overview, User } from '../lib/api';
import { api } from '../lib/api';
import { chatRuntime } from '../lib/chatRuntime';
import {
  DEFAULT_RECOVERY_SUGGESTIONS,
  normalizeFollowUpSuggestions,
  sanitizeErrorMessage,
} from '../lib/errorSanitizer';
import { initials } from '../lib/utils';
import { Button, ErrorNotice } from '../components/UI';
import ChatComposer from '../components/ChatComposer';
import ChatMessage from '../components/ChatMessage';
import EmailCompose from '../components/EmailCompose';
import ProcessingIndicator from '../components/ProcessingIndicator';

type Props = {
  chatId: number | null;
  user: User;
  overview: Overview | null;
  activeSourceId?: string;
  setActiveSourceId?: (id: string) => void;
  onModelChange?: (selection: ModelSelection) => Promise<void>;
  onChatCreated: (id: number) => void;
  refreshChats: () => void;
  initialPrompt?: string;
  clearPrompt: () => void;
  visible: boolean;
  onGenerationStateChange: (running: boolean) => void;
  onNavigateSources?: () => void;
};

const starters = [
  {
    Icon: Table2,
    label: 'Explore schema and tables',
    prompt: 'List the tables and columns available in my connected database.',
  },
  {
    Icon: Layers,
    label: 'Summarize data structure',
    prompt: 'Summarize the structure of my current data sources.',
  },
  {
    Icon: BarChart3,
    label: 'Key counts and totals',
    prompt: 'What are some useful counts and totals in my available data?',
  },
  {
    Icon: TrendingUp,
    label: 'Compare top records',
    prompt: 'Show a summary comparison of top records by key metrics in my connected data.',
  },
];

export default function Chat({
  chatId,
  user,
  overview,
  activeSourceId,
  setActiveSourceId,
  onModelChange,
  onChatCreated,
  refreshChats,
  initialPrompt,
  clearPrompt,
  visible,
  onGenerationStateChange,
  onNavigateSources,
}: Props) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [loadError, setLoadError] = useState('');
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [composeId, setComposeId] = useState<number | null>(null);
  const [accounts, setAccounts] = useState<EmailAccount[]>([]);
  const bottom = useRef<HTMLDivElement>(null);

  // Subscribe to the decoupled module-level query runtime so tab switches
  // or remounts never cancel or lose in-flight queries.
  const activeJob = useSyncExternalStore(chatRuntime.subscribe, chatRuntime.getSnapshot);

  useEffect(() => {
    chatRuntime.setCallbacks({
      onChatCreated,
      onRefreshChats: refreshChats,
      onGenerationStateChange,
    });
  }, [onChatCreated, refreshChats, onGenerationStateChange]);

  const jobMatchesCurrentChat = Boolean(
    activeJob &&
      (activeJob.chatId === chatId || (chatId === null && activeJob.chatId === null)),
  );
  const isJobRunningForCurrentChat = Boolean(jobMatchesCurrentChat && activeJob?.status === 'running');
  const anyJobRunning = activeJob?.status === 'running';

  useEffect(() => {
    if (!isJobRunningForCurrentChat || !activeJob) {
      setElapsedSeconds(0);
      return;
    }
    const updateElapsed = () => {
      setElapsedSeconds(Math.max(0, Math.floor((Date.now() - activeJob.startedAtMs) / 1000)));
    };
    updateElapsed();
    const timer = window.setInterval(updateElapsed, 500);
    return () => window.clearInterval(timer);
  }, [isJobRunningForCurrentChat, activeJob?.startedAtMs]);

  // Fetch persisted messages when viewing a saved chat.
  // Never aborts or cancels an active background query!
  useEffect(() => {
    let active = true;
    setLoadError('');
    if (chatId === null) {
      setMessages([]);
      return;
    }
    api
      .chat(chatId)
      .then(data => {
        if (active) setMessages(data.messages);
      })
      .catch(err => {
        if (active) setLoadError(sanitizeErrorMessage(err, 'chat'));
      });
    return () => {
      active = false;
    };
  }, [chatId]);

  // When a background job completes for the currently viewed chat, merge its
  // result into persisted messages without duplicating and clear the settled job.
  useEffect(() => {
    if (
      !activeJob ||
      !jobMatchesCurrentChat ||
      (activeJob.status !== 'completed' && activeJob.status !== 'error') ||
      !activeJob.assistantMessage
    ) {
      return;
    }
    const assistantMsg = activeJob.assistantMessage;
    const userMsg = activeJob.optimisticUserMessage;
    setMessages(prev => {
      if (prev.some(m => m.id === assistantMsg.id)) return prev;
      const hasUser = prev.some(
        m => m.id === userMsg.id || (m.role === 'user' && m.content === userMsg.content && prev[prev.length - 1]?.id === m.id),
      );
      return hasUser ? [...prev, assistantMsg] : [...prev, userMsg, assistantMsg];
    });
  }, [activeJob, jobMatchesCurrentChat]);

  const displayedMessages = useMemo(() => {
    if (!activeJob || !jobMatchesCurrentChat) return messages;
    const list = [...messages];
    const hasOptimisticUser = list.some(
      m =>
        m.id === activeJob.optimisticUserMessage.id ||
        (m.role === 'user' &&
          m.content === activeJob.optimisticUserMessage.content &&
          list[list.length - 1]?.id === m.id),
    );
    if (!hasOptimisticUser && (activeJob.status === 'running' || activeJob.status === 'stopped' || activeJob.error)) {
      list.push(activeJob.optimisticUserMessage);
    }
    if (
      activeJob.assistantMessage &&
      !list.some(m => m.id === activeJob.assistantMessage!.id)
    ) {
      if (!hasOptimisticUser && !list.some(m => m.id === activeJob.optimisticUserMessage.id)) {
        list.push(activeJob.optimisticUserMessage);
      }
      list.push(activeJob.assistantMessage);
    }
    return list;
  }, [messages, activeJob, jobMatchesCurrentChat]);

  useEffect(() => {
    if (visible) {
      bottom.current?.scrollIntoView({ behavior: isJobRunningForCurrentChat ? 'smooth' : 'instant' });
    }
  }, [displayedMessages.length, isJobRunningForCurrentChat, visible]);

  const totalSources = (overview?.connected_databases ?? 0) + (overview?.loaded_sheets ?? 0);
  const hasSources = totalSources > 0;
  const error = loadError || (jobMatchesCurrentChat ? activeJob?.error ?? '' : '');
  const stopped = Boolean(jobMatchesCurrentChat && activeJob?.status === 'stopped');
  const dashboardProgress = jobMatchesCurrentChat ? activeJob?.dashboardProgress ?? null : null;

  const lastMessage = displayedMessages.length > 0 ? displayedMessages[displayedMessages.length - 1] : null;
  const normalizedLastSuggestions = normalizeFollowUpSuggestions(
    lastMessage?.role === 'assistant' ? lastMessage.result?.follow_up_suggestions : undefined,
  );
  const activeSuggestions =
    isJobRunningForCurrentChat || stopped
      ? []
      : normalizedLastSuggestions.length > 0
        ? normalizedLastSuggestions
        : error || (lastMessage?.role === 'assistant' && lastMessage.content.startsWith('⚠️'))
          ? [...DEFAULT_RECOVERY_SUGGESTIONS]
          : [];

  function stopGeneration() {
    chatRuntime.stopActiveJob();
  }

  function send(questionText: string) {
    const trimmed = questionText.trim();
    if (!trimmed) return;
    if (anyJobRunning) {
      toast.info('An analysis is already running. Please wait or click Stop first.');
      return;
    }
    if (!hasSources) {
      toast.error('Connect a database or upload a file first.');
      return;
    }
    chatRuntime.startQuery(trimmed, chatId);
  }

  const openEmail = useCallback(async (messageId: number) => {
    try {
      const result = await api.emailAccounts();
      setAccounts(result);
      setComposeId(messageId);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'email'));
    }
  }, []);

  return (
    <div className="flex min-h-[calc(100vh-56px)] flex-1 flex-col">
      {/* Scrollable Conversation Stream */}
      <div className="mx-auto flex w-full max-w-[1080px] flex-1 flex-col px-4 pb-2 pt-5 sm:px-6 lg:px-8">
        {!displayedMessages.length && !isJobRunningForCurrentChat ? (
          <div className="my-auto py-4">
            <div className="card p-6 sm:p-8">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#D8E2DD] pb-5 dark:border-[#292F30]">
                <div>
                  <h1 className="font-display text-2xl font-semibold tracking-[-0.02em] text-[#111D1A] dark:text-[#F1F3F2]">
                    What would you like to analyze?
                  </h1>
                  <p className="mt-1.5 max-w-2xl text-[13px] leading-6 text-[#485A55] dark:text-[#9AA3A0]">
                    Ask questions in plain English across your connected SQL databases and
                    spreadsheets. Atlas validates read-only queries and presents grounded tables,
                    pivots, charts, and dashboards.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-3 text-xs text-[#485A55] dark:text-[#9AA3A0]">
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-[#D8E2DD] bg-[#F4F7F6] px-2.5 py-1 font-mono tabular-nums dark:border-[#292F30] dark:bg-[#101213]">
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        hasSources
                          ? 'bg-[#147D57] dark:bg-[#55B88A]'
                          : 'bg-[#647671] dark:bg-[#6E7875]'
                      }`}
                    />
                    {totalSources} {totalSources === 1 ? 'source' : 'sources'}
                  </span>
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-[#D8E2DD] bg-[#F4F7F6] px-2.5 py-1 dark:border-[#292F30] dark:bg-[#101213]">
                    <ShieldCheck size={14} strokeWidth={1.5} className="text-[#147D57] dark:text-[#55B88A]" />
                    Read-only verified
                  </span>
                </div>
              </div>

              {!hasSources && (
                <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#E5C98E] bg-[#FDF7E8] px-4 py-3 text-xs text-[#7A5312] dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]">
                  <div className="flex items-center gap-2">
                    <Database size={15} strokeWidth={1.5} className="shrink-0 text-[#9B6C1E] dark:text-[#D6A85C]" />
                    <span>
                      Connect a SQL database or upload an Excel or CSV file before running an
                      analysis.
                    </span>
                  </div>
                  {onNavigateSources && (
                    <Button
                      type="button"
                      onClick={onNavigateSources}
                      className="!px-3.5 !py-1.5 !text-xs"
                    >
                      <Plus size={14} strokeWidth={1.5} />
                      Connect source
                    </Button>
                  )}
                </div>
              )}

              <div className="mt-6 grid gap-3 sm:grid-cols-2">
                {starters.map(({ Icon, label, prompt }) => (
                  <button
                    key={label}
                    type="button"
                    onClick={() => send(prompt)}
                    disabled={anyJobRunning || !hasSources}
                    className="group flex items-start gap-3 rounded-xl border border-[#D8E2DD] bg-[#F4F7F6] p-4 text-left transition-colors duration-150 hover:border-[#0C8A6B] hover:bg-white hover:shadow-xs disabled:cursor-not-allowed disabled:opacity-55 dark:border-[#292F30] dark:bg-[#101213] dark:hover:border-[#55BFA3]/60 dark:hover:bg-[#1B1F20] dark:hover:shadow-none"
                  >
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#D8E2DD] bg-white text-[#485A55] transition-colors group-hover:border-[#B2DDD0] group-hover:bg-[#E8F5F1] group-hover:text-[#0C8A6B] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#9AA3A0] dark:group-hover:border-[#28453E] dark:group-hover:bg-[#192B27] dark:group-hover:text-[#55BFA3]">
                      <Icon size={16} strokeWidth={1.5} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2 text-[13px] font-medium text-[#111D1A] transition-colors group-hover:text-[#0C8A6B] dark:text-[#F1F3F2] dark:group-hover:text-[#55BFA3]">
                        <span>{label}</span>
                        <ArrowUpRight
                          size={14}
                          strokeWidth={1.5}
                          className="shrink-0 text-[#647671] transition-colors group-hover:text-[#0C8A6B] dark:text-[#6E7875] dark:group-hover:text-[#55BFA3]"
                        />
                      </div>
                      <p className="mt-1 line-clamp-2 text-xs leading-5 text-[#485A55] dark:text-[#9AA3A0]">
                        {prompt}
                      </p>
                    </div>
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <div className="flex-1 space-y-4 pb-1">
            {displayedMessages.map(msg => (
              <ChatMessage
                key={msg.id}
                message={msg}
                userInitials={initials(user.name)}
                onEmail={openEmail}
              />
            ))}

            {isJobRunningForCurrentChat && (
              <ProcessingIndicator
                mode="chat"
                elapsedSeconds={elapsedSeconds}
                statusMessage={dashboardProgress}
                onStop={stopGeneration}
              />
            )}

            {stopped && (
              <div
                role="status"
                className="rounded-xl border border-[#D8E2DD] bg-white px-4 py-2.5 text-xs text-[#485A55] shadow-2xs dark:border-[#292F30] dark:bg-[#151819] dark:text-[#9AA3A0] dark:shadow-none"
              >
                Request stopped. You can ask a new question or refine your prompt anytime.
              </div>
            )}

            {error && <ErrorNotice message={error} />}
            <div ref={bottom} />
          </div>
        )}
      </div>

      {/* Bottom-Pinned Compact Composer + Follow-ups */}
      <div className="sticky bottom-0 z-20 border-t border-[#D8E2DD] bg-[#F4F7F6]/95 px-4 py-2 backdrop-blur-sm transition-colors duration-150 dark:border-[#292F30] dark:bg-[#0B0D0E]/95 sm:px-6 lg:px-8">
        <div className="mx-auto w-full max-w-[1080px]">
          <ChatComposer
            key={chatId ?? 'new'}
            loading={anyJobRunning}
            hasSources={hasSources}
            model={overview?.model ?? 'DeepSeek-V4.1-Flash'}
            overview={overview}
            activeSourceId={activeSourceId}
            onSelectSource={setActiveSourceId}
            onModelChange={onModelChange}
            initialPrompt={initialPrompt}
            clearPrompt={clearPrompt}
            onSend={send}
            onStop={stopGeneration}
            onNavigateSources={onNavigateSources}
            suggestions={activeSuggestions}
          />
        </div>
      </div>

      {composeId !== null && chatId && (
        <EmailCompose
          chatId={chatId}
          messageId={composeId}
          accounts={accounts}
          close={() => setComposeId(null)}
        />
      )}
    </div>
  );
}
