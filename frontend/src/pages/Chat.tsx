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
  const [chatSources, setChatSources] = useState<Record<number, string>>({});
  const bottom = useRef<HTMLDivElement>(null);

  const connectedSources = overview?.sources ?? [];
  const effectiveSourceId = useMemo(() => {
    const chatScoped = chatId !== null ? chatSources[chatId] : undefined;
    if (chatScoped && connectedSources.some(s => s.id === chatScoped)) {
      return chatScoped;
    }
    if (activeSourceId && activeSourceId !== 'all' && connectedSources.some(s => s.id === activeSourceId)) {
      return activeSourceId;
    }
    return connectedSources[0]?.id ?? '';
  }, [chatId, chatSources, activeSourceId, connectedSources]);

  const handleSelectSource = useCallback(
    (nextSourceId: string) => {
      if (!nextSourceId || nextSourceId === 'all') return;
      if (chatId !== null) {
        setChatSources(prev => ({ ...prev, [chatId]: nextSourceId }));
      }
      setActiveSourceId?.(nextSourceId);
    },
    [chatId, setActiveSourceId],
  );

  // Subscribe to the decoupled multi-chat query runtime so tab/chat switches
  // never cancel or lose in-flight queries, and independent chats run concurrently.
  const allJobs = useSyncExternalStore(chatRuntime.subscribe, chatRuntime.getJobsSnapshot);
  const activeJob = useMemo(() => {
    let best: (typeof allJobs)[number] | null = null;
    for (const job of allJobs) {
      const matches = chatId === null ? job.chatId === null : job.chatId === chatId;
      if (!matches) continue;
      if (!best || job.sequence > best.sequence) best = job;
    }
    return best;
  }, [allJobs, chatId]);

  useEffect(() => {
    chatRuntime.setCallbacks({
      onChatCreated: (newChatId: number, createdSourceId?: string) => {
        if (createdSourceId) {
          setChatSources(prev => ({ ...prev, [newChatId]: createdSourceId }));
        }
        onChatCreated(newChatId);
      },
      onRefreshChats: refreshChats,
      onGenerationStateChange,
    });
  }, [onChatCreated, refreshChats, onGenerationStateChange]);

  const jobMatchesCurrentChat = Boolean(activeJob);
  const isJobRunningForCurrentChat = Boolean(activeJob?.status === 'running');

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
        if (!active) return;
        setMessages(data.messages);
        if (data.active_source_id) {
          setChatSources(prev =>
            prev[chatId] ? prev : { ...prev, [chatId]: data.active_source_id! },
          );
        }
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
    } else if (
      activeJob.status === 'running' &&
      Boolean(activeJob.streamingAnswer)
    ) {
      // Never render a streaming table before its preceding answer text has begun.
      // Table rows still accumulate progressively in state in the background and appear
      // in their exact position below the text once text generation starts.
      list.push({
        id: `streaming-${activeJob.requestId}`,
        clientKey: activeJob.requestId,
        role: 'assistant',
        content: activeJob.streamingAnswer,
        result: activeJob.streamingTable ?? undefined,
      });
    }
    return list;
  }, [messages, activeJob, jobMatchesCurrentChat]);

  const streamingAnswer = isJobRunningForCurrentChat ? activeJob?.streamingAnswer ?? '' : '';
  const streamingTable = isJobRunningForCurrentChat ? activeJob?.streamingTable ?? null : null;
  const hasStreamingContent = Boolean(streamingAnswer);

  useEffect(() => {
    if (visible) {
      bottom.current?.scrollIntoView({ behavior: isJobRunningForCurrentChat ? 'smooth' : 'instant' });
    }
  }, [displayedMessages.length, isJobRunningForCurrentChat, streamingAnswer.length, streamingTable?.row_count, visible]);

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
      : normalizedLastSuggestions;

  function stopGeneration() {
    chatRuntime.stopJobForChat(chatId);
  }

  function send(questionText: string) {
    const trimmed = questionText.trim();
    if (!trimmed) return;
    if (isJobRunningForCurrentChat) {
      toast.info('An analysis is already running in this chat. Please wait or click Stop first.');
      return;
    }
    if (!hasSources || !effectiveSourceId) {
      toast.error('Connect and select a data source first.');
      return;
    }
    if (chatId !== null) {
      setChatSources(prev => ({ ...prev, [chatId]: effectiveSourceId }));
    }
    chatRuntime.startQuery(trimmed, chatId, effectiveSourceId);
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
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#D4CCBC] pb-5 dark:border-[#2C3038]">
                <div>
                  <h1 className="font-display text-2xl font-semibold tracking-[-0.02em] text-[#14213D] dark:text-[#FAF7F2]">
                    What would you like to analyze?
                  </h1>
                  <p className="mt-1.5 max-w-2xl text-[13px] leading-6 text-[#3E4A63] dark:text-[#C5C9D0]">
                    Ask questions in plain English across your connected SQL databases and
                    spreadsheets. Atlas validates read-only queries and presents grounded tables,
                    pivots, charts, and dashboards.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-[#D4CCBC] bg-[#FCF9F4] px-2.5 py-1 font-mono tabular-nums dark:border-[#2C3038] dark:bg-[#141619]">
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        hasSources
                          ? 'bg-[#147D57] dark:bg-[#55B88A]'
                          : 'bg-[#6E778C] dark:bg-[#8B919E]'
                      }`}
                    />
                    {totalSources} {totalSources === 1 ? 'source' : 'sources'}
                  </span>
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-[#D4CCBC] bg-[#FCF9F4] px-2.5 py-1 dark:border-[#2C3038] dark:bg-[#141619]">
                    <ShieldCheck size={14} strokeWidth={1.5} className="text-[#147D57] dark:text-[#55B88A]" />
                    Read-only verified
                  </span>
                </div>
              </div>

              {!hasSources && (
                <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded border border-[#E5C98B] bg-[#F7E6C4] px-4 py-3 text-xs font-medium text-[#412D00] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#FFDEA4]">
                  <div className="flex items-center gap-2">
                    <Database size={15} strokeWidth={1.6} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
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
                    disabled={isJobRunningForCurrentChat || !hasSources}
                    className="group flex items-start gap-3 rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] p-4 text-left transition-colors duration-150 hover:border-[#14213D] hover:bg-white hover:shadow-xs disabled:cursor-not-allowed disabled:opacity-55 dark:border-[#2C3038] dark:bg-[#141619] dark:hover:border-[#EEC067]/60 dark:hover:bg-[#24272D] dark:hover:shadow-none"
                  >
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#D4CCBC] bg-white text-[#3E4A63] transition-colors group-hover:border-[#B6C6F2] group-hover:bg-[#D9E2FF] group-hover:text-[#14213D] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0] dark:group-hover:border-[#454C59] dark:group-hover:bg-[#262A32] dark:group-hover:text-[#EEC067]">
                      <Icon size={16} strokeWidth={1.5} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2 text-[13px] font-medium text-[#14213D] transition-colors group-hover:text-[#14213D] dark:text-[#FAF7F2] dark:group-hover:text-[#EEC067]">
                        <span>{label}</span>
                        <ArrowUpRight
                          size={14}
                          strokeWidth={1.5}
                          className="shrink-0 text-[#6E778C] transition-colors group-hover:text-[#14213D] dark:text-[#8B919E] dark:group-hover:text-[#EEC067]"
                        />
                      </div>
                      <p className="mt-1 line-clamp-2 text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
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
            {displayedMessages.map(msg => {
              const isLiveStreamingMsg =
                isJobRunningForCurrentChat &&
                activeJob !== null &&
                msg.clientKey === activeJob.requestId &&
                typeof msg.id === 'string' &&
                msg.id.startsWith('streaming-');
              return (
                <ChatMessage
                  key={msg.clientKey ?? msg.id}
                  message={msg}
                  userInitials={initials(user.name)}
                  onEmail={openEmail}
                  streamingText={Boolean(isLiveStreamingMsg && activeJob.streamingAnswer && !activeJob.textDone)}
                  streamingTable={Boolean(isLiveStreamingMsg && activeJob.tableStreaming)}
                />
              );
            })}

            {isJobRunningForCurrentChat && !hasStreamingContent && (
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
                className="rounded-xl border border-[#D4CCBC] bg-white px-4 py-2.5 text-xs text-[#3E4A63] shadow-2xs dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0] dark:shadow-none"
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
      <div className="sticky bottom-0 z-20 border-t border-[#D4CCBC] bg-[#FCF9F4]/95 px-4 py-2 backdrop-blur-sm transition-colors duration-150 dark:border-[#2C3038] dark:bg-[#0E0F11]/95 sm:px-6 lg:px-8">
        <div className="mx-auto w-full max-w-[1080px]">
          <ChatComposer
            key={chatId ?? 'new'}
            loading={isJobRunningForCurrentChat}
            hasSources={hasSources}
            model={overview?.model ?? 'DeepSeek-V4.1-Flash'}
            overview={overview}
            activeSourceId={effectiveSourceId}
            onSelectSource={handleSelectSource}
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
