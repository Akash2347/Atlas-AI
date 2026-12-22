import { useEffect, useRef, useState } from 'react';
import {
  ArrowUp,
  Check,
  ChevronDown,
  CornerDownRight,
  Database,
  FileSpreadsheet,
  LoaderCircle,
  Plus,
  Square,
  Zap,
} from 'lucide-react';
import { toast } from 'sonner';
import type { ModelSelection, Overview } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { cn } from '../lib/utils';

type Props = {
  loading: boolean;
  hasSources: boolean;
  model: string;
  overview?: Overview | null;
  activeSourceId?: string;
  onSelectSource?: (id: string) => void;
  onModelChange?: (selection: ModelSelection) => Promise<void>;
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
  overview,
  activeSourceId = 'all',
  onSelectSource,
  onModelChange,
  initialPrompt,
  clearPrompt,
  onSend,
  onStop,
  onNavigateSources,
  suggestions = [],
}: Props) {
  const [input, setInput] = useState('');
  const [sourceMenuOpen, setSourceMenuOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [modelBusy, setModelBusy] = useState(false);

  const textRef = useRef<HTMLTextAreaElement>(null);
  const sourceMenuRef = useRef<HTMLDivElement>(null);
  const modelMenuRef = useRef<HTMLDivElement>(null);

  const connectedSources = overview?.sources ?? [];
  const activeSource =
    connectedSources.find(s => s.id === activeSourceId) ??
    connectedSources[0] ??
    null;
  const activeSourceIsFile =
    activeSource?.category === 'file' ||
    activeSource?.kind === 'file' ||
    activeSource?.kind === 'excel' ||
    activeSource?.kind === 'csv';
  const selectedProvider: ModelSelection['provider'] = overview?.provider ?? 'amd';
  const selectedModel =
    overview?.model ?? model ?? overview?.available_models?.amd ?? 'DeepSeek-V4.1-Flash';
  const modelLabel =
    selectedProvider === 'amd'
      ? selectedModel || 'AMD Token Lab'
      : selectedModel || 'Google Gemini';

  const sourceLabel = activeSource ? activeSource.label : 'No sources';

  const modelOptions: Array<{
    provider: ModelSelection['provider'];
    model: string;
    providerLabel: string;
    label: string;
    note: string;
  }> = [
    {
      provider: 'amd',
      model: overview?.available_models?.amd ?? 'DeepSeek-V4.1-Flash',
      providerLabel: 'AMD Token Lab',
      label: overview?.available_models?.amd || 'DeepSeek-V4.1-Flash',
      note: overview?.provider_status?.amd ? 'Configured' : 'Missing API key or model',
    },
    {
      provider: 'gemini',
      model: overview?.available_models?.gemini ?? '',
      providerLabel: 'Google Gemini',
      label: overview?.available_models?.gemini || 'Model not configured',
      note: overview?.provider_status?.gemini ? 'Configured' : 'Missing API key or model',
    },
  ];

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

  useEffect(() => {
    const onOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!sourceMenuRef.current?.contains(target)) setSourceMenuOpen(false);
      if (!modelMenuRef.current?.contains(target)) setModelOpen(false);
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setSourceMenuOpen(false);
        setModelOpen(false);
      }
    };
    document.addEventListener('mousedown', onOutsideClick);
    document.addEventListener('keydown', onEscape);
    return () => {
      document.removeEventListener('mousedown', onOutsideClick);
      document.removeEventListener('keydown', onEscape);
    };
  }, []);

  async function chooseModel(selection: ModelSelection) {
    if (
      !onModelChange ||
      (selection.provider === selectedProvider && selection.model === selectedModel) ||
      modelBusy ||
      !selection.model
    ) {
      setModelOpen(false);
      return;
    }
    setModelBusy(true);
    try {
      await onModelChange(selection);
      setModelOpen(false);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'ai_provider'));
    } finally {
      setModelBusy(false);
    }
  }

  function submit() {
    if (loading || !hasSources) return;
    const question = input.trim();
    if (!question) return;
    setInput('');
    if (textRef.current) textRef.current.style.height = 'auto';
    onSend(question);
  }

  return (
    <div className="space-y-1.5">
      {/* Suggested Follow-up Question Chips */}
      {hasSources && !loading && suggestions.length > 0 && (
        <div
          role="region"
          aria-label="Suggested follow-up questions"
          className="flex items-center gap-1.5 overflow-x-auto pb-0.5 scroll-smooth [scrollbar-width:thin]"
        >
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
            <CornerDownRight size={12} strokeWidth={1.6} className="text-[#7B5902] dark:text-[#EEC067]" />
            Follow-ups
          </span>
          {suggestions.slice(0, 4).map(suggestion => (
            <button
              key={suggestion}
              type="button"
              onClick={() => onSend(suggestion)}
              title={suggestion}
              className="max-w-[340px] shrink-0 truncate rounded-full border border-[#D4CCBC] bg-white px-2.5 py-0.5 text-[11.5px] font-semibold text-[#14213D] shadow-2xs transition-colors duration-state-change hover:border-[#7B5902] hover:bg-[#F7E6C4] hover:text-[#412D00] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/35 dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:shadow-none dark:hover:border-[#EEC067]/70 dark:hover:bg-[#3B2B08] dark:hover:text-[#FFDEA4] sm:max-w-[440px]"
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}

      {/* Unified Compact Rounded Composer Container */}
      <div className="rounded-lg border border-[#D4CCBC] bg-white px-3 pt-2 pb-1.5 shadow-panel transition-colors duration-state-change focus-within:border-[#7B5902] focus-within:ring-2 focus-within:ring-[#7B5902]/15 dark:border-[#2C3038] dark:bg-[#181A1E] dark:shadow-none dark:focus-within:border-[#EEC067] dark:focus-within:ring-[#EEC067]/20">
        {/* Top Input Area */}
        <textarea
          ref={textRef}
          rows={1}
          value={input}
          disabled={loading || !hasSources}
          placeholder={
            hasSources
              ? 'Ask a question about your connected databases or spreadsheets'
              : 'Connect a database or upload an Excel or CSV file to begin'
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
          className="min-h-[30px] max-h-36 w-full resize-none bg-transparent px-1 py-1 text-[13.5px] leading-5 text-[#14213D] placeholder:text-[#6E778C] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 dark:text-[#FAF7F2] dark:placeholder:text-[#8B919E]"
        />

        {/* Subtle Divider + Compact Bottom Toolbar */}
        <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-[#D4CCBC] pt-1.5 dark:border-[#2C3038]">
          {/* Left: Sources & AI Provider/Model Selectors */}
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            {/* Sources Selector */}
            <div className="relative" ref={sourceMenuRef}>
              <button
                type="button"
                aria-haspopup="listbox"
                aria-expanded={sourceMenuOpen}
                onClick={() => {
                  setModelOpen(false);
                  setSourceMenuOpen(v => !v);
                }}
                title="Select active data source"
                className={cn(
                  'inline-flex h-7 max-w-[200px] items-center gap-1.5 rounded-full border px-2.5 text-xs font-semibold transition-colors duration-state-change focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/35 dark:focus-visible:ring-[#EEC067]/40',
                  sourceMenuOpen || activeSource
                    ? 'border-[#B6C6F2] bg-[#D9E2FF] text-[#0D1B36] dark:border-[#454C59] dark:bg-[#262A32] dark:text-[#EDF0FF]'
                    : 'border-[#D4CCBC] bg-[#F6F2EA] text-[#14213D] hover:border-[#B8AF9D] hover:bg-[#EFE9DD] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:hover:border-[#3C424D]',
                )}
              >
                {activeSourceIsFile ? (
                  <FileSpreadsheet
                    size={13}
                    strokeWidth={1.6}
                    className="shrink-0 text-[#7B5902] dark:text-[#EEC067]"
                  />
                ) : (
                  <Database
                    size={13}
                    strokeWidth={1.6}
                    className={cn(
                      'shrink-0',
                      connectedSources.length > 0
                        ? 'text-[#7B5902] dark:text-[#EEC067]'
                        : 'text-[#6E778C] dark:text-[#8B919E]',
                    )}
                  />
                )}
                <span className="truncate">{sourceLabel}</span>
                <ChevronDown size={12} strokeWidth={1.6} className="shrink-0 opacity-75" />
              </button>

              <div
                role="listbox"
                aria-label="Active data source"
                data-open={sourceMenuOpen ? 'true' : 'false'}
                style={{ transformOrigin: 'bottom left' }}
                className="origin-menu absolute bottom-[calc(100%+8px)] left-0 z-50 w-64 rounded-md border border-[#D4CCBC] bg-white p-1.5 shadow-float dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-[0_12px_28px_rgba(8,14,33,0.65)]"
              >
                <div className="px-3 py-1.5 text-[11px] font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                  Active data source
                </div>
                {connectedSources.length === 0 ? (
                  <div className="px-3 py-2 text-xs text-[#6E778C] dark:text-[#8B919E]">
                    No connected data sources
                  </div>
                ) : (
                  connectedSources.map(src => {
                    const isFile =
                      src.category === 'file' ||
                      src.kind === 'file' ||
                      src.kind === 'excel' ||
                      src.kind === 'csv';
                    const isSelected = activeSource?.id === src.id;
                    return (
                      <button
                        key={src.id}
                        type="button"
                        role="option"
                        aria-selected={isSelected}
                        onClick={() => {
                          onSelectSource?.(src.id);
                          setSourceMenuOpen(false);
                        }}
                        className="flex w-full items-center gap-2 rounded px-3 py-2 text-left text-xs transition-colors hover:bg-[#F6F2EA] dark:hover:bg-[#24272D]"
                      >
                        {isFile ? (
                          <FileSpreadsheet size={14} strokeWidth={1.5} className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]" />
                        ) : (
                          <Database size={14} strokeWidth={1.5} className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]" />
                        )}
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-medium text-[#14213D] dark:text-[#FAF7F2]">
                            {src.label}
                          </span>
                          <span className="block truncate text-[10px] uppercase tracking-wider text-[#6E778C] dark:text-[#8B919E]">
                            {src.kind === 'mssql'
                              ? 'SQL Server'
                              : src.kind === 'mysql'
                                ? 'MySQL'
                                : src.kind === 'postgresql'
                                  ? 'PostgreSQL'
                                  : src.kind === 'excel'
                                    ? 'Excel'
                                    : src.kind === 'csv'
                                      ? 'CSV'
                                      : src.kind}
                          </span>
                        </span>
                        {isSelected && (
                          <Check size={14} strokeWidth={1.75} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                        )}
                      </button>
                    );
                  })
                )}
                {onNavigateSources && (
                  <div className="mt-1 border-t border-[#D4CCBC] pt-1 dark:border-[#2C3038]">
                    <button
                      type="button"
                      onClick={() => {
                        setSourceMenuOpen(false);
                        onNavigateSources();
                      }}
                      className="flex w-full items-center gap-1.5 rounded px-3 py-1.5 text-xs font-semibold text-[#7B5902] transition-colors hover:bg-[#F7E6C4] dark:text-[#EEC067] dark:hover:bg-[#3B2B08]"
                    >
                      <Plus size={14} strokeWidth={1.75} />
                      Manage data sources
                    </button>
                  </div>
                )}
              </div>
            </div>

            {/* AI Provider / Model Selector */}
            <div className="relative" ref={modelMenuRef}>
              <button
                type="button"
                aria-haspopup="listbox"
                aria-expanded={modelOpen}
                disabled={modelBusy}
                onClick={() => {
                  setSourceMenuOpen(false);
                  setModelOpen(v => !v);
                }}
                title="Select SQL generation provider"
                className={cn(
                  'inline-flex h-7 max-w-[210px] items-center gap-1.5 rounded-full border px-2.5 text-xs font-semibold transition-colors duration-state-change focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/35 dark:focus-visible:ring-[#EEC067]/40',
                  modelOpen
                    ? 'border-[#E5C98B] bg-[#F7E6C4] text-[#412D00] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#FFDEA4]'
                    : 'border-[#D4CCBC] bg-[#F6F2EA] text-[#14213D] hover:border-[#B8AF9D] hover:bg-[#EFE9DD] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:hover:border-[#3C424D]',
                )}
              >
                {modelBusy ? (
                  <LoaderCircle size={13} strokeWidth={1.6} className="shrink-0 animate-spin text-[#7B5902] dark:text-[#EEC067]" />
                ) : (
                  <Zap size={13} strokeWidth={1.7} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                )}
                <span className="truncate font-mono text-[11px]">{modelLabel}</span>
                <ChevronDown size={12} strokeWidth={1.6} className="shrink-0 opacity-75" />
              </button>

              <div
                role="listbox"
                aria-label="Select AI model"
                data-open={modelOpen ? 'true' : 'false'}
                style={{ transformOrigin: 'bottom left' }}
                className="origin-menu absolute bottom-[calc(100%+8px)] left-0 z-50 w-64 rounded-md border border-[#D4CCBC] bg-white p-1.5 shadow-float dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-[0_12px_28px_rgba(8,14,33,0.65)]"
              >
                <div className="px-3 py-1.5 text-[11px] font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                  SQL generation provider
                </div>
                {modelOptions.map(option => (
                  <button
                    key={`${option.provider}:${option.model}`}
                    type="button"
                    role="option"
                    aria-selected={selectedProvider === option.provider}
                    onClick={() =>
                      void chooseModel({ provider: option.provider, model: option.model })
                    }
                    className="flex w-full items-start gap-2 rounded px-3 py-2 text-left transition-colors hover:bg-[#F6F2EA] dark:hover:bg-[#24272D]"
                  >
                    <span className="mt-0.5 w-4 shrink-0 text-[#7B5902] dark:text-[#EEC067]">
                      {selectedProvider === option.provider && <Check size={14} strokeWidth={1.75} />}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                        {option.providerLabel}
                      </span>
                      <span className="mt-0.5 block truncate font-mono text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                        {option.label}
                      </span>
                      <span className="mt-0.5 block text-[11px] text-[#6E778C] dark:text-[#8B919E]">
                        {option.note}
                      </span>
                    </span>
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* Right: Circular Send / Stop Button */}
          <div className="ml-auto flex shrink-0 items-center gap-2.5">
            <button
              type="button"
              disabled={!loading && (!input.trim() || !hasSources)}
              onClick={loading ? onStop : submit}
              aria-label={loading ? 'Stop response' : 'Send question'}
              title={loading ? 'Stop response' : 'Send question'}
              className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition-all duration-state-change active:scale-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/45 disabled:cursor-not-allowed disabled:opacity-40 dark:focus-visible:ring-[#EEC067]/50 ${
                loading
                  ? 'bg-[#BA1A1A] text-white hover:bg-[#93000A] dark:bg-[#FFB4AB] dark:text-[#690005]'
                  : 'bg-[#14213D] text-[#FAF7F2] hover:bg-[#1E3159] dark:bg-[#FAF7F2] dark:text-[#0E0F11] dark:hover:bg-[#EDE7DC]'
              }`}
            >
              {loading ? <Square size={11} fill="currentColor" /> : <ArrowUp size={15} strokeWidth={2.2} />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
