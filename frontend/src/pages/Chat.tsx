import { useCallback, useEffect, useRef, useState } from 'react';
import {
  BarChart3,
  Database,
  Layers,
  Plus,
  ShieldCheck,
  Sparkles,
  Table2,
  TrendingUp,
} from 'lucide-react';
import { toast } from 'sonner';
import type { EmailAccount, Message, Overview, User } from '../lib/api';
import { api, streamQuestion } from '../lib/api';
import {
  DEFAULT_RECOVERY_SUGGESTIONS,
  normalizeFollowUpSuggestions,
  sanitizeErrorMessage,
  sanitizeStreamErrorPayload,
} from '../lib/errorSanitizer';
import { initials } from '../lib/utils';
import { Badge, Button, ErrorNotice } from '../components/UI';
import ChatComposer from '../components/ChatComposer';
import ChatMessage from '../components/ChatMessage';
import EmailCompose from '../components/EmailCompose';
import ProcessingIndicator from '../components/ProcessingIndicator';

type Props = {
  chatId: number | null;
  user: User;
  overview: Overview | null;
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
    label: 'Explore schema & tables',
    prompt: 'List the tables and columns available in my connected database.',
  },
  {
    Icon: Layers,
    label: 'Summarize data structure',
    prompt: 'Summarize the structure of my current data sources.',
  },
  {
    Icon: BarChart3,
    label: 'Key counts & totals',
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
  onChatCreated,
  refreshChats,
  initialPrompt,
  clearPrompt,
  visible,
  onGenerationStateChange,
  onNavigateSources,
}: Props) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [stopped, setStopped] = useState(false);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [dashboardProgress, setDashboardProgress] = useState<string | null>(null);
  const startedAtRef = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const activeServerRequestIdRef = useRef<string | null>(null);
  const requestIdRef = useRef(0);
  const adoptedChatIdRef = useRef<number | null>(null);
  const lastUserQuestionRef = useRef<string>('');
  const inFlightRef = useRef(false);
  const [composeId, setComposeId] = useState<number | null>(null);
  const [accounts, setAccounts] = useState<EmailAccount[]>([]);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!loading) return;
    const timer = window.setInterval(() => {
      if (startedAtRef.current !== null) {
        setElapsedSeconds(Math.floor((performance.now() - startedAtRef.current) / 1000));
      }
    }, 500);
    return () => window.clearInterval(timer);
  }, [loading]);

  const hasSources = (overview?.connected_databases ?? 0) + (overview?.loaded_sheets ?? 0) > 0;
  const lastMessage = messages.length > 0 ? messages[messages.length - 1] : null;
  const normalizedLastSuggestions = normalizeFollowUpSuggestions(
    lastMessage?.role === 'assistant' ? lastMessage.result?.follow_up_suggestions : undefined,
  );
  const activeSuggestions =
    loading || stopped
      ? []
      : normalizedLastSuggestions.length > 0
        ? normalizedLastSuggestions
        : error || (lastMessage?.role === 'assistant' && lastMessage.content.startsWith('⚠️'))
          ? [...DEFAULT_RECOVERY_SUGGESTIONS]
          : [];

  useEffect(() => {
    if (chatId !== null && adoptedChatIdRef.current === chatId) {
      adoptedChatIdRef.current = null;
      return;
    }
    let active = true;
    if (abortRef.current) {
      requestIdRef.current += 1;
      const serverId = activeServerRequestIdRef.current;
      if (serverId) void api.stopGeneration(serverId).catch(() => {});
      activeServerRequestIdRef.current = null;
      abortRef.current.abort();
      abortRef.current = null;
      setLoading(false);
      onGenerationStateChange(false);
    }
    setError('');
    setStopped(false);
    setMessages([]);
    if (chatId !== null) {
      api
        .chat(chatId)
        .then(data => {
          if (active) setMessages(data.messages);
        })
        .catch(err => {
          if (active) setError(sanitizeErrorMessage(err, 'chat'));
        });
    }
    return () => {
      active = false;
    };
  }, [chatId, onGenerationStateChange]);

  useEffect(
    () => () => {
      requestIdRef.current += 1;
      const serverId = activeServerRequestIdRef.current;
      if (serverId) void api.stopGeneration(serverId).catch(() => {});
      activeServerRequestIdRef.current = null;
      abortRef.current?.abort();
      abortRef.current = null;
      onGenerationStateChange(false);
    },
    [onGenerationStateChange],
  );

  useEffect(() => {
    if (visible) {
      bottom.current?.scrollIntoView({ behavior: loading ? 'smooth' : 'instant' });
    }
  }, [messages, loading, visible]);

  function stopGeneration() {
    if (!abortRef.current) return;
    requestIdRef.current += 1;
    const serverId = activeServerRequestIdRef.current;
    if (serverId) void api.stopGeneration(serverId).catch(() => {});
    activeServerRequestIdRef.current = null;
    abortRef.current.abort();
    abortRef.current = null;
    setLoading(false);
    setStopped(true);
    onGenerationStateChange(false);
  }

  async function send(questionText: string) {
    let question = questionText.trim();
    if (!question || loading || inFlightRef.current) return;
    if (/^should i retry this analysis\??$/i.test(question) && lastUserQuestionRef.current) {
      question = lastUserQuestionRef.current;
    }
    if (!hasSources) {
      toast.error('Connect a database or upload a file first.');
      return;
    }
    inFlightRef.current = true;
    lastUserQuestionRef.current = question;
    setError('');
    setStopped(false);
    setDashboardProgress(null);
    setLoading(true);
    startedAtRef.current = performance.now();
    setElapsedSeconds(0);
    onGenerationStateChange(true);

    const controller = new AbortController();
    const requestId = ++requestIdRef.current;
    const serverRequestId = crypto.randomUUID();
    activeServerRequestIdRef.current = serverRequestId;
    abortRef.current = controller;

    const optimistic: Message = { id: `pending-${Date.now()}`, role: 'user', content: question };
    setMessages(old => [...old, optimistic]);
    let answered = false;

    try {
      await streamQuestion(
        question,
        chatId ?? adoptedChatIdRef.current,
        event => {
          if (controller.signal.aborted || requestId !== requestIdRef.current) return;
          if (event.kind === 'progress') {
            // Only whitelisted user-friendly dashboard stage messages are shown;
            // internal SQL/model/retry events remain hidden from the UI.
            if (event.data.component === 'dashboard' && event.data.detail) {
              setDashboardProgress(event.data.detail);
            }
            return;
          }
          if (event.kind === 'answer') {
            answered = true;
            setMessages(old => [
              ...old,
              {
                id: event.data.message_id,
                role: 'assistant',
                content: event.data.answer,
                result: event.data.result,
              },
            ]);
            if (chatId === null) {
              adoptedChatIdRef.current = event.data.chat_id;
              onChatCreated(event.data.chat_id);
            }
            refreshChats();
          } else if (event.kind === 'error') {
            answered = true;
            const sanitized = sanitizeStreamErrorPayload(event.data);
            const mergedResult = {
              ...(event.data.result ?? { rows: [], columns: [], row_count: 0, truncated: false }),
              follow_up_suggestions: sanitized.followUpSuggestions,
            };
            setMessages(old => [
              ...old,
              {
                id: `error-${Date.now()}`,
                role: 'assistant',
                content: sanitized.message,
                result: mergedResult,
              },
            ]);
            if (chatId === null && event.data.chat_id) {
              adoptedChatIdRef.current = event.data.chat_id;
              onChatCreated(event.data.chat_id);
            }
            refreshChats();
          } else if (event.kind === 'cancelled') {
            answered = true;
            setStopped(true);
          }
        },
        controller.signal,
        serverRequestId,
      );
      if (!answered && !controller.signal.aborted && requestId === requestIdRef.current) {
        setError('Something went wrong while processing your request. Please try again.');
      }
    } catch (err) {
      if (!controller.signal.aborted && requestId === requestIdRef.current) {
        setError(sanitizeErrorMessage(err, 'stream'));
      }
    } finally {
      inFlightRef.current = false;
      if (requestId === requestIdRef.current) {
        activeServerRequestIdRef.current = null;
        abortRef.current = null;
        setLoading(false);
        setDashboardProgress(null);
        startedAtRef.current = null;
        onGenerationStateChange(false);
        refreshChats();
      }
    }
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
      <div className="mx-auto flex w-full max-w-[980px] flex-1 flex-col px-4 pb-4 pt-6 sm:px-6 lg:px-8">
        {!messages.length && !loading ? (
          <div className="my-auto py-8">
            <div className="rounded-2xl border border-[#E1E8E5] bg-white p-6 shadow-card dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_4px_16px_rgba(0,0,0,0.4)] sm:p-8">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="inline-flex items-center gap-1.5 rounded-full border border-[#B7E4D6] bg-[#E2F5EF] px-3 py-1 text-[11px] font-semibold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
                  <Sparkles size={12} />
                  AI Data Analyst Workspace
                </span>
                <Badge tone="good">
                  <ShieldCheck size={12} />
                  Verified Execution
                </Badge>
              </div>

              <h1 className="mt-4 font-display text-2xl font-bold tracking-tight text-[#172421] dark:text-[#F2F4F5] sm:text-[26px]">
                What would you like to analyze?
              </h1>
              <p className="mt-2 max-w-2xl text-sm leading-6 text-[#687873] dark:text-[#A3AAAD]">
                Ask questions in plain English across your connected SQL databases and Excel or CSV
                workbooks. Atlas inspects your schema, executes verified queries, and formats
                grounded analyst answers with interactive tables, pivots, and charts.
              </p>

              {!hasSources && (
                <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#EAD5A7] bg-[#FDF6E7] px-4 py-3 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/12 dark:text-[#EAD5A7]">
                  <div className="flex items-center gap-2">
                    <Database size={15} className="shrink-0 text-[#A97928] dark:text-[#D6A85C]" />
                    <span>
                      Connect a SQL database or upload an Excel/CSV file in Data Sources before
                      running an analysis.
                    </span>
                  </div>
                  {onNavigateSources && (
                    <Button
                      type="button"
                      onClick={onNavigateSources}
                      className="!px-3 !py-1.5 !text-xs"
                    >
                      <Plus size={13} />
                      Connect Source
                    </Button>
                  )}
                </div>
              )}

              <div className="mt-6 grid gap-3 sm:grid-cols-2">
                {starters.map(({ Icon, label, prompt }) => (
                  <button
                    key={label}
                    type="button"
                    onClick={() => void send(prompt)}
                    disabled={loading || !hasSources}
                    className="group flex items-start gap-3 rounded-xl border border-[#E1E8E5] bg-[#F7F9F8]/60 p-4 text-left transition-all hover:border-[#B7E4D6] hover:bg-white hover:shadow-card disabled:cursor-not-allowed disabled:opacity-55 dark:border-[#292F30] dark:bg-[#101213] dark:hover:border-[#55BFA3]/50 dark:hover:bg-[#1B1F20]"
                  >
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#D1EFE5] bg-[#E2F5EF] text-[#0D9B78] transition-colors group-hover:bg-[#0D9B78] group-hover:text-white dark:border-[#55BFA3]/30 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3] dark:group-hover:bg-[#55BFA3] dark:group-hover:text-[#0B0D0E]">
                      <Icon size={16} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-bold text-[#172421] group-hover:text-[#0D9B78] dark:text-[#F2F4F5] dark:group-hover:text-[#55BFA3]">
                        {label}
                      </div>
                      <p className="mt-1 line-clamp-2 text-xs leading-5 text-[#687873] dark:text-[#A3AAAD]">
                        {prompt}
                      </p>
                    </div>
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <div className="flex-1 space-y-5 pb-4">
            {messages.map(msg => (
              <ChatMessage
                key={msg.id}
                message={msg}
                userInitials={initials(user.name)}
                onEmail={openEmail}
              />
            ))}

            {loading && (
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
                className="rounded-xl border border-[#E1E8E5] bg-white px-4 py-3 text-xs text-[#687873] shadow-2xs dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1]"
              >
                Request stopped. You can ask a new question or refine your prompt anytime.
              </div>
            )}

            {error && <ErrorNotice message={error} />}
            <div ref={bottom} />
          </div>
        )}
      </div>

      {/* Bottom-Pinned Composer */}
      <div className="sticky bottom-0 z-20 border-t border-[#E1E8E5]/80 bg-[#F7F9F8]/95 px-4 py-3 backdrop-blur-md transition-colors duration-150 dark:border-[#292F30]/90 dark:bg-[#0B0D0E]/95 sm:px-6 lg:px-8">
        <div className="mx-auto w-full max-w-[980px]">
          <ChatComposer
            key={chatId ?? 'new'}
            loading={loading}
            hasSources={hasSources}
            model={overview?.model ?? 'DeepSeek-V4.1-Flash'}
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
