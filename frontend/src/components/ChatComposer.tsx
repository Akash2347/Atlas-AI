import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Database, Sparkles, Square, Zap } from 'lucide-react';

type Props = {
  loading: boolean;
  hasSources: boolean;
  model: string;
  initialPrompt?: string;
  clearPrompt: () => void;
  onSend: (question: string) => void;
  onStop: () => void;
  onNavigateSources?: () => void;
  suggestions?: string[];
};

/** Owns the keystroke state so the conversation never re-renders while typing. */
export default function ChatComposer({
  loading,
  hasSources,
  model,
  initialPrompt,
  clearPrompt,
  onSend,
  onStop,
  onNavigateSources,
  suggestions = [],
}: Props) {
  const [input, setInput] = useState('');
  const textRef = useRef<HTMLTextAreaElement>(null);

  const adjustHeight = (el: HTMLTextAreaElement | null) => {
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  };

  useEffect(() => {
    if (!initialPrompt) return;
    setInput(initialPrompt);
    clearPrompt();
    requestAnimationFrame(() => {
      adjustHeight(textRef.current);
      textRef.current?.focus();
    });
  }, [initialPrompt, clearPrompt]);

  function submit() {
    if (loading || !hasSources) return;
    const question = input.trim();
    if (!question) return;
    setInput('');
    if (textRef.current) textRef.current.style.height = 'auto';
    onSend(question);
  }

  return (
    <div className="space-y-2">
      {/* Suggested Follow-up / Quick Question Chips */}
      {hasSources && !loading && suggestions.length > 0 && (
        <div
          role="region"
          aria-label="Suggested follow-up questions"
          className="flex items-center gap-1.5 overflow-x-auto pb-1 scroll-smooth [scrollbar-width:thin]"
        >
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-[#64748B] dark:text-[#94A3B8]">
            <Sparkles size={11} className="text-[#2563EB] dark:text-[#60A5FA]" />
            Follow-ups:
          </span>
          {suggestions.slice(0, 4).map(suggestion => (
            <button
              key={suggestion}
              type="button"
              onClick={() => onSend(suggestion)}
              title={suggestion}
              className="shrink-0 max-w-[340px] sm:max-w-[440px] truncate rounded-full border border-[#E2E8F0] bg-white px-2.5 py-1 text-[11px] font-medium text-[#475569] shadow-2xs transition-colors hover:border-[#BFDBFE] hover:bg-[#EFF6FF] hover:text-[#2563EB] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]/30 dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1] dark:hover:border-[#60A5FA]/50 dark:hover:bg-[#1E2D47] dark:hover:text-[#60A5FA]"
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}

      {/* Composer Box */}
      <div className="rounded-2xl border border-[#E2E8F0] bg-white p-2 shadow-[0_4px_20px_rgba(15,23,42,0.06)] transition-all focus-within:border-[#93C5FD] focus-within:ring-4 focus-within:ring-[#2563EB]/10 dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_4px_20px_rgba(2,6,23,0.45)] dark:focus-within:border-[#60A5FA]/60 dark:focus-within:ring-[#60A5FA]/15">
        <div className="flex items-end gap-2">
          <textarea
            ref={textRef}
            rows={1}
            value={input}
            disabled={loading || !hasSources}
            placeholder={
              hasSources
                ? 'Ask a question about your connected databases or spreadsheets…'
                : 'Connect a database or upload an Excel/CSV file to begin…'
            }
            onChange={event => {
              setInput(event.target.value);
              adjustHeight(event.target);
            }}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                submit();
              }
            }}
            className="min-h-[42px] max-h-40 w-full flex-1 resize-none bg-transparent px-3 py-2.5 text-[13.5px] leading-5 text-[#111827] placeholder:text-[#94A3B8] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 dark:text-[#F1F5F9] dark:placeholder:text-[#64748B]"
          />

          <button
            type="button"
            disabled={!loading && (!input.trim() || !hasSources)}
            onClick={loading ? onStop : submit}
            aria-label={loading ? 'Stop response' : 'Send question'}
            title={loading ? 'Stop response' : 'Send question'}
            className={`mb-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-white shadow-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
              loading
                ? 'bg-[#EF4444] hover:bg-[#DC2626] dark:bg-[#EF4444] dark:hover:bg-[#DC2626]'
                : 'bg-[#2563EB] hover:bg-[#1D4ED8] dark:bg-[#3B82F6] dark:hover:bg-[#2563EB]'
            }`}
          >
            {loading ? <Square size={14} fill="currentColor" /> : <ArrowUp size={18} strokeWidth={2.4} />}
          </button>
        </div>

        {/* Bottom Composer Toolbar */}
        <div className="mt-1 flex items-center justify-between border-t border-[#F1F5F9] px-2 pt-1.5 text-[11px] text-[#64748B] dark:border-[#29384F] dark:text-[#94A3B8]">
          <div className="flex items-center gap-2">
            {onNavigateSources && (
              <button
                type="button"
                onClick={onNavigateSources}
                title="Connect SQL database or upload spreadsheet"
                className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-0.5 font-medium text-[#475569] transition-colors hover:bg-[#F1F5F9] hover:text-[#111827] dark:text-[#CBD5E1] dark:hover:bg-[#1E2D47] dark:hover:text-[#F1F5F9]"
              >
                <Database size={12} className="text-[#2563EB] dark:text-[#60A5FA]" />
                <span>Sources</span>
              </button>
            )}
            <span className="inline-flex items-center gap-1 text-[#64748B] dark:text-[#94A3B8]">
              <Zap size={11} className="text-[#10B981] dark:text-[#34D399]" />
              <span className="max-w-[180px] truncate">{model}</span>
            </span>
          </div>
          <span className="hidden text-[#94A3B8] dark:text-[#7C8FA6] sm:inline">
            Enter to send · Shift+Enter for new line
          </span>
        </div>
      </div>
    </div>
  );
}
