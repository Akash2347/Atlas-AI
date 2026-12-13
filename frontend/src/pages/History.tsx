import { useEffect, useMemo, useState } from 'react';
import {
  ArrowUpRight,
  CheckCircle2,
  Clock,
  Database,
  MessageSquareText,
  Plus,
  Search,
  Table2,
  Trash2,
} from 'lucide-react';
import { api, type Chat, type Message } from '../lib/api';
import { dateLabel } from '../lib/utils';
import { Badge, Button, Empty, Loading, SectionHeading } from '../components/UI';

type Props = {
  chats: Chat[];
  openChat: (id: number) => void;
  deleteChat: (id: number) => void;
  newChat: () => void;
  onReask: (prompt: string) => void;
};

type QueryRecord = {
  chatId: number;
  chatTitle: string;
  updatedAt: string;
  question: string;
  answer: string;
  rowCount: number | null;
  responseTimeMs: number | null;
  sources: string[];
  hasError: boolean;
};

export default function History({ chats, openChat, deleteChat, newChat, onReask }: Props) {
  const [query, setQuery] = useState('');
  const [records, setRecords] = useState<QueryRecord[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    async function loadDetails() {
      if (!chats.length) {
        setRecords([]);
        return;
      }
      setLoading(true);
      try {
        const subset = chats.slice(0, 25);
        const loaded = await Promise.all(
          subset.map(async chat => {
            try {
              const detail = await api.chat(chat.id);
              return { chat, messages: detail.messages };
            } catch {
              return { chat, messages: [] as Message[] };
            }
          }),
        );
        if (!active) return;
        const extracted: QueryRecord[] = [];
        for (const { chat, messages } of loaded) {
          for (let i = 0; i < messages.length; i += 1) {
            const msg = messages[i];
            if (msg.role !== 'user') continue;
            const reply = messages[i + 1]?.role === 'assistant' ? messages[i + 1] : undefined;
            const provenance = reply?.result?.provenance ?? [];
            const sources = Array.from(
              new Set(provenance.map(p => p.table || p.source_id).filter(Boolean)),
            );
            extracted.push({
              chatId: chat.id,
              chatTitle: chat.title,
              updatedAt: msg.created_at || chat.updated_at,
              question: msg.content,
              answer: reply?.content ?? '',
              rowCount: reply?.result?.total_row_count ?? reply?.result?.row_count ?? null,
              responseTimeMs: reply?.result?.performance?.response_time_ms ?? null,
              sources,
              hasError: Boolean(reply?.content?.startsWith('⚠️')),
            });
          }
        }
        setRecords(extracted.reverse());
      } finally {
        if (active) setLoading(false);
      }
    }
    void loadDetails();
    return () => {
      active = false;
    };
  }, [chats]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return records;
    return records.filter(
      r =>
        r.question.toLowerCase().includes(q) ||
        r.answer.toLowerCase().includes(q) ||
        r.chatTitle.toLowerCase().includes(q) ||
        r.sources.some(s => s.toLowerCase().includes(q)),
    );
  }, [records, query]);

  return (
    <div className="space-y-6">
      <SectionHeading
        eyebrow="AUDIT & CONVERSATIONS"
        title="Query History"
        description="Search past analytical questions, inspect verified answers, and resume any conversation."
        action={
          <Button onClick={newChat}>
            <Plus size={15} /> New Chat
          </Button>
        }
      />

      {/* Summary Bar */}
      <div className="grid gap-4 sm:grid-cols-3">
        <div className="card p-4">
          <div className="flex items-center justify-between text-xs text-[#64748B] dark:text-[#94A3B8]">
            <span>Saved Conversations</span>
            <MessageSquareText size={16} className="text-[#2563EB] dark:text-[#60A5FA]" />
          </div>
          <div className="mt-2 font-display text-2xl font-bold text-[#111827] dark:text-[#F1F5F9]">
            {chats.length}
          </div>
        </div>
        <div className="card p-4">
          <div className="flex items-center justify-between text-xs text-[#64748B] dark:text-[#94A3B8]">
            <span>Executed Questions</span>
            <Clock size={16} className="text-[#10B981] dark:text-[#34D399]" />
          </div>
          <div className="mt-2 font-display text-2xl font-bold text-[#111827] dark:text-[#F1F5F9]">
            {records.length}
          </div>
        </div>
        <div className="card p-4">
          <div className="flex items-center justify-between text-xs text-[#64748B] dark:text-[#94A3B8]">
            <span>Verified Answers</span>
            <CheckCircle2 size={16} className="text-[#10B981] dark:text-[#34D399]" />
          </div>
          <div className="mt-2 font-display text-2xl font-bold text-[#111827] dark:text-[#F1F5F9]">
            {records.filter(r => r.answer && !r.hasError).length}
          </div>
        </div>
      </div>

      {/* Search Bar */}
      <div className="relative">
        <Search
          size={16}
          className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[#94A3B8] dark:text-[#7C8FA6]"
        />
        <input
          type="text"
          value={query}
          onChange={e => setQuery(e.target.value)}
          placeholder="Search questions, answers, tables, or conversation titles…"
          className="field !pl-10"
        />
      </div>

      {loading ? (
        <Loading label="Loading query history…" />
      ) : !chats.length ? (
        <Empty
          title="No query history yet"
          description="Questions you ask in Atlas AI are automatically saved with their verified results."
          icon={<Clock size={22} />}
          action={<Button onClick={newChat}>Start New Analysis</Button>}
        />
      ) : filtered.length === 0 ? (
        <Empty
          title="No matching queries"
          description="Try searching with a different keyword or metric name."
          icon={<Search size={22} />}
        />
      ) : (
        <div className="space-y-3">
          {filtered.map((item, idx) => (
            <article key={`${item.chatId}-${idx}`} className="card-hover p-4 sm:p-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                    <span className="font-semibold text-[#2563EB] dark:text-[#60A5FA]">
                      {item.chatTitle}
                    </span>
                    <span>·</span>
                    <span>{dateLabel(item.updatedAt)}</span>
                    {item.rowCount !== null && (
                      <Badge tone="neutral">
                        <Table2 size={11} /> {item.rowCount} rows
                      </Badge>
                    )}
                    {item.responseTimeMs !== null && (
                      <Badge tone="good">{(item.responseTimeMs / 1000).toFixed(2)}s</Badge>
                    )}
                    {item.sources.slice(0, 3).map(src => (
                      <Badge key={src} tone="accent">
                        <Database size={10} /> {src}
                      </Badge>
                    ))}
                  </div>
                  <h3 className="mt-2 text-sm font-semibold text-[#111827] dark:text-[#F1F5F9]">
                    {item.question}
                  </h3>
                  {item.answer && (
                    <p className="mt-1.5 line-clamp-2 text-xs leading-5 text-[#475569] dark:text-[#94A3B8]">
                      {item.answer.replace(/\*\*/g, '')}
                    </p>
                  )}
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  <Button
                    variant="ghost"
                    className="!px-3 !py-1.5 !text-xs"
                    onClick={() => onReask(item.question)}
                  >
                    Ask Again
                  </Button>
                  <Button
                    variant="primary"
                    className="!px-3 !py-1.5 !text-xs"
                    onClick={() => openChat(item.chatId)}
                  >
                    Open <ArrowUpRight size={13} />
                  </Button>
                  <button
                    type="button"
                    onClick={() => deleteChat(item.chatId)}
                    title="Delete conversation"
                    aria-label={`Delete ${item.chatTitle}`}
                    className="icon-button hover:!text-[#EF4444] dark:hover:!text-[#F87171]"
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
