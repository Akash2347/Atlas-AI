import { useEffect, useMemo, useState } from 'react';
import {
  ChevronRight,
  Clock,
  Database,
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

export default function History({ chats, openChat, deleteChat, newChat }: Props) {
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

  const verifiedCount = records.filter(r => r.answer && !r.hasError).length;

  return (
    <div className="space-y-6">
      <SectionHeading
        title="Query history"
        description="Search past analytical questions and click any entry to reopen its saved conversation and results."
        action={
          <Button onClick={newChat}>
            <Plus size={15} strokeWidth={2} /> New analysis
          </Button>
        }
      />

      {/* Compact Summary Strip */}
      <div className="grid gap-4 sm:grid-cols-3">
        {[
          { label: 'Saved conversations', value: chats.length },
          { label: 'Executed questions', value: records.length },
          { label: 'Verified answers', value: verifiedCount },
        ].map(stat => (
          <div key={stat.label} className="card px-5 py-4">
            <div className="text-xs font-medium text-[#485A55] dark:text-[#9AA3A0]">
              {stat.label}
            </div>
            <div className="mt-2 font-display text-2xl font-semibold leading-none tracking-[-0.02em] tabular-nums text-[#111D1A] dark:text-[#F1F3F2]">
              {stat.value}
            </div>
          </div>
        ))}
      </div>

      {/* Search Bar */}
      <div className="relative">
        <Search
          size={15}
          strokeWidth={1.5}
          className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[#647671] dark:text-[#6E7875]"
        />
        <input
          type="text"
          value={query}
          onChange={e => setQuery(e.target.value)}
          placeholder="Search questions, answers, tables, or conversation titles"
          className="field !rounded-full !pl-10"
        />
      </div>

      {loading ? (
        <Loading label="Loading query history…" />
      ) : !chats.length ? (
        <Empty
          title="No query history yet"
          description="Questions you ask in Atlas AI are automatically saved with their verified results."
          icon={<Clock size={18} strokeWidth={1.5} />}
          action={<Button onClick={newChat}>Start new analysis</Button>}
        />
      ) : filtered.length === 0 ? (
        <Empty
          title="No matching queries"
          description="Try searching with a different keyword, table name, or metric."
          icon={<Search size={18} strokeWidth={1.5} />}
        />
      ) : (
        <div className="card divide-y divide-[#D8E2DD] overflow-hidden dark:divide-[#292F30]">
          {filtered.map((item, idx) => (
            <article
              key={`${item.chatId}-${idx}`}
              role="button"
              tabIndex={0}
              onClick={() => openChat(item.chatId)}
              onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  openChat(item.chatId);
                }
              }}
              aria-label={`Open conversation: ${item.question}`}
              className="group cursor-pointer px-4 py-4 transition-colors duration-150 hover:bg-[#F4F7F6] focus-visible:bg-[#F4F7F6] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#0C8A6B]/35 dark:hover:bg-[#1B1F20]/70 dark:focus-visible:bg-[#1B1F20]/70 dark:focus-visible:ring-[#55BFA3]/35 sm:px-5"
            >
              <div className="flex items-start justify-between gap-4">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-[#485A55] dark:text-[#9AA3A0]">
                    <span className="font-medium text-[#0C8A6B] dark:text-[#55BFA3]">
                      {item.chatTitle}
                    </span>
                    <span aria-hidden="true">·</span>
                    <span className="font-mono text-[11px] tabular-nums">{dateLabel(item.updatedAt)}</span>
                    {item.rowCount !== null && (
                      <Badge tone="neutral">
                        <Table2 size={11} strokeWidth={1.5} /> {item.rowCount} rows
                      </Badge>
                    )}
                    {item.responseTimeMs !== null && (
                      <Badge tone="good">{(item.responseTimeMs / 1000).toFixed(2)}s</Badge>
                    )}
                    {item.sources.slice(0, 3).map(src => (
                      <Badge key={src} tone="neutral">
                        <Database size={11} strokeWidth={1.5} /> {src}
                      </Badge>
                    ))}
                  </div>
                  <h3 className="mt-2 text-[13.5px] font-medium text-[#111D1A] transition-colors group-hover:text-[#0C8A6B] dark:text-[#F1F3F2] dark:group-hover:text-[#55BFA3]">
                    {item.question}
                  </h3>
                  {item.answer && (
                    <p className="mt-1 line-clamp-2 text-xs leading-5 text-[#485A55] dark:text-[#9AA3A0]">
                      {item.answer.replace(/\*\*/g, '')}
                    </p>
                  )}
                </div>

                <div className="flex shrink-0 items-center gap-1 pt-0.5">
                  <button
                    type="button"
                    onClick={e => {
                      e.stopPropagation();
                      deleteChat(item.chatId);
                    }}
                    title="Delete conversation"
                    aria-label={`Delete ${item.chatTitle}`}
                    className="icon-button opacity-70 hover:!text-[#C04444] group-hover:opacity-100 dark:hover:!text-[#D97777]"
                  >
                    <Trash2 size={15} strokeWidth={1.5} />
                  </button>
                  <ChevronRight
                    size={16}
                    strokeWidth={1.5}
                    className="text-[#647671] transition-colors group-hover:text-[#0C8A6B] dark:text-[#6E7875] dark:group-hover:text-[#55BFA3]"
                  />
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
