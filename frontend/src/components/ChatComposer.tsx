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
  const activeSource = connectedSources.find(s => s.id === activeSourceId);
  const selectedProvider: ModelSelection['provider'] = overview?.provider ?? 'amd';
  const selectedModel =
    overview?.model ?? model ?? overview?.available_models?.amd ?? 'DeepSeek-V4.1-Flash';
  const modelLabel =
    selectedProvider === 'amd'
      ? selectedModel || 'AMD Token Lab'
      : selectedModel || 'Google Gemini';

  const sourceLabel = activeSource
    ? activeSource.label
    : connectedSources.length > 0
      ? `Sources (${connectedSources.length})`
      : 'Sources';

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
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-[#485A55] dark:text-[#9AA3A0]">
            <CornerDownRight size={12} strokeWidth={1.5} className="text-[#0C8A6B] dark:text-[#55BFA3]" />
            Follow-ups
          </span>
          {suggestions.slice(0, 4).map(suggestion => (
            <button
              key={suggestion}
              type="button"
              onClick={() => onSend(suggestion)}
              title={suggestion}
              className="max-w-[340px] shrink-0 truncate rounded-full border border-[#D8E2DD] bg-white px-2.5 py-0.5 text-[11.5px] font-medium text-[#111D1A] shadow-2xs transition-colors duration-150 hover:border-[#0C8A6B] hover:bg-[#E8F5F1] hover:text-[#0C8A6B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0C8A6B]/30 dark:border-[#292F30] dark:bg-[#151819] dark:text-[#F1F3F2] dark:shadow-none dark:hover:border-[#55BFA3]/60 dark:hover:bg-[#192B27] dark:hover:text-[#55BFA3] sm:max-w-[440px]"
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}

      {/* Unified Compact Rounded Composer Container */}
      <div className="rounded-2xl border border-[#D8E2DD] bg-white px-3 pt-2 pb-1.5 shadow-panel transition-colors duration-150 focus-within:border-[#0C8A6B] focus-within:ring-2 focus-within:ring-[#0C8A6B]/15 dark:border-[#292F30] dark:bg-[#151819] dark:shadow-none dark:focus-within:border-[#55BFA3] dark:focus-within:ring-[#55BFA3]/20">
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
          className="min-h-[30px] max-h-36 w-full resize-none bg-transparent px-1 py-1 text-[13.5px] leading-5 text-[#111D1A] placeholder:text-[#647671] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 dark:text-[#F1F3F2] dark:placeholder:text-[#6E7875]"
        />

        {/* Subtle Divider + Compact Bottom Toolbar */}
        <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-[#D8E2DD] pt-1.5 dark:border-[#292F30]">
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
                  'inline-flex h-7 max-w-[200px] items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0C8A6B]/30 dark:focus-visible:ring-[#55BFA3]/30',
                  sourceMenuOpen || activeSource
                    ? 'border-[#B2DDD0] bg-[#E8F5F1] text-[#0C8A6B] dark:border-[#28453E] dark:bg-[#192B27] dark:text-[#55BFA3]'
                    : 'border-[#D8E2DD] bg-[#F4F7F6] text-[#111D1A] hover:border-[#BCCBC4] hover:bg-[#EEF3F1] dark:border-[#292F30] dark:bg-[#1B1F20] dark:text-[#F1F3F2] dark:hover:border-[#363E40]',
                )}
              >
                <Database
                  size={13}
                  strokeWidth={1.6}
                  className={cn(
                    'shrink-0',
                    connectedSources.length > 0
                      ? 'text-[#0C8A6B] dark:text-[#55BFA3]'
                      : 'text-[#485A55] dark:text-[#9AA3A0]',
                  )}
                />
                <span className="truncate">{sourceLabel}</span>
                <ChevronDown size={12} strokeWidth={1.6} className="shrink-0 opacity-75" />
              </button>

              {sourceMenuOpen && (
                <div
                  role="listbox"
                  aria-label="Active data source"
                  className="absolute bottom-[calc(100%+8px)] left-0 z-50 w-64 rounded-2xl border border-[#E1E8E5] bg-white p-1.5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_28px_rgba(0,0,0,0.55)]"
                >
                  <div className="px-3 py-1.5 text-[11px] font-medium text-[#687873] dark:text-[#9AA3A0]">
                    Active source scope
                  </div>
                  <button
                    type="button"
                    role="option"
                    aria-selected={activeSourceId === 'all'}
                    onClick={() => {
                      onSelectSource?.('all');
                      setSourceMenuOpen(false);
                    }}
                    className="flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-xs transition-colors hover:bg-[#F1F5F3] dark:hover:bg-[#1B1F20]"
                  >
                    <span className="font-medium text-[#172421] dark:text-[#F1F3F2]">
                      All connected sources ({connectedSources.length})
                    </span>
                    {activeSourceId === 'all' && (
                      <Check size={14} strokeWidth={1.6} className="text-[#0D9B78] dark:text-[#55BFA3]" />
                    )}
                  </button>
                  {connectedSources.map(src => {
                    const isFile = src.kind === 'file' || src.kind === 'excel';
                    return (
                      <button
                        key={src.id}
                        type="button"
                        role="option"
                        aria-selected={activeSourceId === src.id}
                        onClick={() => {
                          onSelectSource?.(src.id);
                          setSourceMenuOpen(false);
                        }}
                        className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs transition-colors hover:bg-[#F1F5F3] dark:hover:bg-[#1B1F20]"
                      >
                        {isFile ? (
                          <FileSpreadsheet size={14} strokeWidth={1.5} className="shrink-0 text-[#687873] dark:text-[#9AA3A0]" />
                        ) : (
                          <Database size={14} strokeWidth={1.5} className="shrink-0 text-[#687873] dark:text-[#9AA3A0]" />
                        )}
                        <span className="min-w-0 flex-1 truncate text-[#172421] dark:text-[#F1F3F2]">
                          {src.label}
                        </span>
                        {activeSourceId === src.id && (
                          <Check size={14} strokeWidth={1.6} className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />
                        )}
                      </button>
                    );
                  })}
                  {onNavigateSources && (
                    <div className="mt-1 border-t border-[#E1E8E5] pt-1 dark:border-[#292F30]">
                      <button
                        type="button"
                        onClick={() => {
                          setSourceMenuOpen(false);
                          onNavigateSources();
                        }}
                        className="flex w-full items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium text-[#0D9B78] transition-colors hover:bg-[#E6F5F0] dark:text-[#55BFA3] dark:hover:bg-[#192B27]"
                      >
                        <Plus size={14} strokeWidth={1.6} />
                        Manage data sources
                      </button>
                    </div>
                  )}
                </div>
              )}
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
                  'inline-flex h-7 max-w-[210px] items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0C8A6B]/30 dark:focus-visible:ring-[#55BFA3]/30',
                  modelOpen
                    ? 'border-[#B2DDD0] bg-[#E8F5F1] text-[#0C8A6B] dark:border-[#28453E] dark:bg-[#192B27] dark:text-[#55BFA3]'
                    : 'border-[#D8E2DD] bg-[#F4F7F6] text-[#111D1A] hover:border-[#BCCBC4] hover:bg-[#EEF3F1] dark:border-[#292F30] dark:bg-[#1B1F20] dark:text-[#F1F3F2] dark:hover:border-[#363E40]',
                )}
              >
                {modelBusy ? (
                  <LoaderCircle size={13} strokeWidth={1.6} className="shrink-0 animate-spin text-[#0C8A6B] dark:text-[#55BFA3]" />
                ) : (
                  <Zap size={13} strokeWidth={1.6} className="shrink-0 text-[#0C8A6B] dark:text-[#55BFA3]" />
                )}
                <span className="truncate font-mono text-[11px]">{modelLabel}</span>
                <ChevronDown size={12} strokeWidth={1.6} className="shrink-0 opacity-75" />
              </button>

              {modelOpen && (
                <div
                  role="listbox"
                  aria-label="Select AI model"
                  className="absolute bottom-[calc(100%+8px)] left-0 z-50 w-64 rounded-2xl border border-[#E1E8E5] bg-white p-1.5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_28px_rgba(0,0,0,0.55)]"
                >
                  <div className="px-3 py-1.5 text-[11px] font-medium text-[#687873] dark:text-[#9AA3A0]">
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
                      className="flex w-full items-start gap-2 rounded-xl px-3 py-2 text-left transition-colors hover:bg-[#F1F5F3] dark:hover:bg-[#1B1F20]"
                    >
                      <span className="mt-0.5 w-4 shrink-0 text-[#0D9B78] dark:text-[#55BFA3]">
                        {selectedProvider === option.provider && <Check size={14} strokeWidth={1.6} />}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-xs font-medium text-[#172421] dark:text-[#F1F3F2]">
                          {option.providerLabel}
                        </span>
                        <span className="mt-0.5 block truncate font-mono text-[11px] text-[#687873] dark:text-[#9AA3A0]">
                          {option.label}
                        </span>
                        <span className="mt-0.5 block text-[11px] text-[#899791] dark:text-[#6E7875]">
                          {option.note}
                        </span>
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Right: Keyboard Hints + Circular Send / Stop Button */}
          <div className="ml-auto flex shrink-0 items-center gap-2.5">
            <span className="hidden items-center gap-1.5 text-[11px] text-[#647671] dark:text-[#6E7875] md:inline-flex">
              <kbd className="kbd-cap rounded-full px-2">Enter</kbd>
              <span>send</span>
              <span aria-hidden="true">·</span>
              <kbd className="kbd-cap rounded-full px-2">Shift + Enter</kbd>
              <span>new line</span>
            </span>

            <button
              type="button"
              disabled={!loading && (!input.trim() || !hasSources)}
              onClick={loading ? onStop : submit}
              aria-label={loading ? 'Stop response' : 'Send question'}
              title={loading ? 'Stop response' : 'Send question'}
              className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0C8A6B]/40 disabled:cursor-not-allowed disabled:opacity-40 dark:focus-visible:ring-[#55BFA3]/40 ${
                loading
                  ? 'bg-[#C04444] text-white hover:bg-[#A43737] dark:bg-[#D97777] dark:text-[#0B0D0E] dark:hover:bg-[#C45151]'
                  : 'bg-[#0C8A6B] text-white hover:bg-[#097258] dark:bg-[#55BFA3] dark:text-[#0B0D0E] dark:hover:bg-[#44AA8F]'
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
