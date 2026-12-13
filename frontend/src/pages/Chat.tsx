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
  const activeSuggestions =
    !loading &&
    !stopped &&
    !error &&
    lastMessage?.role === 'assistant' &&
    !lastMessage.content.startsWith('⚠️') &&
    Array.isArray(lastMessage.result?.follow_up_suggestions)
      ? lastMessage.result.follow_up_suggestions.slice(0, 4)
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
          if (active) setError(String(err.message));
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
    const question = questionText.trim();
    if (!question || loading) return;
    if (!hasSources) {
      toast.error('Connect a database or upload a file first.');
      return;
    }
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
            setMessages(old => [
              ...old,
              {
                id: `error-${Date.now()}`,
                role: 'assistant',
                content: event.data.message,
                result: event.data.result,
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
        setError('The connection ended before an answer was returned.');
      }
    } catch (err) {
      if (!controller.signal.aborted && requestId === requestIdRef.current) {
        setError(err instanceof Error ? err.message : 'Something went wrong.');
      }
    } finally {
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
      toast.error(err instanceof Error ? err.message : 'Could not load email accounts');
    }
  }, []);

  return (
    <div className="flex min-h-[calc(100vh-56px)] flex-1 flex-col">
      {/* Scrollable Conversation Stream */}
      <div className="mx-auto flex w-full max-w-[980px] flex-1 flex-col px-4 pb-4 pt-6 sm:px-6 lg:px-8">
        {!messages.length && !loading ? (
          <div className="my-auto py-8">
            <div className="rounded-2xl border border-[#E2E8F0] bg-white p-6 shadow-card dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_4px_16px_rgba(2,6,23,0.4)] sm:p-8">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="inline-flex items-center gap-1.5 rounded-full border border-[#BFDBFE] bg-[#EFF6FF] px-3 py-1 text-[11px] font-semibold text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
                  <Sparkles size={12} />
                  AI Data Analyst Workspace
                </span>
                <Badge tone="good">
                  <ShieldCheck size={12} />
                  Verified Execution
                </Badge>
              </div>

              <h1 className="mt-4 font-display text-2xl font-bold tracking-tight text-[#111827] dark:text-[#F1F5F9] sm:text-[26px]">
                What would you like to analyze?
              </h1>
              <p className="mt-2 max-w-2xl text-sm leading-6 text-[#64748B] dark:text-[#94A3B8]">
                Ask questions in plain English across your connected SQL databases and Excel or CSV
                workbooks. Atlas inspects your schema, executes verified queries, and formats
                grounded analyst answers with interactive tables, pivots, and charts.
              </p>

              {!hasSources && (
                <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#FDE68A] bg-[#FFFBEB] px-4 py-3 text-xs text-[#92400E] dark:border-[#FBBF24]/35 dark:bg-[#FBBF24]/12 dark:text-[#FDE68A]">
                  <div className="flex items-center gap-2">
                    <Database size={15} className="shrink-0 text-[#D97706] dark:text-[#FBBF24]" />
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
                    className="group flex items-start gap-3 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC]/60 p-4 text-left transition-all hover:border-[#93C5FD] hover:bg-white hover:shadow-card disabled:cursor-not-allowed disabled:opacity-55 dark:border-[#29384F] dark:bg-[#111C31] dark:hover:border-[#60A5FA]/50 dark:hover:bg-[#1E2D47]"
                  >
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#DBEAFE] bg-[#EFF6FF] text-[#2563EB] transition-colors group-hover:bg-[#2563EB] group-hover:text-white dark:border-[#60A5FA]/30 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA] dark:group-hover:bg-[#3B82F6] dark:group-hover:text-white">
                      <Icon size={16} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-bold text-[#111827] group-hover:text-[#2563EB] dark:text-[#F1F5F9] dark:group-hover:text-[#60A5FA]">
                        {label}
                      </div>
                      <p className="mt-1 line-clamp-2 text-xs leading-5 text-[#64748B] dark:text-[#94A3B8]">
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
                className="rounded-xl border border-[#E2E8F0] bg-white px-4 py-3 text-xs text-[#475569] shadow-2xs dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1]"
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
      <div className="sticky bottom-0 z-20 border-t border-[#E2E8F0]/80 bg-[#F5F7FB]/95 px-4 py-3 backdrop-blur-md transition-colors duration-150 dark:border-[#29384F]/90 dark:bg-[#0F172A]/95 sm:px-6 lg:px-8">
        <div className="mx-auto w-full max-w-[980px]">
          <ChatComposer
            key={chatId ?? 'new'}
            loading={loading}
            hasSources={hasSources}
            model={overview?.model ?? 'GLM-5.3'}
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
