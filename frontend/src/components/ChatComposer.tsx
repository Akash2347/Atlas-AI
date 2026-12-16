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
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-[#687873] dark:text-[#A3AAAD]">
            <Sparkles size={11} className="text-[#0D9B78] dark:text-[#55BFA3]" />
            Follow-ups:
          </span>
          {suggestions.slice(0, 4).map(suggestion => (
            <button
              key={suggestion}
              type="button"
              onClick={() => onSend(suggestion)}
              title={suggestion}
              className="shrink-0 max-w-[340px] sm:max-w-[440px] truncate rounded-full border border-[#E1E8E5] bg-white px-2.5 py-1 text-[11px] font-medium text-[#687873] shadow-2xs transition-colors hover:border-[#B7E4D6] hover:bg-[#E2F5EF] hover:text-[#0D9B78] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0D9B78]/30 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:border-[#55BFA3]/50 dark:hover:bg-[#1B1F20] dark:hover:text-[#55BFA3]"
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}

      {/* Composer Box */}
      <div className="rounded-2xl border border-[#E1E8E5] bg-white p-2 shadow-[0_4px_20px_rgba(16,20,19,0.06)] transition-all focus-within:border-[#B7E4D6] focus-within:ring-4 focus-within:ring-[#0D9B78]/10 dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_4px_20px_rgba(0,0,0,0.45)] dark:focus-within:border-[#55BFA3]/60 dark:focus-within:ring-[#55BFA3]/15">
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
            className="min-h-[42px] max-h-40 w-full flex-1 resize-none bg-transparent px-3 py-2.5 text-[13.5px] leading-5 text-[#172421] placeholder:text-[#899791] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 dark:text-[#F2F4F5] dark:placeholder:text-[#737B7E]"
          />

          <button
            type="button"
            disabled={!loading && (!input.trim() || !hasSources)}
            onClick={loading ? onStop : submit}
            aria-label={loading ? 'Stop response' : 'Send question'}
            title={loading ? 'Stop response' : 'Send question'}
            className={`mb-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-white shadow-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
              loading
                ? 'bg-[#C45151] hover:bg-[#C45151] dark:bg-[#D97777] dark:hover:bg-[#C45151]'
                : 'bg-[#0D9B78] text-white hover:bg-[#0A8265] dark:bg-[#55BFA3] dark:text-[#0B0D0E] dark:hover:bg-[#44AA8F]'
            }`}
          >
            {loading ? <Square size={14} fill="currentColor" /> : <ArrowUp size={18} strokeWidth={2.4} />}
          </button>
        </div>

        {/* Bottom Composer Toolbar */}
        <div className="mt-1 flex items-center justify-between border-t border-[#F1F5F3] px-2 pt-1.5 text-[11px] text-[#687873] dark:border-[#292F30] dark:text-[#A3AAAD]">
          <div className="flex items-center gap-2">
            {onNavigateSources && (
              <button
                type="button"
                onClick={onNavigateSources}
                title="Connect SQL database or upload spreadsheet"
                className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-0.5 font-medium text-[#687873] transition-colors hover:bg-[#F1F5F3] hover:text-[#172421] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20] dark:hover:text-[#F2F4F5]"
              >
                <Database size={12} className="text-[#0D9B78] dark:text-[#55BFA3]" />
                <span>Sources</span>
              </button>
            )}
            <span className="inline-flex items-center gap-1 text-[#687873] dark:text-[#A3AAAD]">
              <Zap size={11} className="text-[#168B61] dark:text-[#55B88A]" />
              <span className="max-w-[180px] truncate">{model}</span>
            </span>
          </div>
          <span className="hidden text-[#899791] dark:text-[#737B7E] sm:inline">
            Enter to send · Shift+Enter for new line
          </span>
        </div>
      </div>
    </div>
  );
}
